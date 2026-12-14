"""Output validator: blockers (must regenerate / fall back) + quality warnings."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..util import NUM_RE, canon, norm_text, numbers_in
from .context import Ctx

URL_RE = re.compile(r"(https?://|www\.|\b[a-z0-9-]+\.(com|in|co|org|net|io|app)\b)", re.I)
GLOBAL_TABOO = ["guaranteed", "100% safe", "miracle", "best in city", "amazing deal"]
PREAMBLE = ["hope you are", "hope you're", "i am reaching out", "i'm reaching out", "i hope this"]
SMALL_OK = {1, 2, 3, 5, 10}   # phrasing numbers only ("2 min", "10 min", "Reply 1 or 2", "5-point")
CAP_SEQ = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+)+)\b")
COMMON_CAPS = {"Reply", "Google", "WhatsApp", "Hi", "Dr", "YES", "STOP", "Key", "Quick", "Open", "Your", "Next", "Peer",
               "Deadline", "Reminder", "Thanks", "Live", "Draft", "Main", "Ek", "Aapka", "Aapki", "Aapke", "Bas",
               "Sabse", "Isse", "Abhi", "Agla", "Context", "Wed", "Thu", "Fri", "Sat", "Sun", "Mon", "Tue"}


@dataclass
class Report:
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blockers


def allowed_numbers(c: Ctx, extra_text: str = "") -> set[float]:
    blob = canon([c.category, c.merchant, c.trigger, c.customer or {}]) + " " + extra_text
    nums: set[float] = set()
    for m in NUM_RE.findall(blob):
        try:
            v = float(m.replace(",", ""))
        except ValueError:
            continue
        nums.add(round(v, 1))
        nums.add(round(v))
    # fractional floats as percentages (0.021 -> 2.1)
    for m in re.findall(r"-?\d*\.\d+", blob):
        try:
            v = abs(float(m))
        except ValueError:
            continue
        if v <= 1.5:
            nums.add(round(v * 100, 1))
            nums.add(round(v * 100))
    for v in c.derived_numbers:
        nums.add(round(v, 1))
        nums.add(round(v))
    return nums


RUPEE_RE = re.compile(r"(?:₹|rs\.?\s?|inr\s?)\s?(\d[\d,]*(?:\.\d+)?)", re.I)
PRICE_KEYS = re.compile(r"(amount|price|value|fee|mrp|cost|ltv|lifetime_value)", re.I)


def allowed_rupees(c: Ctx, extra_text: str = "") -> set[float]:
    """Money amounts must come from this merchant/category/trigger/customer: a ₹ figure in the text or a price-like field."""
    out: set[float] = set()
    blobs = [c.category.get("offer_catalog", []), c.merchant, c.trigger, c.customer or {},
             [d for d in c.category.get("digest", [])], c.category.get("peer_stats", {})]
    text = canon(blobs) + " " + extra_text
    for m in RUPEE_RE.findall(text):
        out.add(round(float(m.replace(",", "")), 1))

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if isinstance(v, (int, float)) and PRICE_KEYS.search(k):
                    out.add(round(float(v), 1))
                elif isinstance(v, str) and PRICE_KEYS.search(k) and re.fullmatch(r"\d+(\.\d+)?", v):
                    out.add(round(float(v), 1))
                walk(v)
        elif isinstance(o, list):
            for x in o:
                walk(x)
    walk(blobs)
    return out


def taboo_list(c: Ctx) -> list[str]:
    raw = (c.category.get("voice") or {}).get("vocab_taboo", [])
    out = [re.sub(r"\s*\(.*?\)", "", t).strip().lower() for t in raw]
    return [t for t in out + GLOBAL_TABOO if t]


def validate(c: Ctx, body: str, *, prior_bodies: list[str] | None = None, first_turn: bool = True,
             is_customer: bool = False, extra_text: str = "") -> Report:
    r = Report()
    b = (body or "").strip()
    if not b:
        r.blockers.append("empty_body")
        return r

    # 1. number provenance
    allowed = allowed_numbers(c, extra_text)
    for n in numbers_in(b):
        if round(n, 1) in allowed or round(n) in allowed or n in SMALL_OK:
            continue
        r.blockers.append(f"unsourced_number:{n:g}")

    # 1b. money must be a real price from this context
    rupees = allowed_rupees(c, extra_text)
    for m in RUPEE_RE.findall(b):
        v = round(float(m.replace(",", "")), 1)
        if v not in rupees:
            r.blockers.append(f"unsourced_price:{m}")

    # 2. proper-noun sequences must exist in context
    ctx_blob = canon([c.category, c.merchant, c.trigger, c.customer or {}]).lower() + " " + extra_text.lower()
    for seq in CAP_SEQ.findall(b):
        words = [w for w in seq.split() if w not in COMMON_CAPS]
        if len(words) >= 2 and " ".join(words).lower() not in ctx_blob:
            r.warnings.append(f"unknown_name:{seq}")

    # 3. taboo
    low = b.lower()
    for t in taboo_list(c):
        if t in low:
            r.blockers.append(f"taboo:{t}")

    # 4. URL
    if URL_RE.search(b):
        r.blockers.append("url")

    # 5. single CTA
    if len(re.findall(r"\breply\b", low)) > 1:
        r.blockers.append("multiple_cta")

    # 5b. menus of options are only allowed for customer slot booking
    if not is_customer and re.search(r"(^|\n)\s*[1-3][.)]\s", b):
        r.blockers.append("multiple_cta")
    # 5c. customer-facing copy must address the customer, not the merchant
    if is_customer and c.cust_name and c.cust_name.lower() not in low:
        r.blockers.append("wrong_addressee")

    # 5d. no weekday-only offer on a weekend trigger (e.g. a Tue-Thu offer on a Saturday IPL match)
    if (c.trigger.get("payload") or {}).get("is_weeknight") is False:
        for o in c.active_offers + [x.get("title", "") for x in c.category.get("offer_catalog", [])]:
            if o and re.search(r"tue|wed|thu|weekday|mon-fri", o, re.I) and o.lower()[:18] in low:
                r.blockers.append("offer_not_valid_today")
                break
        if "offer_not_valid_today" not in r.blockers and any(
                re.search(r"tue|wed|thu|weekday|mon-fri", o, re.I) and re.search(r"buy\s*1|bogo|b1g1", o, re.I)
                for o in c.active_offers) and re.search(r"\bb1g1\b|\bbogo\b|buy\s*(1|one)\s*get", low):
            r.blockers.append("offer_not_valid_today")

    # 6. repetition
    nb = norm_text(b)
    for pb in prior_bodies or []:
        npb = norm_text(pb)
        if nb == npb:
            r.blockers.append("verbatim_repeat")
            break
        a, s = set(nb.split()), set(npb.split())
        if a and s and len(a & s) / len(a | s) > 0.85:
            r.blockers.append("near_repeat")
            break

    # quality warnings
    if any(p in low for p in PREAMBLE):
        r.warnings.append("preamble")
    if not first_turn and re.search(r"\b(i am|i'm|main) vera\b", low):
        r.warnings.append("reintroduction")
    if not is_customer and c.owner and c.owner.lower() not in low:
        r.warnings.append("no_owner_name")
    if len(b) > 600:
        r.warnings.append("long")
    return r
