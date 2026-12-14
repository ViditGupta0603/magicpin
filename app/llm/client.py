"""Provider-agnostic async LLM client (Anthropic / OpenAI / Gemini) with caching and a circuit breaker.

temperature=0 + an input-hash cache => deterministic outputs for identical inputs.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any

import httpx

from ..config import settings
from ..util import sha

_cache: dict[str, str] = {}
_sem: asyncio.Semaphore | None = None


class ModelSlot:
    """Per-model budget: sliding-window RPM limiter + cooldown after quota/overload errors."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[float] = []
        self.blocked_until = 0.0
        self.ok = 0
        self.errors: dict[str, int] = {}

    def _trim(self, now: float) -> None:
        while self.calls and now - self.calls[0] > 60:
            self.calls.pop(0)

    def available(self, now: float) -> bool:
        self._trim(now)
        return now >= self.blocked_until and len(self.calls) < settings.LLM_RPM

    def next_free_at(self, now: float) -> float:
        self._trim(now)
        t = self.blocked_until
        if len(self.calls) >= settings.LLM_RPM:
            t = max(t, self.calls[0] + 60.05)
        return max(t, now)

    def block(self, seconds: float, why: str) -> None:
        self.blocked_until = max(self.blocked_until, time.monotonic() + seconds)
        self.errors[why] = self.errors.get(why, 0) + 1


_pool: list[ModelSlot] = []


def models() -> list[str]:
    return [m.strip() for m in settings.LLM_MODEL.split(",") if m.strip()]


def _get_pool() -> list[ModelSlot]:
    names = models()
    if [s.name for s in _pool] != names:
        _pool[:] = [ModelSlot(n) for n in names]
    return _pool


async def _take_model(deadline: float) -> ModelSlot | None:
    """First model (in configured priority order) with budget; waits only until `deadline`."""
    while True:
        now = time.monotonic()
        pool = _get_pool()
        for slot in pool:
            if slot.available(now):
                slot.calls.append(now)
                return slot
        if not pool:
            return None
        nxt = min(s.next_free_at(now) for s in pool)
        if nxt > deadline:
            return None
        await asyncio.sleep(max(0.05, nxt - now))


def _semaphore() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(settings.LLM_CONCURRENCY)
    return _sem


def enabled() -> bool:
    return settings.llm_enabled()


def reset_cache() -> None:
    _cache.clear()


def _cooldown_for_429(resp: httpx.Response) -> tuple[float, str]:
    """Daily-quota 429 -> park the model for its retryDelay (up to 24h); per-minute 429 -> 20s."""
    try:
        err = resp.json().get("error", {})
        details = err.get("details", [])
        quota_ids = [v.get("quotaId", "") for d in details for v in d.get("violations", [])]
        delay = next((d.get("retryDelay") for d in details if d.get("retryDelay")), None)
        secs = float(str(delay).rstrip("s")) if delay else None
        if any("PerDay" in q for q in quota_ids):
            return min(secs or 3600, 86400), "429_daily"
        return min(max(secs or 20, 5), 120), "429_minute"
    except Exception:  # noqa: BLE001
        return 20, "429"


