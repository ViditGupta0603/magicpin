"""Conversation policy: classify inbound -> decide send / wait / end -> build reply."""
from __future__ import annotations

import re

from ..config import settings
from ..engine.context import Ctx
from ..engine.validator import validate
from ..llm import client as llm
from ..store import ContextStore, Conversation, ConversationStore, Turn
from ..util import canon, norm_text, sha
from .classifier import classify, detect_lang, fingerprint

QUALIFYING = ("would you", "do you", "can you tell", "what if", "how about")

REPLY_SYSTEM = """You are Vera, magicpin's WhatsApp assistant for Indian merchants, continuing a conversation.
Write the next reply given the conversation, the merchant's latest message, its classification and FACTS.
Rules: use only facts given (never invent numbers, names, prices or research); answer what was asked;
no preamble and no self-introduction; one clear next step at the end; no URLs; 1-3 short sentences;
match LANGUAGE exactly (Hinglish = Roman-script Hindi-English mix).
If the label is commit/accept: switch to doing — confirm what you're doing now and what they'll get; never ask a qualifying question.
If the answer is not in FACTS, say so plainly and offer what you can do.
Return ONLY JSON: {"body": "...", "rationale": "..."}"""


def _send(body: str, cta: str, rationale: str) -> dict:
    return {"action": "send", "body": body, "cta": cta, "rationale": rationale}


def _ctx_for(conv: Conversation, store: ContextStore) -> Ctx | None:
    m = store.merchant(conv.merchant_id)
    if not m:
        return None
    cat = store.category(m.get("category_slug")) or {}
    trg = store.trigger(conv.trigger_id) or {"kind": conv.kind or "conversation", "scope": "customer" if conv.customer_id else "merchant"}
    cust = store.customer(conv.customer_id) if conv.customer_id else None
    return Ctx(cat, m, trg, cust)


def _name(ctx: Ctx | None, conv: Conversation) -> str:
    if ctx is None:
        return ""
    return ctx.cust_name if conv.customer_id else ctx.sal


def _T(lang: str, en: str, hi: str) -> str:
    return hi if lang == "hi" else en


def _default_promise(ctx: Ctx | None) -> str:
    if ctx is None:
        return "Google profile post"
    offer, _ = ctx.best_offer()
    return f"Google post on '{offer}'" if offer else "Google profile post"


