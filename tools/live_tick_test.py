"""Live-style check: load contexts into the real app, fire one tick with all 30 test-pair triggers,
and report how many messages Gemini wrote vs templates (no waiting for rate-limit slots, like the real judge).

Usage: python tools/live_tick_test.py [--data data/expanded]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient   # noqa: E402

from app.llm import client as llm           # noqa: E402
from app.main import app                    # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data" / "expanded"))
    a = ap.parse_args()
    d = Path(a.data)
    with TestClient(app) as c:
        for scope, sub, key in [("category", "categories", "slug"), ("merchant", "merchants", "merchant_id"),
                                ("customer", "customers", "customer_id"), ("trigger", "triggers", "id")]:
            for f in sorted((d / sub).glob("*.json")):
                obj = json.loads(f.read_text(encoding="utf-8"))
                c.post("/v1/context", json={"scope": scope, "context_id": obj[key], "version": 1, "payload": obj,
                                            "delivered_at": "2026-04-26T09:00:00Z"})
        pairs = json.loads((d / "test_pairs.json").read_text(encoding="utf-8"))["pairs"]
        t0 = time.monotonic()
        r = c.post("/v1/tick", json={"now": "2026-04-26T10:30:00Z", "available_triggers": [p["trigger_id"] for p in pairs]})
        dt = time.monotonic() - t0
        acts = r.json()["actions"]
        print(f"tick: {len(acts)} actions in {dt:.1f}s")
        st = llm.debug_state()
        print("models:", json.dumps(st["models"], indent=1))
        print(f"LLM-written: {sum(m['ok'] for m in st['models'])} / {len(acts)} (rest = templates)")
        for x in acts[:6]:
            print(f"\n[{x['trigger_id']}] {x['body']}")


if __name__ == "__main__":
    main()
