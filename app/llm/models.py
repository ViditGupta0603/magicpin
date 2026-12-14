"""Gemini model discovery: list the models a key can use and pick the best fast one.

Supports both key types:
  * Google AI Studio keys      -> generativelanguage.googleapis.com (can list models)
  * Vertex AI express-mode keys -> aiplatform.googleapis.com (no list API; we probe known model ids)
"""
from __future__ import annotations

import re
import time

import httpx

AI_STUDIO = "https://generativelanguage.googleapis.com/v1beta"
VERTEX = "https://aiplatform.googleapis.com/v1/publishers/google/models"

# Probe order for Vertex keys (newest first); the first that answers wins.
VERTEX_CANDIDATES = [
    "gemini-3-flash", "gemini-3-flash-preview", "gemini-3.0-flash",
    "gemini-2.5-flash", "gemini-2.0-flash-001", "gemini-2.0-flash",
    "gemini-3-pro-preview", "gemini-2.5-pro",
]

EXCLUDE = re.compile(r"(image|tts|audio|live|embedding|vision|thinking-exp|learnlm|gemma|aqa|veo|imagen|robotics|computer-use|native)", re.I)


def _version(name: str) -> float:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
    return float(m.group(1)) if m else 0.0


def rank(names: list[str]) -> list[str]:
    """Prefer: newest version, 'flash' (not lite), stable over preview/exp."""
    def score(n: str):
        n = n.split("/")[-1]
        return (
            2 if ("flash" in n and "lite" not in n) else (1 if "flash" in n else 0),   # speed class first
            _version(n),
            0 if re.search(r"preview|exp", n) else 1,
            -len(n),
        )
    good = [n.split("/")[-1] for n in names if "gemini" in n and not EXCLUDE.search(n)]
    return sorted(dict.fromkeys(good), key=score, reverse=True)


def list_ai_studio(key: str, timeout: float = 15) -> tuple[int, list[str], str]:
    r = httpx.get(f"{AI_STUDIO}/models", params={"pageSize": 200}, headers={"x-goog-api-key": key}, timeout=timeout)
    if r.status_code != 200:
        return r.status_code, [], r.text[:300]
    names = [m["name"] for m in r.json().get("models", []) if "generateContent" in m.get("supportedGenerationMethods", [])]
    return 200, names, ""


def thinking_config(model: str) -> dict | None:
    """Minimise hidden 'thinking' latency: 3.x -> thinkingLevel low; 2.5 flash -> budget 0."""
    if re.search(r"gemini-3", model):
        return {"thinkingLevel": "low"}
    if re.search(r"gemini-2\.5-flash", model):
        return {"thinkingBudget": 0}
    return None


def probe(endpoint: str, model: str, key: str, timeout: float = 20) -> tuple[bool, float, str]:
    body = {"contents": [{"role": "user", "parts": [{"text": 'Reply with JSON {"ok": true}'}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 20}}
    url = (f"{AI_STUDIO}/models/{model}:generateContent" if endpoint == "ai_studio"
           else f"{VERTEX}/{model}:generateContent")
    t0 = time.monotonic()
    try:
        r = httpx.post(url, headers={"x-goog-api-key": key}, json=body, timeout=timeout)
    except httpx.HTTPError as e:
        return False, 0.0, str(e)[:200]
    dt = time.monotonic() - t0
    return r.status_code == 200, dt, "" if r.status_code == 200 else f"HTTP {r.status_code}: {r.text[:200]}"


def discover(key: str, log=print) -> tuple[str | None, str | None]:
    """Return (model_id, endpoint) or (None, None)."""
    status, names, err = list_ai_studio(key)
    if status == 200 and names:
        ranked = rank(names)
        log(f"AI Studio key — {len(names)} generateContent models; top picks: {ranked[:6]}")
        for m in ranked[:6]:
            ok, dt, e = probe("ai_studio", m, key)
            log(f"  probe {m}: {'OK' if ok else 'FAIL'} {dt:.1f}s {e}")
            if ok:
                return m, "ai_studio"
    else:
        log(f"AI Studio list failed ({status}): {err.strip()[:160]} — trying Vertex AI express endpoint")
    for m in VERTEX_CANDIDATES:
        ok, dt, e = probe("vertex", m, key)
        log(f"  vertex probe {m}: {'OK' if ok else 'FAIL'} {dt:.1f}s {e[:120]}")
        if ok:
            return m, "vertex"
    return None, None
