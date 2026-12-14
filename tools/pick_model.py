"""Find which Gemini models your API key can use, pick the best fast one, and save it.

Usage (from D:\\magicpin):
    python tools\\pick_model.py

Reads LLM_API_KEY from .env, then writes LLM_MODEL + LLM_GEMINI_ENDPOINT into .env and .env.example.
The key itself is never printed or written anywhere else.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.llm.models import discover  # noqa: E402


def read_env(path: Path) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.split("#")[0].strip().strip('"').strip("'")
    return out


def set_vars(path: Path, values: dict[str, str]) -> None:
    text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    for k, v in values.items():
        pat = re.compile(rf"^{re.escape(k)}=.*$", re.M)
        line = f"{k}={v}"
        text = pat.sub(line, text) if pat.search(text) else text.rstrip("\n") + f"\n{line}\n"
    path.write_text(text, encoding="utf-8")


def main() -> None:
    env = read_env(ROOT / ".env")
    key = env.get("LLM_API_KEY", "")
    if not key:
        sys.exit("LLM_API_KEY is empty in .env — add it and save the file first.")
    if env.get("LLM_PROVIDER", "gemini").lower() not in ("gemini", ""):
        sys.exit(f"LLM_PROVIDER is '{env['LLM_PROVIDER']}'; this script handles Gemini keys only.")
    print("Checking which models this key can use...\n")
    model, endpoint = discover(key)
    if not model:
        sys.exit("\nNo working model found. Check the key is enabled for the Gemini API (AI Studio) or Vertex AI.")
    vals = {"LLM_PROVIDER": "gemini", "LLM_MODEL": model, "LLM_GEMINI_ENDPOINT": endpoint}
    set_vars(ROOT / ".env", vals)
    set_vars(ROOT / ".env.example", vals)        # model id + endpoint only; no key
    print(f"\nSaved: LLM_MODEL={model}  LLM_GEMINI_ENDPOINT={endpoint}  (in .env and .env.example)")


if __name__ == "__main__":
    main()
