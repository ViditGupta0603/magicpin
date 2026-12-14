"""Tick planner: filter -> rank -> compose (concurrently, under a deadline) -> actions."""
from __future__ import annotations

import asyncio
import re
from datetime import timedelta

from ..config import settings
from ..store import ContextStore, ConversationStore, Turn
from ..util import parse_dt, sha, norm_text
from .composer import compose
from .context import Ctx
from .templates import compose_template

FAMILY_BONUS = {"knowledge": 3, "customer": 4, "performance": 3, "market": 2, "account": 2, "planning": 5, "generic": 0}


def _short_mid(mid: str) -> str:
    m = re.match(r"(m_\d+)", mid or "")
    return m.group(1).replace("_", "") if m else re.sub(r"\W", "", mid or "m")[:10]


def _conv_id(ctx: Ctx, convs: ConversationStore) -> str:
    who = _short_mid(ctx.merchant.get("merchant_id", ""))
    if ctx.customer_scope:
        cid = (ctx.customer or {}).get("customer_id", "")
        cm = re.match(r"(c_\d+)_([a-z]+)", cid)
        who += "_" + (f"{cm.group(1).replace('_', '')}{cm.group(2)}" if cm else re.sub(r"\W", "", cid)[:12])
    sk = re.sub(r"[^a-z0-9]+", "", str(ctx.trigger.get("suppression_key", "")).lower().split(":")[-1])[:12]
    base = f"conv_{who}_{ctx.kind}" + (f"_{sk}" if sk else "")
    return convs.unique_id(base)


def collect_candidates(trigger_ids: list[str], now_iso: str, store: ContextStore, convs: ConversationStore) -> list[tuple[float, str, Ctx]]:
    now = parse_dt(now_iso)
    out: list[tuple[float, str, Ctx]] = []
    for tid in dict.fromkeys(trigger_ids):           # dedupe, keep order
        trg = store.trigger(tid)
        if not trg:
            continue
        exp = parse_dt(trg.get("expires_at"))
        expired = bool(now and exp and exp <= now)   # judge lists it as available -> deprioritise, don't drop
        skey = trg.get("suppression_key") or f"trg:{tid}"
        if skey in convs.used_suppression:
            continue
        merchant = store.merchant(trg.get("merchant_id"))
        if not merchant:
            continue
        category = store.category(merchant.get("category_slug"))
        if not category:
            continue
        ms = convs.mstate(merchant.get("merchant_id"))
        customer = None
        if trg.get("scope") == "customer":
            customer = store.customer(trg.get("customer_id"))
            if not customer:
                continue
            consent = (customer.get("consent") or {}).get("scope") or []
            if not consent:
                continue
            if customer.get("state") == "churned" and trg.get("kind") not in ("winback_eligible", "customer_lapsed_hard"):
                continue
            recipient = customer.get("customer_id")
        else:
            if ms.opted_out:
                continue
            recipient = merchant.get("merchant_id")
        urgency = int(trg.get("urgency") or 1)
        last = convs.recipient_last.get(recipient)
        if now and last and now - last < timedelta(minutes=settings.FATIGUE_MINUTES) and urgency < 4:
            continue
        ctx = Ctx(category, merchant, trg, customer, now)
        score = 10 * urgency + FAMILY_BONUS.get(ctx.family, 0)
        if expired:
            score -= 25
        elif now and exp:
            hours = (exp - now).total_seconds() / 3600
            score += 5 if hours < 24 else (2 if hours < 72 else 0)
        if not ctx.is_placeholder:
            score += 3                                 # grounded payload
        out.append((score, tid, ctx))
    out.sort(key=lambda x: (-x[0], x[1]))
    return out


async def plan_tick(trigger_ids: list[str], now_iso: str, store: ContextStore, convs: ConversationStore) -> list[dict]:
    cands = collect_candidates(trigger_ids, now_iso, store, convs)
    picked: list[Ctx] = []
    seen_recipients: set[str] = set()
    for _, _, ctx in cands:
        rid = (ctx.customer or {}).get("customer_id") if ctx.customer_scope else ctx.merchant.get("merchant_id")
        if rid in seen_recipients:
            continue
        seen_recipients.add(rid)
        picked.append(ctx)
        if len(picked) >= settings.MAX_ACTIONS_PER_TICK:
            break
    if not picked:
        return []

    fallbacks = {id(c): compose_template(c) for c in picked}

    async def one(c: Ctx):
        try:
            return await compose(c)
        except Exception:  # noqa: BLE001
            return fallbacks[id(c)], "template"

    tasks = [asyncio.create_task(one(c)) for c in picked]
    done, pending = await asyncio.wait(tasks, timeout=settings.TICK_DEADLINE_S)
    for p in pending:
        p.cancel()

    actions = []
    now = parse_dt(now_iso)
    for c, task in zip(picked, tasks):
        if task in done and not task.cancelled() and task.exception() is None:
            draft, path = task.result()
        else:
            draft, path = fallbacks[id(c)], "template"
        conv_id = _conv_id(c, convs)
        mid = c.merchant.get("merchant_id")
        cid = (c.customer or {}).get("customer_id") if c.customer_scope else None
        skey = c.trigger.get("suppression_key") or f"trg:{c.trigger.get('id')}"
        conv = convs.get_or_create(conv_id, merchant_id=mid, customer_id=cid, trigger_id=c.trigger.get("id"),
                                   kind=c.kind, send_as=c.send_as, promise=draft.promise, anchor=draft.anchor, lang=c.lang)
        conv.turns.append(Turn("bot", draft.body, now_iso))
        conv.sent_hashes.add(sha(norm_text(draft.body)))
        conv.bot_turns += 1
        convs.used_suppression.add(skey)
        if now:
            convs.recipient_last[cid or mid] = now
        actions.append({
            "conversation_id": conv_id,
            "merchant_id": mid,
            "customer_id": cid,
            "send_as": c.send_as,
            "trigger_id": c.trigger.get("id"),
            "template_name": draft.template_name,
            "template_params": draft.template_params,
            "body": draft.body,
            "cta": draft.cta,
            "suppression_key": skey,
            "rationale": draft.rationale + ("" if path == "llm" else ""),
        })
    return actions
