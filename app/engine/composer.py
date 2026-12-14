"""Composer: deterministic draft -> optional LLM polish -> validator -> final message."""
from __future__ import annotations

import json
import re

from ..llm import client as llm
from ..util import canon
from .context import Ctx
from .templates import Draft, compose_template
from .validator import validate

SYSTEM = """You write WhatsApp messages for Vera, magicpin's AI assistant for Indian local merchants.
You receive a DRAFT message plus the only FACTS you may use. Rewrite the draft so it is sharper and more natural, then return JSON.

Hard rules (breaking any = message rejected):
1. Use ONLY numbers, names, prices, dates, sources and slots present in FACTS or in the DRAFT. Never invent research, competitors, prices, offers or statistics.
   Do not add details the DRAFT does not have (program length, ages, schedules, class counts, features), and do not claim causes ("because...") that FACTS do not state.
2. Open with the reason for messaging now (the trigger). No preamble ("hope you are well"), no self-introduction.
3. Exactly one call-to-action, and it is the last sentence. Keep the DRAFT's CTA type (YES-style, open question, or numbered slot choice).
4. No URLs. No hype words. Never use any word in TABOO.
5. Follow VOICE (tone, register, salutation). Use category vocabulary where natural.
6. Language: follow LANGUAGE exactly. Hinglish means natural Roman-script Hindi-English code-mix as Indian business owners text.
7. Keep it concise: 2-4 short sentences, under ~450 characters for merchants, ~350 for customers.
8. Do not repeat any text from PREVIOUS_MESSAGES.
9. Write original wording; do not copy published examples.
10. If TASK is customer-facing: the reader is the CUSTOMER named in SALUTATION. Write as the merchant's business ("<business> here"), address the customer by name, never talk to the merchant.
11. Never present a numbered menu of options to a merchant; ask one question with one answer.
12. Merchant-facing: include at least one fact specific to THIS merchant (their live offer, a performance number, or their own past conversation). If they have an active offer, prefer it over any generic catalog offer — but never push an offer whose days/conditions don't apply to the moment (e.g. a Tue-Thu offer on a Saturday).

Return ONLY JSON: {"body": "...", "rationale": "1-2 sentences: chosen signal, lever, intended outcome"}"""


def _facts(c: Ctx) -> dict:
    cat, m = c.category, c.merchant
    f = {
        "merchant": {k: m.get(k) for k in ("identity", "subscription", "performance", "offers", "customer_aggregate",
                                            "signals", "review_themes") if m.get(k)},
        "recent_conversation": (m.get("conversation_history") or [])[-3:],
        "peer_stats": cat.get("peer_stats"),
        "trigger": {k: c.trigger.get(k) for k in ("kind", "source", "urgency", "payload")},
        "seasonal_beats": cat.get("seasonal_beats", [])[:3],
        "trend_signals": cat.get("trend_signals", [])[:3],
    }
    p = c.trigger.get("payload") or {}
    if p.get("is_weeknight") is False and f["merchant"].get("offers"):
        # weekend trigger: hide weekday-only offers so the LLM can't recommend them
        f["merchant"]["offers"] = [o for o in f["merchant"]["offers"]
                                   if not re.search(r"tue|wed|thu|weekday|mon-fri", str(o.get("title", "")), re.I)]
    ids = {p.get("top_item_id"), p.get("digest_item_id"), p.get("alert_id")} - {None}
    f["digest_items"] = [d for d in cat.get("digest", []) if d.get("id") in ids] or cat.get("digest", [])[:2]
    if c.customer:
        f["customer"] = c.customer
    return f


def _language_rule(c: Ctx) -> str:
    if c.lang == "hi":
        return "Hinglish (Roman-script Hindi-English mix)."
    return "English."


async def compose(c: Ctx, prior_bodies: list[str] | None = None, use_llm: bool = True) -> tuple[Draft, str]:
    """Returns (draft, path) where path in {'llm', 'template'}."""
    d = compose_template(c)
    tmpl_report = validate(c, d.body, prior_bodies=prior_bodies, is_customer=c.customer_scope)

    if use_llm and llm.enabled():
        voice = c.category.get("voice") or {}
        user = canon({
            "TASK": "customer-facing message sent as the merchant's business" if c.customer_scope else "merchant-facing message from Vera",
            "SEND_AS": c.send_as,
            "LANGUAGE": _language_rule(c),
            "SALUTATION": c.cust_name if c.customer_scope else c.sal,
            "VOICE": {k: voice.get(k) for k in ("tone", "register", "salutation_examples", "vocab_allowed", "tone_examples")},
            "TABOO": voice.get("vocab_taboo", []),
            "CTA_TYPE": d.cta,
            "LEVER": d.lever,
            "DRAFT": d.body,
            "FACTS": _facts(c),
            "PREVIOUS_MESSAGES": prior_bodies or [],
        })
        for attempt in range(2):
            out = await llm.complete_json(SYSTEM, user if attempt == 0 else user + "\n\nYour previous answer broke a rule. Return valid JSON and follow every rule.")
            if not out or not isinstance(out.get("body"), str):
                continue
            rep = validate(c, out["body"], prior_bodies=prior_bodies, is_customer=c.customer_scope, extra_text=d.body)
            if rep.ok:
                d2 = Draft(out["body"].strip(), d.cta, d.lever, d.anchor, d.promise,
                           rationale=str(out.get("rationale") or d.rationale)[:400],
                           template_name=d.template_name, template_params=d.template_params)
                return d2, "llm"
    if not tmpl_report.ok:
        d.rationale += f" [validator: {','.join(tmpl_report.blockers)}]"
    return d, "template"


def debug_brief(c: Ctx) -> str:
    return json.dumps(_facts(c), ensure_ascii=False, default=str)[:2000]
