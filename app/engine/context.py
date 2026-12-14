"""Ctx: one object bundling the 4 context layers + derived, deterministic helpers."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..util import human, parse_date

FAMILY = {
    # knowledge
    "research_digest": "knowledge", "regulation_change": "knowledge", "cde_opportunity": "knowledge",
    "supply_alert": "knowledge", "category_seasonal": "knowledge",
    # performance
    "perf_dip": "performance", "perf_spike": "performance", "seasonal_perf_dip": "performance",
    "milestone_reached": "performance", "review_theme_emerged": "performance",
    # market
    "competitor_opened": "market", "festival_upcoming": "market", "ipl_match_today": "market",
    # account
    "renewal_due": "account", "gbp_unverified": "account", "dormant_with_vera": "account",
    "winback_eligible": "account",
    # planning
    "active_planning_intent": "planning", "curious_ask_due": "planning",
    # customer
    "recall_due": "customer", "appointment_tomorrow": "customer", "customer_lapsed_soft": "customer",
    "customer_lapsed_hard": "customer", "chronic_refill_due": "customer", "trial_followup": "customer",
    "wedding_package_followup": "customer",
}

AUDIENCE = {"dentists": "patients", "pharmacies": "customers", "gyms": "members",
            "salons": "clients", "restaurants": "customers"}

METRIC_HI = {"views": "views", "calls": "calls", "directions": "direction requests",
             "ctr": "CTR", "leads": "leads"}


@dataclass
class Ctx:
    category: dict
    merchant: dict
    trigger: dict
    customer: dict | None = None
    now: datetime | None = None
    derived_numbers: set[float] = field(default_factory=set)

    # ---- basics --------------------------------------------------------------
    @property
    def kind(self) -> str:
        return str(self.trigger.get("kind") or "generic")

    @property
    def payload(self) -> dict:
        p = self.trigger.get("payload") or {}
        return {} if p.get("placeholder") else p

    @property
    def is_placeholder(self) -> bool:
        return bool((self.trigger.get("payload") or {}).get("placeholder"))

    @property
    def customer_scope(self) -> bool:
        return self.trigger.get("scope") == "customer" and self.customer is not None

    @property
    def family(self) -> str:
        if self.customer_scope:
            return "customer"
        f = FAMILY.get(self.kind, "generic")
        return "generic" if f == "customer" else f

    @property
    def send_as(self) -> str:
        return "merchant_on_behalf" if self.customer_scope else "vera"

    @property
    def slug(self) -> str:
        return self.category.get("slug") or self.merchant.get("category_slug") or ""

    @property
    def identity(self) -> dict:
        return self.merchant.get("identity") or {}

    @property
    def biz(self) -> str:
        return self.identity.get("name") or "your business"

    @property
    def owner(self) -> str:
        o = (self.identity.get("owner_first_name") or "").strip()
        o = re.sub(r"^(dr\.?\s+)", "", o, flags=re.I)
        return o

    @property
    def locality(self) -> str:
        return self.identity.get("locality") or self.identity.get("city") or ""

    @property
    def audience(self) -> str:
        return AUDIENCE.get(self.slug, "customers")

    # ---- language ----------------------------------------------------------
    @property
    def lang(self) -> str:
        """'hi' = Roman-script Hindi-English mix, 'en' = English."""
        if self.customer_scope:
            pref = str((self.customer.get("identity") or {}).get("language_pref", "en")).lower()
            return "hi" if pref.startswith("hi") else "en"
        langs = [str(x).lower() for x in self.identity.get("languages", [])]
        code_mix = str((self.category.get("voice") or {}).get("code_mix", ""))
        return "hi" if "hi" in langs and code_mix.startswith("hindi") else "en"

    def t(self, en: str, hi: str) -> str:
        return hi if self.lang == "hi" else en

    @property
    def sal(self) -> str:
        """Merchant-facing salutation honoring the category's salutation_examples."""
        if not self.owner:
            return self.t(f"Hi {self.biz} team", f"{self.biz} team")
        if self.slug == "dentists":
            return f"Dr. {self.owner}"
        return self.t(f"Hi {self.owner}", f"{self.owner} ji")

    @property
    def cust_name(self) -> str:
        return ((self.customer or {}).get("identity") or {}).get("name") or ""

    # ---- data access ---------------------------------------------------------
    @property
    def perf(self) -> dict:
        return self.merchant.get("performance") or {}

    @property
    def peer(self) -> dict:
        return self.category.get("peer_stats") or {}

    @property
    def agg(self) -> dict:
        return self.merchant.get("customer_aggregate") or {}

    @property
    def active_offers(self) -> list[str]:
        return [o.get("title") for o in self.merchant.get("offers", []) if o.get("status") == "active" and o.get("title")]

    def best_offer(self, keywords: list[str] | None = None) -> tuple[str | None, str]:
        """Return (offer_title, source). The merchant's own active offers always win (keyword-matched first);
        catalog service+price offers are used only when the merchant has no live offer."""
        kws = [k.lower() for k in (keywords or []) if len(k) > 2]
        own = self.active_offers
        if own:
            for k in kws:
                for title in own:
                    if k in title.lower():
                        return title, "merchant"
            return own[0], "merchant"
        catalog = [o.get("title") for o in self.category.get("offer_catalog", [])
                   if o.get("type") in ("service_at_price", None) and o.get("title")] or \
                  [o.get("title") for o in self.category.get("offer_catalog", []) if o.get("title")]
        for k in kws:
            for title in catalog:
                if k in title.lower():
                    return title, "catalog"
        return (catalog[0], "catalog") if catalog else (None, "")

    def digest(self, item_id: str | None) -> dict | None:
        for d in self.category.get("digest", []):
            if d.get("id") == item_id:
                return d
        return None

    def digest_of_kind(self, kinds: tuple[str, ...]) -> dict | None:
        for d in self.category.get("digest", []):
            if d.get("kind") in kinds:
                return d
        return None

    def seasonal_beat(self, hint: str = "") -> dict | None:
        beats = self.category.get("seasonal_beats", [])
        if not beats:
            return None
        h = hint.lower()
        months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
        for b in beats:
            mr = str(b.get("month_range", "")).lower()
            if h and any(m in h and m in mr for m in months):
                return b
        if self.now:
            cur = months[self.now.month - 1]
            for b in beats:
                mr = str(b.get("month_range", "")).lower()
                parts = [p.strip()[:3] for p in mr.split("-")]
                if cur in parts or (len(parts) == 2 and parts[0] in months and parts[1] in months
                                    and _month_in(months.index(parts[0]), months.index(parts[1]), self.now.month - 1)):
                    return b
        return None

    def cohort_for(self, segment: str | None) -> tuple[str, int] | None:
        """Match a digest patient_segment to a customer_aggregate count, e.g. high_risk_adults -> high_risk_adult_count."""
        if not segment:
            return None
        seg = segment.lower().rstrip("s")
        for k, v in self.agg.items():
            if isinstance(v, (int, float)) and k.endswith("_count") and k[:-6].rstrip("s") in seg:
                return human(k[:-6]), int(v)
        return None

    def agg_count(self, *needles: str) -> tuple[str, int] | None:
        for k, v in self.agg.items():
            if isinstance(v, (int, float)) and any(n in k for n in needles):
                return human(k.replace("_count", "")), int(v)
        return None

    def derive(self, x: float) -> float:
        """Register a number computed by code so the validator accepts it."""
        self.derived_numbers.add(round(float(x), 1))
        return x

    def days_until(self, iso: Any) -> int | None:
        d = parse_date(iso)
        if not d or not self.now:
            return None
        return (d - self.now.date()).days


def _month_in(a: int, b: int, m: int) -> bool:
    return a <= m <= b if a <= b else (m >= a or m <= b)
