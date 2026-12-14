"""In-memory stores: versioned contexts, conversations, per-merchant state, suppression ledger."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

SCOPES = ("category", "merchant", "customer", "trigger")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class Versioned:
    version: int
    payload: dict
    stored_at: str


class ContextStore:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.data: dict[str, dict[str, Versioned]] = {s: {} for s in SCOPES}
        self.triggers_by_merchant: dict[str, set[str]] = {}
        self.customers_by_merchant: dict[str, set[str]] = {}

    # -- writes -------------------------------------------------------------
    def put(self, scope: str, context_id: str, version: int, payload: dict) -> tuple[int, dict]:
        """Returns (http_status, body): new/higher version stored, same version no-op, lower version 409."""
        cur = self.data[scope].get(context_id)
        if cur is not None:
            if version == cur.version:
                return 200, {"accepted": True, "ack_id": f"ack_{context_id}_v{version}", "stored_at": cur.stored_at}
            if version < cur.version:
                return 409, {"accepted": False, "reason": "stale_version", "current_version": cur.version}
        stored_at = utc_now_iso()
        self.data[scope][context_id] = Versioned(version, payload, stored_at)
        if scope == "trigger":
            mid = payload.get("merchant_id")
            if mid:
                self.triggers_by_merchant.setdefault(mid, set()).add(context_id)
        elif scope == "customer":
            mid = payload.get("merchant_id")
            if mid:
                self.customers_by_merchant.setdefault(mid, set()).add(context_id)
        return 200, {"accepted": True, "ack_id": f"ack_{context_id}_v{version}", "stored_at": stored_at}

    # -- reads --------------------------------------------------------------
    def get(self, scope: str, context_id: str | None) -> dict | None:
        if not context_id:
            return None
        v = self.data[scope].get(context_id)
        return v.payload if v else None

    def category(self, slug: str | None) -> dict | None:
        return self.get("category", slug)

    def merchant(self, mid: str | None) -> dict | None:
        return self.get("merchant", mid)

    def customer(self, cid: str | None) -> dict | None:
        return self.get("customer", cid)

    def trigger(self, tid: str | None) -> dict | None:
        return self.get("trigger", tid)

    def counts(self) -> dict[str, int]:
        return {s: len(self.data[s]) for s in SCOPES}


@dataclass
class Turn:
    role: str            # bot | merchant | customer
    body: str
    ts: str = ""
    label: str | None = None


@dataclass
class Conversation:
    conversation_id: str
    merchant_id: str | None
    customer_id: str | None = None
    trigger_id: str | None = None
    kind: str | None = None
    send_as: str = "vera"
    promise: str = ""            # what the bot offered to do
    anchor: str = ""             # the main fact the conversation is about
    turns: list[Turn] = field(default_factory=list)
    state: str = "open"          # open | action_mode | ended
    sent_hashes: set[str] = field(default_factory=set)
    bot_turns: int = 0
    offtopic_count: int = 0
    lang: str = "en"

    def bot_bodies(self) -> list[str]:
        return [t.body for t in self.turns if t.role == "bot"]


@dataclass
class MerchantState:
    opted_out: bool = False
    hostile_count: int = 0
    autoreply_fps: Counter = field(default_factory=Counter)
    autoreply_count: int = 0
    last_proactive_at: datetime | None = None


class ConversationStore:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.convs: dict[str, Conversation] = {}
        self.merchants: dict[str, MerchantState] = {}
        self.recipient_last: dict[str, datetime] = {}
        self.used_suppression: set[str] = set()

    def mstate(self, mid: str | None) -> MerchantState:
        key = mid or "_unknown"
        if key not in self.merchants:
            self.merchants[key] = MerchantState()
        return self.merchants[key]

    def get_or_create(self, conv_id: str, **kw: Any) -> Conversation:
        if conv_id not in self.convs:
            self.convs[conv_id] = Conversation(conversation_id=conv_id, **kw)
        return self.convs[conv_id]

    def unique_id(self, base: str) -> str:
        cid, i = base, 2
        while cid in self.convs:
            cid = f"{base}_{i}"
            i += 1
        return cid


contexts = ContextStore()
conversations = ConversationStore()
