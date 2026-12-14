# Vera Message Engine

A stateful HTTP bot that composes WhatsApp messages for magicpin merchants (and, on their behalf, their customers), and handles the replies.

**Live:** https://vera-bot-wn8n.onrender.com

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/context` | Store category / merchant / customer / trigger context (versioned: same version = no-op, lower = 409) |
| POST | `/v1/tick` | Decide which triggers deserve a message now and compose them |
| POST | `/v1/reply` | Handle a merchant/customer reply: `send`, `wait` or `end` |
| GET | `/v1/healthz` | Liveness + loaded context counts |
| GET | `/v1/metadata` | Team and approach |
| POST | `/v1/teardown` | Clear all state |

## Approach

1. **Decide in code.** Triggers are filtered (suppression key, opt-out, consent, per-recipient spacing) and ranked by urgency and expiry. For each trigger kind, a strategy picks the single strongest signal (e.g. calls −50% vs baseline, a research item matched to the merchant's own patient cohort, a weekend IPL match → push delivery, not dine-in).
2. **Write.** A grounded template produces a complete draft in the merchant's language (Hindi-English mix when `hi` is in their languages). The LLM rewrites it using only a fact sheet built from the pushed context.
3. **Verify.** Every number and ₹ amount must exist in the context. Taboo words, URLs, multiple CTAs, repeats and offers not valid on that day are rejected. A rejected rewrite falls back to the template, so every response is valid and on time.

Replies go through a rule-based classifier (English + Hinglish):
- **Auto-replies:** detected per merchant; one nudge → wait → end.
- **Commitment:** switches straight to action.
- **Opt-out:** ends the conversation and suppresses future sends.
- **Abuse:** gets one apology.
- **Off-topic asks:** declined and redirected.
- **"Later":** waits.
- **Customer slot choices:** confirmed as the merchant.

**Model:** Gemini flash-lite models in rotation (`LLM_MODEL` is a comma-separated priority list). Each model has its own per-minute budget and a cooldown on quota or overload errors. Temperature is 0 and identical inputs are cached, so outputs are deterministic.

## Run locally

```bash
pip install -r requirements.txt
# .env: LLM_PROVIDER=gemini, LLM_API_KEY=..., LLM_MODEL=gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-flash-lite-latest
uvicorn app.main:app --port 8080
```

Without an LLM key it runs entirely on the deterministic templates.

## Deploy

`render.yaml` deploys a single-worker Docker service on Render. State is in memory, so the service must not be redeployed or allowed to sleep during evaluation (auto-deploy is off; ping `/v1/healthz` every 10 minutes).

## Trade-offs

- Templates first, LLM second: slightly plainer copy when the LLM is unavailable, but no invented facts and no timeouts.
- In-memory state with a single worker: simplest correct design for a time-boxed evaluation.
- Expired triggers are deprioritised rather than dropped, because the caller listing a trigger as available is the stronger signal.
