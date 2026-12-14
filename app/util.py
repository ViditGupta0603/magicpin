"""Small formatting / parsing helpers shared across the engine."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timezone
from typing import Any

NUM_RE = re.compile(r"(?<![A-Za-z\d])\d[\d,]*(?:\.\d+)?")


def indian_int(n: float) -> str:
    """1234567 -> '12,34,567' (Indian grouping)."""
    n = int(round(n))
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if n < 0 else "") + s


def rupees(n: float) -> str:
    return "₹" + indian_int(n)


def pct(x: float) -> str:
    """0.021 -> '2.1%', -0.5 -> '50%' (absolute value; caller adds direction words)."""
    v = abs(x) * 100
    if v < 10:
        s = f"{v:.1f}".rstrip("0").rstrip(".")
    else:
        s = f"{v:.0f}"
    return s + "%"


def parse_dt(s: Any) -> datetime | None:
    if not s or not isinstance(s, str):
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d
    except ValueError:
        return None


def parse_date(s: Any) -> date | None:
    d = parse_dt(s)
    return d.date() if d else None


def fmt_date(s: Any, with_year: bool = True) -> str:
    """'2026-05-12' -> '12 May 2026'."""
    d = parse_date(s)
    if not d:
        return str(s)
    return f"{d.day} {d.strftime('%b')}" + (f" {d.year}" if with_year else "")


def human(slug: Any) -> str:
    return str(slug).replace("_", " ").strip()


def sha(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)


def norm_text(s: str) -> str:
    """Normalise a message for repeat / fingerprint detection."""
    s = s.lower()
    s = re.sub(r"[\d\W_]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def numbers_in(text: str) -> list[float]:
    out = []
    for m in NUM_RE.findall(text or ""):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def first_sentence(text: str, max_len: int = 170) -> str:
    if not text:
        return ""
    s = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    return s if len(s) <= max_len else ""
