"""Model-pool rotation: quota/overload errors move to the next model; budget exhaustion falls back (None)."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings          # noqa: E402
from app.llm import client               # noqa: E402


def _err(code: int, body: dict) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "https://x")
    return httpx.HTTPStatusError("e", request=req, response=httpx.Response(code, json=body, request=req))


DAILY = {"error": {"details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
                               {"retryDelay": "3600s"}]}}


def _setup(monkeypatch, behaviour):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "LLM_API_KEY", "k")
    monkeypatch.setattr(settings, "LLM_MODEL", "m-a,m-b,m-c")
    monkeypatch.setattr(settings, "LLM_RPM", 2)
    monkeypatch.setattr(settings, "LLM_RATE_WAIT_S", 0)
    client._pool.clear()
    client.reset_cache()
    calls = []

    async def fake_call(system, user, timeout, model):
        calls.append(model)
        return behaviour(model)
    monkeypatch.setattr(client, "_call", fake_call)
    return calls


def test_rotation_on_daily_quota_and_503(monkeypatch):
    def beh(model):
        if model == "m-a":
            raise _err(429, DAILY)
        if model == "m-b":
            raise _err(503, {"error": {}})
        return '{"body": "ok"}'
    calls = _setup(monkeypatch, beh)
    out = asyncio.run(client.complete_json("s", "u1", timeout=10))
    assert out == {"body": "ok"} and calls == ["m-a", "m-b", "m-c"]
    st = {m["name"]: m for m in client.debug_state()["models"]}
    assert st["m-a"]["blocked_for_s"] > 3000 and st["m-b"]["blocked_for_s"] > 0
    # next call goes straight to m-c (others parked)
    calls.clear()
    asyncio.run(client.complete_json("s", "u2", timeout=10))
    assert calls == ["m-c"]


def test_budget_exhaustion_returns_none(monkeypatch):
    calls = _setup(monkeypatch, lambda m: '{"body": "ok"}')
    results = [asyncio.run(client.complete_json("s", f"u{i}", timeout=10)) for i in range(8)]
    assert sum(r is not None for r in results) == 6          # 3 models x 2 RPM
    assert results[-1] is None and len(calls) == 6


def test_cache_is_deterministic(monkeypatch):
    calls = _setup(monkeypatch, lambda m: '{"body": "' + m + '"}')
    a = asyncio.run(client.complete_json("s", "same", timeout=10))
    b = asyncio.run(client.complete_json("s", "same", timeout=10))
    assert a == b and len(calls) == 1
