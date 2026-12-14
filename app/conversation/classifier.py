"""Rule-based inbound classifier (English + Hinglish). Deterministic and fast."""
from __future__ import annotations

import re

from ..util import norm_text

AUTO_REPLY_PATTERNS = [
    r"thank(s| you) for (contacting|reaching|your message|messaging)",
    r"(will|shall) (respond|reply|get back)( to you)? (shortly|soon|asap)",
    r"our team will (respond|reply|get back|contact)",
    r"(currently|presently) (unavailable|away|closed)",
    r"automated (assistant|message|reply|response)",
    r"\bauto[- ]?reply\b",
    r"this is an auto",
    r"business hours",
    r"aapki jaankari ke liye",
    r"hamari team tak",
    r"we have received your (message|query)",
]

OPT_OUT = [r"\bstop\b", r"unsubscribe", r"don'?t (message|text|contact|send)", r"do not (message|text|contact|send)",
           r"mat bhej", r"band karo", r"remove me", r"\bspam\b", r"leave me alone", r"block (you|kar)"]
HOSTILE = [r"\bidiot\b", r"\bstupid\b", r"\buseless\b", r"\bnonsense\b", r"\bfraud\b", r"\bscam\b", r"\bbakwas\b",
           r"\bpagal\b", r"\bbewakoof\b", r"shut up", r"\bwtf\b", r"\bdamn\b", r"\bbloody\b", r"get lost", r"chup"]
COMMIT = [r"let'?s do (it|this)", r"go ahead", r"\bproceed\b", r"ok(ay)? do it", r"\bdo it\b", r"start (it|now)",
          r"haan? kar(o| do| dijiye)", r"kar do", r"\bchalo\b", r"judna hai", r"want to join", r"i want to (start|join|go)",
          r"sign me up", r"\bconfirm(ed)?\b", r"go live", r"make it live", r"what'?s next", r"next step"]
ACCEPT = [r"^\s*(yes|yeah|yep|yup|ya|haan|han|ha|sure|ok|okay|okk|theek hai|thik hai|done|please|send|bhejo|bhej do|👍)\b",
          r"send (it|me|the)", r"please (send|share|do)", r"\binterested\b(?!.*not)"]
NOT_INTERESTED = [r"not interested", r"no thanks", r"nahi chahiye", r"\bno need\b", r"already have", r"not now,? thanks",
                  r"^\s*(no|nope|nahi|nah)\s*[.!]?\s*$", r"don'?t need"]
DEFER = [r"\blater\b", r"\bbusy\b", r"baad mein", r"\bkal\b", r"tomorrow", r"call (me )?later", r"after \d", r"next week",
         r"abhi nahi", r"in a meeting"]
QUESTION_START = r"^(how|what|why|when|where|who|which|can|could|is|are|does|do|kitna|kya|kab|kaise|kaun|kaha|kahan)\b"
OFF_TOPIC = [r"\bgst\b", r"income tax", r"\bitr\b", r"\bloan\b", r"\binsurance\b", r"\bvisa\b", r"\bpassport\b",
             r"\bcricket score\b", r"\bweather\b", r"\bjob\b", r"\brecipe\b", r"\bbitcoin\b", r"\bstock market\b",
             r"\bhomework\b", r"\bmovie\b", r"\belectricity bill\b", r"\btax filing\b", r"file my"]

PRIORITY = ["opt_out", "auto_reply", "hostile", "commit", "booking_choice", "not_interested", "accept", "defer",
            "off_topic", "question", "engaged_other"]


def _any(pats: list[str], text: str) -> bool:
    return any(re.search(p, text, re.I) for p in pats)


def is_canned(text: str) -> bool:
    return _any(AUTO_REPLY_PATTERNS, text)


def classify(text: str, *, from_role: str = "merchant", repeat_count: int = 0) -> list[str]:
    """Return all matching labels, highest priority first."""
    t = (text or "").strip()
    low = t.lower()
    labels: set[str] = set()
    if is_canned(low) or repeat_count >= 2:
        labels.add("auto_reply")
    if _any(OPT_OUT, low):
        labels.add("opt_out")
    if _any(HOSTILE, low):
        labels.add("hostile")
    if from_role == "customer" and re.fullmatch(r"\s*[1-3]\s*[.)!]?\s*", low) or (
            from_role == "customer" and re.search(r"\b(mon|tue|wed|thu|fri|sat|sun)\w*\b|\d\s?(am|pm)\b", low)):
        labels.add("booking_choice")
    if _any(COMMIT, low):
        labels.add("commit")
    if _any(NOT_INTERESTED, low):
        labels.add("not_interested")
    elif _any(ACCEPT, low):
        labels.add("accept")
    if _any(DEFER, low):
        labels.add("defer")
    if _any(OFF_TOPIC, low):
        labels.add("off_topic")
    if t.endswith("?") or re.search(QUESTION_START, low):
        labels.add("question")
    # an opt-out phrase inside a canned reply ("reply STOP to unsubscribe") is still a canned reply
    if "auto_reply" in labels and "opt_out" in labels and is_canned(low):
        labels.discard("opt_out")
    if not labels:
        labels.add("engaged_other")
    return [l for l in PRIORITY if l in labels]


def fingerprint(text: str) -> str:
    return norm_text(text)[:200]


HINGLISH_MARKERS = {"hai", "hain", "kya", "nahi", "haan", "karo", "kar", "mujhe", "aap", "aapka", "mera", "meri",
                    "kaise", "kitna", "chahiye", "bhai", "ji", "theek", "accha", "acha", "bhej", "baad", "abhi", "kal",
                    "yeh", "ye", "woh", "hum", "main", "tum", "batao", "karna", "judna", "kab"}


def detect_lang(text: str) -> str | None:
    if re.search(r"[ऀ-ॿ]", text or ""):
        return "hi"
    words = set(re.findall(r"[a-z]+", (text or "").lower()))
    if len(words & HINGLISH_MARKERS) >= 2 or (len(words) <= 4 and words & HINGLISH_MARKERS):
        return "hi"
    if len(words) >= 3:
        return "en"
    return None