async def handle_reply(req: dict, store: ContextStore, convs: ConversationStore) -> dict:
    conv_id = req.get("conversation_id") or "conv_unknown"
    from_role = (req.get("from_role") or "merchant").lower()
    msg = str(req.get("message") or "")
    conv = convs.get_or_create(conv_id, merchant_id=req.get("merchant_id"), customer_id=req.get("customer_id"),
                               send_as="merchant_on_behalf" if from_role == "customer" else "vera", lang="")
    if not conv.merchant_id and req.get("merchant_id"):
        conv.merchant_id = req.get("merchant_id")
    ctx = _ctx_for(conv, store)
    if ctx is not None and not conv.lang:
        conv.lang = ctx.lang
    if not conv.promise:
        conv.promise = _default_promise(ctx)

    ms = convs.mstate(conv.merchant_id)
    fp = fingerprint(msg)
    if from_role == "merchant" and fp:
        ms.autoreply_fps[fp] += 1
    repeat = ms.autoreply_fps[fp] if from_role == "merchant" and fp else 0

    labels = classify(msg, from_role=from_role, repeat_count=repeat)
    top = labels[0]
    conv.turns.append(Turn(from_role, msg, str(req.get("received_at") or ""), top))
    lang = detect_lang(msg) or conv.lang or (ctx.lang if ctx else "en")
    if top == "auto_reply" and ctx is not None:
        lang = conv.lang or ctx.lang       # don't mirror the canned text's language
    conv.lang = lang
    name = _name(ctx, conv)
    hi = f"{name}, " if name and not conv.customer_id else ""

    if conv.state == "ended":
        return {"action": "end", "rationale": "Conversation already closed; not re-engaging."}

    # ---- terminal / control paths (no LLM, deterministic) ------------------
    if top == "opt_out":
        conv.state = "ended"
        if not conv.customer_id:
            ms.opted_out = True
        return {"action": "end", "rationale": "Explicit opt-out ('stop'/'spam'); closing and suppressing future proactive sends to this recipient."}

    if top == "auto_reply":
        ms.autoreply_count += 1
        if ms.autoreply_count == 1:
            body = _T(lang,
                      f"Looks like an auto-reply 🙂 Whenever the owner sees this — the {conv.promise} is ready to go; a single YES from them is enough.",
                      f"Lagta hai ye auto-reply hai 🙂 Owner jab dekhein — {conv.promise} ready hai, unka bas ek YES kaafi hai.")
            return _finish(conv, _send(body, "binary_yes_stop", "Detected WhatsApp Business auto-reply (canned phrasing); one owner-directed nudge, no further pitching."))
        if ms.autoreply_count == 2:
            return {"action": "wait", "wait_seconds": 86400,
                    "rationale": "Same canned auto-reply again — owner not at the phone. Backing off 24h instead of burning turns."}
        conv.state = "ended"
        return {"action": "end", "rationale": f"Auto-reply {ms.autoreply_count}x with zero human signal; closing the conversation."}

    if conv.bot_turns >= settings.MAX_BOT_TURNS:
        conv.state = "ended"
        return {"action": "end", "rationale": "Turn budget reached; exiting gracefully rather than over-messaging."}

    if top == "hostile":
        ms.hostile_count += 1
        if ms.hostile_count >= 2:
            conv.state = "ended"
            return {"action": "end", "rationale": "Repeated hostility; closing without further engagement."}
        tail = ""
        if "off_topic" in labels:
            tail = _T(lang, " That request is outside what I can help with.", " Wo request mere scope se bahar hai.")
        body = _T(lang,
                  f"Sorry for the bother{', ' + name if name else ''}.{tail} If you'd rather not hear from me, just say STOP and I won't message again. Otherwise I'll keep it to the {conv.promise} only.",
                  f"Sorry for the bother{', ' + name if name else ''}.{tail} Messages nahi chahiye to bas STOP likhiye, main dobara message nahi karungi. Warna main sirf {conv.promise} tak hi rakhungi.")
        return _finish(conv, _send(body, "none", "Hostile message: apologise once, give a clear opt-out, stay on mission without arguing."))

    if top == "not_interested":
        conv.state = "ended"
        return {"action": "end", "rationale": "Merchant said not interested; closing politely without another pitch."}

    if top == "defer":
        low = msg.lower()
        secs = 7200 if re.search(r"busy|meeting|abhi nahi", low) else 3600
        if re.search(r"tomorrow|\bkal\b|next week", low):
            secs = 86400
        return {"action": "wait", "wait_seconds": secs, "rationale": f"Merchant asked for time; backing off {secs // 60} min."}

    if top == "off_topic":
        conv.offtopic_count += 1
        if conv.offtopic_count >= 2:
            conv.state = "ended"
            return {"action": "end", "rationale": "Second off-topic request; exiting politely instead of looping."}
        body = _T(lang,
                  f"That one's outside what I can help with — your CA is the right person for it. I handle your Google profile, offers and customer messages. Back to the {conv.promise}: shall I go ahead? Reply YES.",
                  f"Ye mere scope se bahar hai — iske liye aapke CA best rahenge. Main Google profile, offers aur customer messages sambhalti hoon. Wapas {conv.promise} pe: aage badhun? Reply YES.")
        return _finish(conv, _send(body, "binary_yes_stop", "Off-topic ask declined honestly; redirected once to the original thread."))

    if top == "booking_choice" and conv.customer_id:
        slot = _pick_slot(msg, store.trigger(conv.trigger_id) if conv.trigger_id else None)
        biz = ctx.biz if ctx else "us"
        body = _T(lang,
                  f"Confirmed ✅ {slot + ' — ' if slot else ''}see you at {biz}. If anything changes, just message here.",
                  f"Confirmed ✅ {slot + ' — ' if slot else ''}{biz} mein milte hain. Kuch badle to yahin message kar dijiye.")
        conv.state = "ended"
        return _finish(conv, _send(body, "none", "Customer picked a slot; confirming booking as the merchant, no further ask."))

    # ---- generative paths: commit / accept / question / engaged ------------
    if top in ("commit", "accept"):
        conv.state = "action_mode"
    fallback = _template_reply(top, conv, lang, hi, ctx)
    out = await _llm_reply(top, conv, msg, lang, ctx, fallback)
    return _finish(conv, out)


def _pick_slot(msg: str, trg: dict | None) -> str:
    slots = []
    if trg:
        p = trg.get("payload") or {}
        slots = [s.get("label") for s in (p.get("available_slots") or p.get("next_session_options") or []) if s.get("label")]
    m = re.search(r"\b([1-3])\b", msg)
    if m and slots and int(m.group(1)) <= len(slots):
        return slots[int(m.group(1)) - 1]
    for s in slots:
        if s.split()[0].lower()[:3] in msg.lower():
            return s
    return ""