async def _call(system: str, user: str, timeout: float, model: str) -> str:
    prov, key = settings.LLM_PROVIDER.lower(), settings.LLM_API_KEY
    async with httpx.AsyncClient(timeout=timeout) as cx:
        if prov == "anthropic":
            r = await cx.post("https://api.anthropic.com/v1/messages",
                              headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                              json={"model": model, "max_tokens": 700, "temperature": 0, "system": system,
                                    "messages": [{"role": "user", "content": user}]})
            r.raise_for_status()
            return "".join(b.get("text", "") for b in r.json().get("content", []))
        if prov == "openai":
            r = await cx.post("https://api.openai.com/v1/chat/completions",
                              headers={"Authorization": f"Bearer {key}"},
                              json={"model": model, "temperature": 0, "seed": 7,
                                    "response_format": {"type": "json_object"},
                                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]
        if prov == "gemini":
            base = ("https://aiplatform.googleapis.com/v1/publishers/google/models"
                    if settings.LLM_GEMINI_ENDPOINT == "vertex"
                    else "https://generativelanguage.googleapis.com/v1beta/models")
            from .models import thinking_config
            gen = {"temperature": 0, "responseMimeType": "application/json", "maxOutputTokens": 2048}
            tc = thinking_config(model)
            payload = {"systemInstruction": {"parts": [{"text": system}]},
                       "contents": [{"role": "user", "parts": [{"text": user}]}],
                       "generationConfig": {**gen, **({"thinkingConfig": tc} if tc else {})}}
            r = await cx.post(f"{base}/{model}:generateContent", headers={"x-goog-api-key": key}, json=payload)
            if r.status_code == 400 and tc:            # model rejected the thinking config -> retry without it
                payload["generationConfig"] = gen
                r = await cx.post(f"{base}/{model}:generateContent", headers={"x-goog-api-key": key}, json=payload)
            r.raise_for_status()
            parts = r.json()["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts if not p.get("thought"))
    raise RuntimeError(f"unknown provider {prov}")


def parse_json(text: str) -> dict | None:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


async def complete_json(system: str, user: str, timeout: float | None = None) -> dict | None:
    """Try models in priority order within the time budget. Returns parsed JSON or None (caller falls back). Never raises."""
    if not enabled():
        return None
    key = sha(",".join(models()) + "\n" + system + "\n" + user)
    if key in _cache:
        return parse_json(_cache[key])
    t = timeout or settings.LLM_TIMEOUT_S
    start = time.monotonic()
    budget_end = start + t
    tried: set[str] = set()
    while True:
        wait_deadline = min(budget_end - 2, time.monotonic() + settings.LLM_RATE_WAIT_S)
        slot = await _take_model(wait_deadline)
        if slot is None or slot.name in tried:
            return None
        tried.add(slot.name)
        remaining = budget_end - time.monotonic()
        if remaining < 2:
            return None
        try:
            async with _semaphore():
                text = await asyncio.wait_for(_call(system, user, remaining, slot.name), timeout=remaining)
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            if code == 429:
                secs, why = _cooldown_for_429(e.response)
                slot.block(secs, why)
            elif code in (500, 502, 503, 504):
                slot.block(30, f"{code}")
            else:
                slot.block(300, f"{code}")          # 400/404: model unusable for this request shape
            continue
        except Exception:  # noqa: BLE001 — timeout / network
            slot.block(15, "timeout")
            continue
        out = parse_json(text)
        if out is None:
            slot.errors["bad_json"] = slot.errors.get("bad_json", 0) + 1
            continue
        slot.ok += 1
        _cache[key] = text
        return out


def autoconfigure(log=print) -> None:
    """If provider is gemini and model/endpoint are unset, discover them (blocking; call once at startup)."""
    if settings.LLM_PROVIDER.lower() != "gemini" or not settings.LLM_API_KEY:
        return
    if settings.LLM_MODEL and settings.LLM_GEMINI_ENDPOINT:
        return
    from .models import discover
    model, endpoint = discover(settings.LLM_API_KEY, log=log)
    if model:
        settings.LLM_MODEL = settings.LLM_MODEL or model
        settings.LLM_GEMINI_ENDPOINT = endpoint or "ai_studio"
        log(f"LLM auto-configured: gemini / {settings.LLM_MODEL} via {settings.LLM_GEMINI_ENDPOINT}")
    else:
        log("LLM auto-configure failed; running on deterministic templates.")


def debug_state() -> dict[str, Any]:
    now = time.monotonic()
    return {"enabled": enabled(), "cache_size": len(_cache), "provider": settings.LLM_PROVIDER,
            "models": [{"name": s.name, "ok": s.ok, "errors": s.errors, "calls_last_min": len(s.calls),
                        "blocked_for_s": max(0, round(s.blocked_until - now))} for s in _get_pool()]}
