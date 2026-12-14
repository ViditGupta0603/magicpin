"""Runtime configuration, read from environment variables (or a local .env file)."""
from __future__ import annotations

import os
from pathlib import Path


def _load_dotenv() -> None:
    """Minimal .env loader (no extra dependency). Existing env vars win."""
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


class Settings:
    # LLM
    LLM_PROVIDER = _env("LLM_PROVIDER", "")          # anthropic | openai | gemini | "" (disabled)
    LLM_API_KEY = _env("LLM_API_KEY", "")
    LLM_MODEL = _env("LLM_MODEL", "")
    LLM_GEMINI_ENDPOINT = _env("LLM_GEMINI_ENDPOINT", "")   # ai_studio | vertex | "" (auto-detect)
    LLM_TIMEOUT_S = float(_env("LLM_TIMEOUT_S", "12"))
    LLM_CONCURRENCY = int(_env("LLM_CONCURRENCY", "8"))
    LLM_RPM = int(_env("LLM_RPM", "14"))                 # client-side cap (free tier = 15/min/model)
    LLM_RATE_WAIT_S = float(_env("LLM_RATE_WAIT_S", "0"))  # how long to wait for a slot before falling back

    # Budgets (seconds)
    TICK_DEADLINE_S = float(_env("TICK_DEADLINE_S", "25"))
    REPLY_DEADLINE_S = float(_env("REPLY_DEADLINE_S", "20"))

    # Policy
    MAX_ACTIONS_PER_TICK = int(_env("MAX_ACTIONS_PER_TICK", "20"))
    FATIGUE_MINUTES = int(_env("FATIGUE_MINUTES", "30"))
    MAX_BOT_TURNS = int(_env("MAX_BOT_TURNS", "5"))

    # Metadata
    TEAM_NAME = _env("TEAM_NAME", "Vidit")
    TEAM_MEMBERS = [m.strip() for m in _env("TEAM_MEMBERS", "Vidit").split(",") if m.strip()]
    CONTACT_EMAIL = _env("CONTACT_EMAIL", "vidit.gupta.ug23@nsut.ac.in")
    BOT_VERSION = _env("BOT_VERSION", "0.1.0")
    SUBMITTED_AT = _env("SUBMITTED_AT", "2026-12-14T00:00:00Z")
    DEBUG_ENDPOINTS = _env("DEBUG_ENDPOINTS", "false").lower() == "true"

    @classmethod
    def llm_enabled(cls) -> bool:
        return bool(cls.LLM_PROVIDER and cls.LLM_API_KEY and cls.LLM_MODEL)


settings = Settings
