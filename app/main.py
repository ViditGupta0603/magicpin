"""FastAPI entrypoint: /v1/context, /v1/tick, /v1/reply, /v1/healthz, /v1/metadata, /v1/teardown."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .config import settings
from .conversation.policy import handle_reply
from .engine.planner import plan_tick
from .llm import client as llm
from .store import SCOPES, contexts, conversations

log = logging.getLogger("vera")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

app = FastAPI(title="Vera Message Engine", version=settings.BOT_VERSION)
START = time.time()
_ctx_lock = asyncio.Lock()


@app.on_event("startup")
async def _startup() -> None:
    await asyncio.to_thread(llm.autoconfigure, log.info)
    log.info("LLM enabled=%s provider=%s model=%s", llm.enabled(), settings.LLM_PROVIDER, settings.LLM_MODEL)


@app.exception_handler(RequestValidationError)
async def _bad_request(_: Request, exc: RequestValidationError):
    return JSONResponse(status_code=400, content={"accepted": False, "reason": "malformed", "details": str(exc)[:300]})


@app.exception_handler(Exception)
async def _any_error(request: Request, exc: Exception):
    log.exception("unhandled error on %s", request.url.path)
    path = request.url.path
    if path.endswith("/tick"):
        return JSONResponse(status_code=200, content={"actions": []})
    if path.endswith("/reply"):
        return JSONResponse(status_code=200, content={"action": "wait", "wait_seconds": 1800,
                                                      "rationale": "Internal error; backing off instead of sending a broken message."})
    return JSONResponse(status_code=500, content={"error": "internal"})


async def _json(request: Request) -> dict | None:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else None
    except Exception:  # noqa: BLE001
        return None


@app.get("/v1/healthz")
async def healthz():
    return {"status": "ok", "uptime_seconds": int(time.time() - START), "contexts_loaded": contexts.counts()}


@app.get("/v1/metadata")
async def metadata():
    return {
        "team_name": settings.TEAM_NAME,
        "team_members": settings.TEAM_MEMBERS,
        "model": settings.LLM_MODEL or "deterministic-templates",
        "approach": "Deterministic decision layer (trigger ranking, signal selection, fact sheet) + "
                    "LLM copy polish under a provenance validator, with grounded template fallback; "
                    "rule-based conversation policy (auto-reply, intent, opt-out, off-topic).",
        "contact_email": settings.CONTACT_EMAIL,
        "version": settings.BOT_VERSION,
        "submitted_at": settings.SUBMITTED_AT,
    }


@app.post("/v1/context")
async def push_context(request: Request):
    b = await _json(request)
    if b is None:
        return JSONResponse(status_code=400, content={"accepted": False, "reason": "malformed", "details": "body must be a JSON object"})
    scope, cid, ver, payload = b.get("scope"), b.get("context_id"), b.get("version"), b.get("payload")
    if scope not in SCOPES:
        return JSONResponse(status_code=400, content={"accepted": False, "reason": "invalid_scope", "details": f"scope must be one of {list(SCOPES)}"})
    if not isinstance(cid, str) or not cid or not isinstance(payload, dict):
        return JSONResponse(status_code=400, content={"accepted": False, "reason": "malformed", "details": "context_id and payload are required"})
    try:
        ver = int(ver)
    except (TypeError, ValueError):
        return JSONResponse(status_code=400, content={"accepted": False, "reason": "malformed", "details": "version must be an integer"})
    async with _ctx_lock:
        status, body = contexts.put(scope, cid, ver, payload)
    return JSONResponse(status_code=status, content=body)


@app.post("/v1/tick")
async def tick(request: Request):
    b = await _json(request) or {}
    triggers = b.get("available_triggers") or []
    if not isinstance(triggers, list):
        triggers = []
    actions = await plan_tick([str(t) for t in triggers], str(b.get("now") or ""), contexts, conversations)
    return {"actions": actions}


@app.post("/v1/reply")
async def reply(request: Request):
    b = await _json(request)
    if b is None:
        return JSONResponse(status_code=400, content={"error": "malformed"})
    try:
        return await asyncio.wait_for(handle_reply(b, contexts, conversations), timeout=settings.REPLY_DEADLINE_S)
    except asyncio.TimeoutError:
        return {"action": "wait", "wait_seconds": 600, "rationale": "Reply composition exceeded budget; backing off briefly."}


@app.post("/v1/teardown")
async def teardown():
    contexts.reset()
    conversations.reset()
    llm.reset_cache()
    return {"ok": True}


if settings.DEBUG_ENDPOINTS:
    @app.get("/debug/state")
    async def debug_state() -> dict[str, Any]:
        return {"llm": llm.debug_state(), "conversations": len(conversations.convs),
                "opted_out": [k for k, v in conversations.merchants.items() if v.opted_out]}
