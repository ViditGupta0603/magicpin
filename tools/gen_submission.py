"""Compose a message for each of the 30 canonical test pairs -> submission.jsonl (+ a readable review file).

Usage:
    python challenge/dataset/generate_dataset.py --seed-dir challenge/dataset --out data/expanded
    python tools/gen_submission.py [--data data/expanded] [--now 2026-04-26T10:00:00Z] [--no-llm]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings                   # noqa: E402
from app.engine.composer import compose          # noqa: E402
from app.engine.context import Ctx               # noqa: E402
from app.engine.validator import validate        # noqa: E402
from app.util import parse_dt                    # noqa: E402


def load_dir(d: Path, key: str) -> dict:
    out = {}
    for f in sorted(d.glob("*.json")):
        obj = json.loads(f.read_text(encoding="utf-8"))
        out[obj.get(key, f.stem)] = obj
    return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / "data" / "expanded"))
    ap.add_argument("--now", default="2026-04-26T10:00:00Z")
    ap.add_argument("--out", default=str(ROOT / "out"))
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated test ids, e.g. T01,T02")
    a = ap.parse_args()
    settings.LLM_RATE_WAIT_S = 70        # batch tool: wait for rate-limit slots instead of falling back
    data = Path(a.data)
    cats = load_dir(data / "categories", "slug")
    mers = load_dir(data / "merchants", "merchant_id")
    cus = load_dir(data / "customers", "customer_id")
    trg = load_dir(data / "triggers", "id")
    pairs = json.loads((data / "test_pairs.json").read_text(encoding="utf-8"))["pairs"]
    if a.only:
        keep = set(a.only.split(","))
        pairs = [p for p in pairs if p["test_id"] in keep]
    now = parse_dt(a.now)

    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    lines, review, problems = [], [], 0
    for p in pairs:
        t = trg[p["trigger_id"]]
        m = mers[p["merchant_id"]]
        c = cus.get(p.get("customer_id")) if p.get("customer_id") else None
        ctx = Ctx(cats[m["category_slug"]], m, t, c, now)
        draft, path = await compose(ctx, use_llm=not a.no_llm)
        rep = validate(ctx, draft.body, is_customer=ctx.customer_scope, extra_text="")
        if not rep.ok:
            problems += 1
        lines.append({"test_id": p["test_id"], "body": draft.body, "cta": draft.cta, "send_as": ctx.send_as,
                      "suppression_key": t.get("suppression_key", ""), "rationale": draft.rationale})
        review.append(f"## {p['test_id']} — {t['kind']} · {m['identity']['name']}"
                      + (f" → {c['identity']['name']}" if c else "")
                      + f"\n- path: {path} · send_as: {ctx.send_as} · cta: {draft.cta} · lang: {ctx.lang} · {len(draft.body)} chars"
                      + (f"\n- BLOCKERS: {rep.blockers}" if rep.blockers else "")
                      + (f"\n- warnings: {rep.warnings}" if rep.warnings else "")
                      + f"\n\n> {draft.body}\n\n_rationale: {draft.rationale}_\n")
    suffix = f"_{a.only.replace(',', '_')}" if a.only else ""
    (out_dir / f"submission{suffix}.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n", encoding="utf-8")
    (out_dir / f"submission_review{suffix}.md").write_text("# Submission review\n\n" + "\n".join(review), encoding="utf-8")
    print(f"wrote {len(lines)} messages to {out_dir} — {problems} with validator blockers")


if __name__ == "__main__":
    asyncio.run(main())
