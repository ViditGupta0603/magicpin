# Vera Message Engine — magicpin AI Challenge

A stateful HTTP bot implementing magicpin's judge contract (`/v1/context`, `/v1/tick`, `/v1/reply`, `/v1/healthz`, `/v1/metadata`, plus `/v1/teardown`). See `PRD.md` for the product spec and `TRD.md` for the design.

## Approach

**Code decides, the LLM writes, code verifies.**

1. **Decide (deterministic).** The planner filters triggers by expiry, suppression key, opt-out, consent and per-recipient fatigue, then ranks them by urgency, time to expiry and how grounded the payload is. For each pick, a per-kind strategy chooses *one* primary signal (e.g. calls −50% vs baseline 12; a JIDA item matched to the merchant's 124 high-risk adult patients) and a compulsion lever.
2. **Write.** A grounded template produces a complete, valid draft in the merchant's language (Hinglish when `hi` is in their languages). If an LLM is configured, it rewrites the draft using **only** a fact sheet built from the four contexts.
3. **Verify.** Every number in the output must trace back to the context (with `0.021 ↔ 2.1%` and `2,100 ↔ 2100` normalisation). The validator also blocks taboo vocabulary, URLs, a second CTA, and repeats. A failed LLM output falls back to the template, so every response is valid and on time (25 s tick deadline).

Conversations use a rule-based classifier (English + Hinglish) and a policy layer:
- **Auto-reply:** detected per merchant across conversations; one owner nudge → wait 24 h → end.
- **Commit / accept:** switches to action mode immediately, with no qualifying questions.
- **Opt-out:** end and suppress further messages.
- **Hostile:** one apology with an opt-out path.
- **Off-topic:** honest decline + redirect.
- **Defer:** wait.
- **Customer slot choice:** confirmed as the merchant.

## Run locally

```bash
pip install -r requirements.txt
cp .env.example .env          # add LLM_PROVIDER + LLM_API_KEY
python tools/pick_model.py    # Gemini: finds the models your key can use, writes LLM_MODEL to .env
python challenge/dataset/generate_dataset.py --seed-dir challenge/dataset --out data/expanded
pytest -q                     # contract + replay-scenario tests (no LLM needed)
python tools/gen_submission.py            # 30 test pairs -> out/submission.jsonl + out/submission_review.md
uvicorn app.main:app --port 8080          # then point challenge/judge_simulator.py at http://localhost:8080
```

## Layout

- `app/main.py` — API
- `app/store.py` — versioned context + conversation state
- `app/engine/` — planner, per-kind strategies (`templates.py`), LLM composer, validator
- `app/conversation/` — classifier + policy
- `app/llm/client.py` — Anthropic / OpenAI / Gemini adapter, temperature 0, cache, circuit breaker
- `tools/gen_submission.py` — 30-pair harness

## Trade-offs

- Templates first, LLM second: slightly less fluent copy without an LLM, but zero hallucination risk and no timeout risk.
- In-memory state with a single worker: simplest correct option for a 60-minute test. It needs an always-on host with no redeploys during the window.
- Consent: any non-empty consent scope counts as contactable, because the dataset's customer triggers rarely match the consent labels exactly.

## What extra context would help most

Real open appointment slots for every customer trigger, merchant review counts and ratings for all merchants, and the merchant's own past campaign results (which offers converted).