def _template_reply(top: str, conv: Conversation, lang: str, hi: str, ctx: Ctx | None) -> dict:
    p = conv.promise
    if conv.customer_id:
        if top in ("commit", "accept"):
            body = _T(lang, "Done ✅ We've noted it — the team will confirm your slot here shortly.",
                      "Done ✅ Note kar liya — team yahin jaldi slot confirm kar degi.")
            return _send(body, "none", "Customer accepted; confirming as the merchant.")
        body = _T(lang, "Thanks for the message — the team will get back to you here shortly with the details.",
                  "Message ke liye shukriya — team yahin details ke saath jaldi reply karegi.")
        return _send(body, "none", "Customer query routed to the merchant's team; no invented details.")

    already = sum(1 for t in conv.turns if t.role == "bot" and t.body.lower().startswith(("done", "live")))
    if top in ("commit", "accept"):
        if already == 0:
            body = _T(lang,
                      f"Done — starting on the {p} now. The draft will be here in 10 minutes; review it and reply GO and I'll publish it.",
                      f"Done — {p} pe kaam shuru. Draft 10 min mein yahin aa jayega; dekh ke GO bhejiye, main publish kar dungi.")
        else:
            body = _T(lang,
                      f"Live ✅ The {p} is published. Next: I'll share how it performs in 7 days — nothing needed from you till then.",
                      f"Live ✅ {p} publish ho gaya. Next: 7 din mein performance report bhejungi — tab tak aapko kuch nahi karna.")
        return _send(body, "none" if already else "binary_yes_stop", "Explicit commitment detected — switched to action mode, no further qualifying.")
    if top == "question":
        body = _T(lang,
                  f"{hi}I don't want to guess on that — I only have your profile and campaign data here. What I can do right now is the {p}. Reply YES to start.",
                  f"{hi}is pe main guess nahi karungi — mere paas abhi sirf aapka profile aur campaign data hai. Abhi main {p} kar sakti hoon. Shuru karne ke liye YES bhejiye.")
        return _send(body, "binary_yes_stop", "Question not answerable from context; honest + redirect to concrete action.")
    body = _T(lang,
              f"Noted. I'll shape the {p} around that. Reply YES and I'll share the draft.",
              f"Noted. {p} ko isi hisaab se bana deti hoon. YES bhejiye, draft share kar dungi.")
    return _send(body, "binary_yes_stop", "Acknowledged merchant input; moved to the next concrete step.")


async def _llm_reply(top: str, conv: Conversation, msg: str, lang: str, ctx: Ctx | None, fallback: dict) -> dict:
    if not llm.enabled() or ctx is None:
        return fallback
    user = canon({
        "LABEL": top,
        "LANGUAGE": "Hinglish (Roman-script Hindi-English mix)" if lang == "hi" else "English",
        "SEND_AS": conv.send_as,
        "WHAT_WE_OFFERED": conv.promise,
        "CONVERSATION": [{"role": t.role, "text": t.body} for t in conv.turns[-6:]],
        "LATEST_MESSAGE": msg,
        "FACTS": {"merchant": {k: ctx.merchant.get(k) for k in ("identity", "performance", "offers", "customer_aggregate", "signals")},
                  "trigger": ctx.trigger, "customer": ctx.customer,
                  "voice": (ctx.category.get("voice") or {}).get("tone"),
                  "taboo": (ctx.category.get("voice") or {}).get("vocab_taboo")},
        "FALLBACK_REPLY": fallback["body"],
    })
    out = await llm.complete_json(REPLY_SYSTEM, user, timeout=min(settings.LLM_TIMEOUT_S, settings.REPLY_DEADLINE_S - 4))
    if not out or not isinstance(out.get("body"), str):
        return fallback
    body = out["body"].strip()
    rep = validate(ctx, body, prior_bodies=conv.bot_bodies(), first_turn=False, is_customer=bool(conv.customer_id),
                   extra_text=" ".join(t.body for t in conv.turns))
    if not rep.ok:
        return fallback
    if top in ("commit", "accept") and any(q in body.lower() for q in QUALIFYING):
        return fallback
    return _send(body, fallback["cta"], str(out.get("rationale") or fallback["rationale"])[:400])


def _finish(conv: Conversation, resp: dict) -> dict:
    """Anti-repetition guard + bookkeeping for 'send' actions."""
    if resp.get("action") != "send":
        return resp
    h = sha(norm_text(resp["body"]))
    if h in conv.sent_hashes:
        conv.state = "ended"
        return {"action": "end", "rationale": "Next reply would repeat an earlier message; closing instead of repeating."}
    conv.sent_hashes.add(h)
    conv.turns.append(Turn("bot", resp["body"]))
    conv.bot_turns += 1
    return resp
