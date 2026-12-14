# TRD — Vera Message Engine (magicpin AI Challenge)

| | |
|---|---|
| **Document** | Technical Requirements / Design Document |
| **Status** | Draft v1.0 |
| **Date** | 14 Dec 2026 |
| **Companion doc** | `PRD.md` (what and why) — requirement IDs `FR-xx` refer to it |

---

## 1. Overview

A single stateful Python web service that implements magicpin's judge contract (`/v1/context`, `/v1/tick`, `/v1/reply`, `/v1/healthz`, `/v1/metadata`, plus `/v1/teardown`). The core design principle is:

> **Code decides, the LLM writes, code verifies.**

Deterministic code chooses *whether* to message, *which* signal matters and *what facts are allowed*. The LLM only turns that brief into natural copy in the right voice and language. A validator then checks the copy against the allowed facts, and a deterministic template composer backs up every path so that the service always returns a valid response within the time budget.

```
                ┌──────────────────────── Bot service (FastAPI, 1 process) ───────────────────────┐
 Judge ──HTTP──►│  API layer ─► ContextStore (versioned, in-memory)                               │
                │      │                                                                          │
                │      ├─ /tick ─► Planner ─► SignalSelector ─► FactSheet ─► Composer ─► Validator│──► LLM API
                │      │                                                   ▲  (LLM)      │  fail  │
                │      │                                                   └── Fallback templates ◄┘
                │      │                                                                          │
                │      └─ /reply ─► Classifier ─► ConversationPolicy ─► Responder ─► Validator    │
                │                       (rules → LLM fallback)            (LLM / templates)       │
                │  ConversationStore · SuppressionLedger · LLM response cache                     │
                └─────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Technology stack

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.11 | Matches the reference skeleton and dataset tooling |
| Web framework | FastAPI + Uvicorn (single worker) | Async, Pydantic validation, the reference skeleton uses it; one worker because state lives in memory |
| Models/validation | Pydantic v2 | Request/response schemas, lenient parsing of extra fields |
| HTTP client | `httpx.AsyncClient` | Async LLM calls with per-call timeouts |
| LLM | Provider-agnostic adapter (Anthropic / OpenAI / Gemini via env); `temperature=0`, JSON output | Choose the model in M2 by measured latency (p95 < 6 s per compose) and judged quality |
| Concurrency | `asyncio.gather` + semaphore (default 8) + global deadline | Fits the 30 s budget with up to 20 actions per tick |
| Language detection | Rule-based (Devanagari range + Hinglish marker lexicon) | Fast, deterministic, no extra dependency |
| Tests | pytest + pytest-asyncio; `respx` to mock the LLM | Offline, deterministic tests |
| Packaging | `requirements.txt`, `Dockerfile` | Portable to any host |
| Hosting | Always-on instance (Railway / Render paid / Fly.io / a small VM) with HTTPS | Must not sleep or restart during the test (state is in memory) |
| Config | Environment variables + `.env` (never committed) | API keys stay out of the repo |

---

## 3. Repository layout (`D:\magicpin`)

```
magicpin/
├── PRD.md  TRD.md  README.md
├── requirements.txt  Dockerfile  .env.example  .gitignore
├── challenge/                    # unzipped challenge package (read-only reference)
│   └── dataset/ examples/ judge_simulator.py ...
├── data/expanded/                # output of generate_dataset.py (git-ignored)
├── app/
│   ├── main.py                   # FastAPI app, routes, error handlers
│   ├── config.py                 # env settings, limits, feature flags
│   ├── models.py                 # Pydantic request/response models
│   ├── store/
│   │   ├── contexts.py           # ContextStore (versioned)
│   │   ├── conversations.py      # ConversationStore + per-merchant state
│   │   └── suppression.py        # SuppressionLedger, opt-outs, fatigue
│   ├── engine/
│   │   ├── families.py           # trigger kind → family map + family specs
│   │   ├── planner.py            # tick candidate filtering + ranking
│   │   ├── signals.py            # SignalSelector (decision quality)
│   │   ├── factsheet.py          # allowed-facts builder + number normalisation
│   │   ├── composer.py           # LLM composition orchestration
│   │   ├── templates.py          # deterministic fallback composer per family
│   │   ├── validator.py          # blockers + quality checks
│   │   └── prompts/              # system.md, family_*.md, reply.md
│   ├── conversation/
│   │   ├── classifier.py         # inbound message classification
│   │   ├── autoreply.py          # canned-reply detection
│   │   ├── policy.py             # state machine: send / wait / end
│   │   └── responder.py          # builds reply bodies
│   ├── llm/
│   │   ├── client.py             # provider adapters, timeout, retry
│   │   └── cache.py              # input-hash → output cache
│   └── lang.py                   # language detect + target language resolution
├── tools/
│   ├── gen_submission.py         # 30 test pairs → submission.jsonl
│   ├── inject_sim.py             # adaptive-context injection tests
│   ├── replay_sim.py             # 5-turn scenario scripts
│   └── load_test.py              # 60-min simulated run
└── tests/                        # unit + integration tests
```

---

## 4. API contract (implementation spec)

All endpoints use JSON in and out, UTF-8 (₹ and Devanagari must survive). Unknown request fields are ignored. Every handler is wrapped so that it **never** returns a 5xx with a non-JSON body.

### 4.1 `POST /v1/context`

Request: `{scope, context_id, version, payload, delivered_at}`.

| Case | Response |
|---|---|
| `scope ∉ {category, merchant, customer, trigger}` or missing field | `400 {"accepted": false, "reason": "invalid_scope" \| "malformed", "details": ...}` |
| No stored version, or `version > stored` | Store atomically → `200 {"accepted": true, "ack_id": "ack_<id>_v<ver>", "stored_at": <ISO-8601 UTC with ms>}` |
| `version == stored` | No-op → `200 {"accepted": true, "ack_id": ..., "stored_at": <original>}` |
| `version < stored` | `409 {"accepted": false, "reason": "stale_version", "current_version": n}` |

Side effects when stored:
- `merchant`/`category` update → invalidate the fact-sheet cache for the affected merchants.
- `trigger` push → index by `merchant_id` and `customer_id`.
- `customer` push → index under `merchant_id`.

> The reference skeleton returns `accepted:false` for an equal version; the spec says re-posting is a no-op. We return `200 accepted:true` without changing anything, which matches "idempotent".

### 4.2 `POST /v1/tick`

Request: `{now, available_triggers: [ids]}`. Response: `{"actions": [Action]}`, at most 20.

`Action` (all fields required):

```json
{
  "conversation_id": "conv_m001_research_dentists_2026W17",
  "merchant_id": "m_001_drmeera_dentist_delhi",
  "customer_id": null,
  "send_as": "vera",
  "trigger_id": "trg_001_research_digest_dentists",
  "template_name": "vera_research_digest_v1",
  "template_params": ["Dr. Meera", "JIDA Oct 2026, p.14", "..."],
  "body": "...",
  "cta": "binary_yes_stop | open_ended | multi_choice_slot | none",
  "suppression_key": "research:dentists:2026-W17",
  "rationale": "..."
}
```

Deadline: return within **25 s** wall-clock. Any composition still running at the deadline is replaced by its template fallback (which is already computed at the start, see §7.6).

### 4.3 `POST /v1/reply`

Request: `{conversation_id, merchant_id, customer_id, from_role, message, received_at, turn_number}`.

Response is one of:
```json
{"action": "send", "body": "...", "cta": "...", "rationale": "..."}
{"action": "wait", "wait_seconds": 1800, "rationale": "..."}
{"action": "end",  "rationale": "..."}
```
Deadline: **20 s**; fallback on timeout. An unknown `conversation_id` creates a new conversation record from `merchant_id`/`customer_id`.

### 4.4 `GET /v1/healthz`

`{"status": "ok", "uptime_seconds": int, "contexts_loaded": {"category": n, "merchant": n, "customer": n, "trigger": n}}` — O(1) from counters; never touches the LLM.

### 4.5 `GET /v1/metadata`

Static from config: `team_name, team_members, model, approach, contact_email, version, submitted_at`.

### 4.6 `POST /v1/teardown`

Clears all stores and caches → `{"ok": true}`.

---

## 5. Data model

### 5.1 Stores (in-memory, guarded by an `asyncio.Lock` per scope for writes)

```python
@dataclass
class Versioned:
    version: int
    payload: dict
    stored_at: str

class ContextStore:
    data: dict[str, dict[str, Versioned]]          # scope -> context_id -> Versioned
    triggers_by_merchant: dict[str, set[str]]
    customers_by_merchant: dict[str, set[str]]

@dataclass
class Turn:
    role: Literal["bot", "merchant", "customer"]
    body: str
    ts: str
    label: str | None        # classifier label for inbound turns

@dataclass
class Conversation:
    conversation_id: str
    merchant_id: str
    customer_id: str | None
    trigger_id: str | None
    family: str | None
    send_as: Literal["vera", "merchant_on_behalf"]
    turns: list[Turn]
    state: Literal["open", "action_mode", "waiting", "ended"]
    promised: str | None     # what the bot offered ("abstract + patient-ed draft")
    unproductive_bot_turns: int
    sent_hashes: set[str]    # anti-repetition
    lang: str                # current target language

@dataclass
class MerchantState:          # cross-conversation, per merchant
    opted_out: bool
    hostile_count: int
    autoreply_fingerprints: Counter[str]   # normalised inbound text -> count
    autoreply_retry_used: bool
    last_proactive_at: datetime | None     # simulated time
    open_conversations: set[str]

class SuppressionLedger:
    used_keys: set[str]       # suppression_key values already sent
```

### 5.2 Field mapping from the dataset (verified against the expanded dataset)

| Need | Source field |
|---|---|
| Salutation | `category.voice.salutation_examples` + `merchant.identity.owner_first_name` |
| Tone/taboos | `category.voice.{tone, register, code_mix, vocab_allowed, vocab_taboo, tone_examples}` |
| Peer benchmarks | `category.peer_stats.{avg_rating, avg_review_count, avg_views_30d, avg_calls_30d, avg_ctr, avg_post_freq_days, retention_6mo_pct}` |
| Research/compliance | `category.digest[]` (`id, kind, title, source, trial_n, patient_segment, summary`), resolved via `trigger.payload.top_item_id` |
| Merchant performance | `merchant.performance.{views, calls, directions, ctr, leads, delta_7d.*}` |
| Offers | `merchant.offers[status=active]` first, then `category.offer_catalog` |
| History | `merchant.conversation_history[]` (`from, body, engagement`) |
| Cohorts | `merchant.customer_aggregate.*`, `merchant.signals[]`, `merchant.review_themes[]` |
| Customer | `customer.identity.{name, language_pref}`, `relationship.{last_visit, visits_total, services_received}`, `state`, `preferences.preferred_slots`, `consent.scope` |
| Merchant languages | `merchant.identity.languages` (`en`, `hi`, `mr`, `te`, `kn`, `ta`) |

---

## 6. Trigger handling and decision logic

### 6.1 Family map (`engine/families.py`)

| Family | Kinds | `send_as` | Default CTA | Template prefix |
|---|---|---|---|---|
| knowledge | research_digest, regulation_change, cde_opportunity, supply_alert, category_seasonal | vera | binary_yes_stop | `vera_knowledge_v1` |
| performance | perf_dip, perf_spike, seasonal_perf_dip, milestone_reached, review_theme_emerged | vera | binary_yes_stop | `vera_perf_v1` |
| market | competitor_opened, festival_upcoming, ipl_match_today | vera | binary_yes_stop | `vera_market_v1` |
| account | renewal_due, gbp_unverified, dormant_with_vera, trial_followup (merchant scope) | vera | binary_yes_stop | `vera_account_v1` |
| planning | active_planning_intent, wedding_package_followup, curious_ask_due | vera | open_ended | `vera_planning_v1` |
| customer | recall_due, appointment_tomorrow, customer_lapsed_soft, customer_lapsed_hard, winback_eligible, chronic_refill_due, trial_followup (customer scope) | merchant_on_behalf | multi_choice_slot / binary | `merchant_<kind>_v1` |
| generic | anything else | from `trigger.scope` | open_ended | `vera_generic_v1` |

`send_as` is decided by `trigger.scope` (`customer` → `merchant_on_behalf`), never by the LLM.

### 6.2 Planner (`/v1/tick`)

```
candidates = []
for tid in available_triggers:
    trg = store.trigger(tid)                         ; skip if missing
    if trg.expires_at <= now                         ; skip (expired)
    if ledger.used(trg.suppression_key)              ; skip (dedup)
    m = store.merchant(trg.merchant_id)              ; skip if missing
    cat = store.category(m.category_slug)            ; skip if missing
    if merchant_state.opted_out                      ; skip
    if trg.scope == "customer":
        c = store.customer(trg.customer_id)          ; skip if missing
        if not c.consent.scope or c.state == "churned" and kind not in winback ; skip
    if fatigue(m, now) and trg.urgency < 4           ; skip
    candidates.append(score(trg, m, c))

score = 10*urgency + expiry_bonus(hours_left) + family_bonus + grounding_bonus
        - 15 if merchant has an open, unanswered conversation
pick: sort desc by (score, trigger_id); keep max 1 per merchant per tick; cap 20
compose all picked concurrently → actions
mark suppression keys + last_proactive_at only for actions actually returned
```

Notes:
- **Time is the judge's simulated `now`**, never wall-clock — required for determinism and correct expiry.
- **Consent:** the generated customers almost all have only `promotional_offers` in scope, while customer triggers (recall, appointment, refill) target them. A strict kind→scope match would wrongly drop ~25 valid triggers, so the rule is: any non-empty consent = may contact; an empty consent or an explicit opt-out = skip.
- `grounding_bonus` rewards triggers whose payload resolves to concrete facts (for example a digest item that exists, or a customer with a last visit).

### 6.3 Signal selector (decision quality, `engine/signals.py`)

Deterministic per family, producing a `Brief`:

```python
@dataclass
class Brief:
    family: str
    why_now: str                # e.g. "JIDA Oct 2026 issue released"
    primary_signal: Fact        # the ONE thing that drives the message
    supporting: list[Fact]      # ≤ 2 extra facts
    offer: Fact | None          # service+price if relevant
    lever: str                  # curiosity | loss_aversion | social_proof | effort | reciprocity | ask
    cta_kind: str
    cta_text_hint: str          # "draft patient-ed WhatsApp" / "book Wed 6pm or Thu 5pm"
    judgment_note: str | None   # e.g. "weekday match night underperforms; recommend X"
```

Example rules:
- **knowledge:** primary = the digest item from `top_item_id`; supporting = the merchant cohort matching `patient_segment` (e.g. `high_risk_adult_count`); lever = reciprocity/curiosity.
- **perf_dip:** primary = the largest negative `delta_7d` metric; supporting = the peer average for the same metric; lever = loss aversion; offer = the best active offer.
- **perf_spike / milestone:** primary = the metric that spiked or the milestone; lever = social proof + momentum ("lock it in with a post").
- **competitor_opened:** primary = the payload's distance/name only if present; supporting = the merchant's rating vs peer; never invent a competitor.
- **review_theme_emerged:** primary = theme + occurrences + `common_quote`; lever = effort externalisation (a drafted response).
- **customer:** primary = time since `last_visit` / due date; supporting = the active offer price + `preferred_slots`; lever = personal relationship.
- **curious_ask_due:** lever = ask the merchant one specific, easy question tied to their category and season.

### 6.4 Fact sheet (anti-hallucination core, `engine/factsheet.py`)

Build a flat list of **allowed facts** from all four contexts, each with an ID, a display string and normalised numeric forms:

```
F01 merchant.performance.ctr         = 0.021  → {"0.021", "2.1%", "2.1"}
F02 category.peer_stats.avg_ctr      = 0.03   → {"0.03", "3%", "3.0%", "3"}
F03 digest.d_2026W17.trial_n         = 2100   → {"2100", "2,100", "2.1k"}
F04 merchant.offers[active][0].title = "Dental Cleaning @ ₹299" → {"299", "₹299"}
...
```

Also derived facts computed by code, never by the LLM: ratios ("CTR is 30% below peer"), days since last visit or post, the month name for a date. The LLM receives **only the Brief + the fact sheet** (not raw JSON dumps), so prompts stay small and grounded.

---

## 7. Composition

### 7.1 Prompt structure

- **System prompt** (`prompts/system.md`): Vera's role; the hard rules (no invented facts, use only the given facts, one CTA as the last sentence, no URLs, no preamble, no self-introduction after turn 1); output JSON schema; a ban on reproducing case-study text.
- **Family prompt** (`prompts/family_<name>.md`): strategy for this family, the shape of a strong message, family-specific don'ts.
- **User payload:** category voice block (tone, register, salutation, allowed vocab, taboos, two `tone_examples`), target language and style, the Brief, the fact sheet, the last 3 conversation turns, previously sent bodies (to avoid), the CTA kind.

### 7.2 LLM output schema

```json
{
  "body": "string",
  "cta": "binary_yes_stop|open_ended|multi_choice_slot|none",
  "template_params": ["string", "..."],
  "facts_used": ["F01", "F03"],
  "lever": "loss_aversion",
  "rationale": "1-2 sentences"
}
```

Parsed strictly. On a parse failure → one retry with a "return valid JSON only" repair message → otherwise the template fallback.

### 7.3 Language policy (`lang.py`)

| Input | Target |
|---|---|
| Merchant `languages` contains `hi` | Hinglish (Roman script), English for technical terms and numbers |
| Merchant `languages` without `hi` (none in the seeds, but possible in injected data) | English |
| Customer `language_pref` = `hi-en mix` / `hi` | Hinglish (Hindi-leaning for `hi`), Roman script |
| Customer `ta-en mix` / `kn-en mix` / `te-en mix` | English with a light regional greeting only if it appears in the category `tone_examples`; never invent regional-language sentences |
| Customer `en` / `english` | English |
| Reply turn | Mirror the detected language of the latest inbound message (Devanagari → reply in Hinglish Roman, unless the merchant wrote fully in Devanagari → reply in Devanagari) |

### 7.4 Templates (WhatsApp 24 h window)

The first outbound of each conversation sets `template_name = <family template>` and `template_params = [salutation, why_now_anchor, primary_fact, cta_hint]` returned by the LLM; the validator checks that every param appears in the body. Later turns use free-form text.

### 7.5 Determinism

- `temperature=0`, fixed `seed` where the provider supports it, fixed model version string.
- **Response cache:** `sha256(model + prompt_version + canonical_json(inputs))` → output. A repeat input returns a byte-identical output even if the provider is slightly non-deterministic.
- Ranking ties are broken by `trigger_id`; no `random` anywhere; dicts are serialised with `sort_keys=True`.

### 7.6 Time budget per tick

```
t=0     filter + rank (≤ 50 ms)
        build Brief + fact sheet + template fallback for every pick (≤ 100 ms)
        launch LLM compose for each pick (semaphore 8, per-call timeout 12 s)
t≤22s   validator on each result; at most 1 regenerate if time remains (needs ≥ 6 s left)
t=25s   hard deadline: any unfinished pick → its template fallback
```

### 7.7 Fallback template composer (`engine/templates.py`)

One deterministic, hand-written template per family × language (en / hinglish) that fills slots from the Brief. Quality is lower but always valid, grounded and on-voice. It is also used when the LLM is unreachable or out of quota.

---

## 8. Validator (`engine/validator.py`)

Runs on every outbound body (tick and reply).

### 8.1 Blockers → regenerate once, then fall back

| Check | Method |
|---|---|
| Number provenance | Regex-extract every number (handles `₹`, `,`, `%`, `k`, decimals, dates). Each must match a normalised form in the fact sheet, or be a whitelisted small count (1–10 used in phrasing such as "2 slots" or "3 posts") or a time (e.g. "6pm") present in the payload. |
| Proper-noun provenance | Capitalised tokens and sources (JIDA, DCI, competitor names) must appear in the fact sheet or the category metadata (`regulatory_authorities`, `professional_journals`). |
| Taboo terms | Case-insensitive match against `voice.vocab_taboo` + a global list ("guaranteed", "100%", "best in city"). |
| URL | `https?://`, `www.`, bare domains → blocker. |
| CTA count | ≤ 1 question/CTA sentence for merchant messages; the last sentence must hold the CTA when `cta ≠ none`. |
| Repetition | Normalised hash ∉ `conversation.sent_hashes`; similarity (token Jaccard) < 0.8 vs previous bot turns in the conversation. |
| Empty/whitespace body | Blocker. |
| `send_as` | Must equal the planner's value (overwritten by code anyway). |

### 8.2 Quality warnings (logged; the LLM is asked to fix them if time allows)

Missing owner first name; no fact from the merchant's own data; no why-now phrase; preamble phrases ("hope you are", "I am reaching out"); re-introduction ("I'm Vera") after turn 1; length outside the target band; wrong language detected vs target; rationale not mentioning the primary signal.

---

## 9. Conversation engine

### 9.1 Classifier (`conversation/classifier.py`)

Two stages: **rules first** (fast and deterministic), **LLM fallback** only if rules are ambiguous (a small JSON classification call, 5 s timeout, cached).

| Label | Rule signals (English + Hinglish) |
|---|---|
| `auto_reply` | See §9.2 |
| `opt_out` | stop, unsubscribe, don't message, mat bhejo, band karo, remove me, spam |
| `hostile` | Abuse lexicon / insults without an opt-out phrase |
| `commit` | let's do it, go ahead, ok do it, proceed, start, haan karo, kar do, chalo, judna hai, I want to join |
| `accept` | yes, haan, sure, send it, ok please, theek hai (short affirmative) |
| `booking_choice` | Customer scope: "1"/"2", weekday names, times matching the offered slots |
| `defer` | later, busy, baad mein, kal, call later, after 6 |
| `not_interested` | not interested, no thanks, nahi chahiye, already have |
| `question` | Ends with `?` or starts with how/what/kitna/kab/kaun, on-topic |
| `off_topic` | Question with no overlap with the conversation, merchant category or Vera capabilities (GST, loans, personal requests) |
| `engaged_other` | Default |

Multi-label is allowed (e.g. `hostile` + `off_topic`); the policy resolves priority: `opt_out > auto_reply > hostile > commit > booking_choice > accept > not_interested > defer > off_topic > question > engaged_other`.

### 9.2 Auto-reply detection (`conversation/autoreply.py`)

A message is an auto-reply if any of these hold:
1. Canned-phrase match: "thank you for contacting", "will respond shortly", "our team will get back", "we are currently unavailable", "automated", "this is an auto", "aapki jaankari ke liye", "hamari team tak", business-hours boilerplate.
2. **Fingerprint repeat:** normalised text (lower-case, digits and punctuation stripped) seen ≥ 2 times for the same merchant across *any* conversation. The local simulator sends the same canned text under 4 different `conversation_id`s, so the counter must be per merchant.
3. Arrives within the same simulated minute as the bot's message and has no lexical overlap with it (weak signal; only combined with 1).

### 9.3 Policy (`conversation/policy.py`)

| Label | Action |
|---|---|
| auto_reply (1st for merchant) | `send` one short line: owner-directed, one binary ask ("Owner tak pahunchana ho to bas YES bhej dijiye — 2 min ka kaam hai"); set `autoreply_retry_used` |
| auto_reply (2nd+) | `end`, rationale "canned auto-reply repeated; exiting to avoid wasted turns" |
| opt_out | `end`; set `opted_out` (blocks future ticks) |
| hostile (1st) | `send` one calm line, no argument: acknowledge, offer to stop, restate value in ≤ 1 sentence |
| hostile (2nd) | `end` |
| commit / accept | `send` in **action mode**: "Done — …" / "Drafting … now", then what the merchant gets and when, then the final go-ahead CTA. State → `action_mode`. No qualifying questions (avoid "would you", "do you", "can you tell", "what if", "how about"). |
| booking_choice | `send` a confirmation as the merchant (slot, price, what to bring); `cta: none` |
| question | `send` an answer from facts; if unknown: "Ye data mere paas abhi nahi hai — main X kar sakti hoon" + CTA |
| off_topic | `send` a polite, honest decline + bridge back to the open thread (once); a second off-topic → `end` |
| defer | `wait` 1800 s ("later"), 7200 s ("busy today"), 3600 s default |
| not_interested | `send` a one-line graceful close, then the next inbound → `end` (or `end` directly if the conversation is already at turn ≥ 3) |
| engaged_other | `send` the next best step continuing the promise |
| any | If `unproductive_bot_turns ≥ 3` or `turn_number ≥ 6` → `end` |

### 9.4 Responder

Uses the same composer pipeline (Brief + fact sheet + validator) with `prompts/reply.md`, passing the classifier label, the conversation `promised` item, the last 4 turns and the language target. Deterministic templates exist for `auto_reply`, `opt_out`, `hostile`, `off_topic`, `not_interested`, `booking_choice`, so those paths never need the LLM (fast and safe in replays).

---

## 10. Non-functional requirements

| Area | Requirement |
|---|---|
| Latency | `/healthz` & `/metadata` < 50 ms; `/context` < 100 ms; `/reply` p95 < 8 s; `/tick` p95 < 20 s, hard cap 25 s |
| Throughput | 10 req/s sustained; context bursts (255 pushes in warmup) without blocking ticks |
| Payload | Accept up to 500 KB per context push (set the server body limit to 1 MB) |
| Availability | Zero restarts during the test window; health endpoint independent of the LLM |
| Memory | < 300 MB for the full dataset + 60 min of conversations |
| Security | API keys via env only; no logging of keys; payload data sent only to the LLM provider; `.env` git-ignored; teardown wipes everything |
| Observability | Structured JSON logs per request: endpoint, latency, trigger_id, family, path (llm/cached/fallback), validator results; optional `/debug/last` gated by an env flag and disabled in production |
| Reliability | LLM call: timeout 12 s, 1 retry on 5xx/429 only if ≥ 8 s of the budget remains; circuit breaker → templates after 3 consecutive failures for 60 s |

---

## 11. Testing strategy

| Layer | What | Tooling |
|---|---|---|
| Unit | Version logic (no-op / replace / 409 / 400); expiry; suppression; fatigue; family mapping; fact-sheet normalisation (`0.021`↔`2.1%`, `2100`↔`2,100`); validator blockers; classifier labels (EN + Hinglish corpus of ≥ 80 lines); auto-reply fingerprinting across conversation IDs | pytest |
| Contract | Every endpoint's response validated against Pydantic schemas, including error paths | pytest + FastAPI TestClient |
| Golden | `tools/gen_submission.py` over the 30 canonical pairs → `submission.jsonl`; snapshot-compared across runs (determinism) | pytest snapshot |
| Simulator | `challenge/judge_simulator.py` scenarios `all` + `phase2_short` against the local and deployed URL | Real LLM key |
| Adaptation | `tools/inject_sim.py`: push v2 categories with new digest items, v2 merchants with shifted performance, unseen trigger kinds, new customers + `recall_due`; assert the new facts appear and the old ones don't | Script + asserts |
| Replay | `tools/replay_sim.py`: auto-reply ×4, intent after 2 turns, abuse → GST, English→Hindi switch, customer booking "2", defer → wait | Script; transcripts reviewed |
| Load | `tools/load_test.py`: warmup 255 pushes, 12 ticks × 15 triggers, concurrent replies at 10 rps; assert 0 timeouts | asyncio + httpx |

---

## 12. Deployment

1. `Dockerfile`: `python:3.11-slim`, install requirements, `CMD uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1 --timeout-keep-alive 75`.
2. Host on an **always-on** plan (no idle sleep), in a region close to India/Singapore to cut latency; enable HTTPS.
3. Env vars: `LLM_PROVIDER`, `LLM_API_KEY`, `LLM_MODEL`, `TEAM_NAME`, `TEAM_MEMBERS`, `CONTACT_EMAIL`, `BOT_VERSION`, `DEBUG_ENDPOINTS=false`.
4. Smoke test after deploy: `curl /v1/healthz`, `/v1/metadata`; run `judge_simulator.py` with `BOT_URL=<public URL>`.
5. **Freeze:** no redeploys after submission (a redeploy wipes in-memory state). Disable auto-deploy on git push.
6. Set an LLM spend cap and alerts; keep the fallback composer enabled.

---

## 13. Traceability (PRD → TRD)

| PRD requirement | Implemented in |
|---|---|
| FR-1..7 context ingestion | §4.1, §5.1 `ContextStore` |
| FR-10..17 tick | §4.2, §6.2 planner |
| FR-20..21 decision first | §6.3 signal selector |
| FR-22..23 specificity, no fabrication | §6.4 fact sheet, §8.1 provenance checks |
| FR-24..29 voice, merchant fit, why-now, CTA, language, no preamble | §7.1 prompts, §7.3 language, §8 validator |
| FR-30 no URLs | §8.1 |
| FR-32 customer outreach | §6.1 `send_as` rule, §6.3 customer rules |
| FR-35 templates | §7.4 |
| FR-40..52 conversations | §9 |
| FR-60..66 operations | §4, §7.5, §7.6, §10, §12 |

---

## 14. Build order (maps to PRD milestones)

1. **M0:** scaffold the repo, models, the 5 endpoints with stubs, Dockerfile; deploy; simulator warmup passes.
2. **M1:** ContextStore + versioning tests; planner; families; fact sheet; template composer for every family → every test pair already gets a valid, grounded message with no LLM.
3. **M2:** LLM client + cache; prompts; composer; validator + regenerate loop; `gen_submission.py`.
4. **M3:** classifier, auto-reply detector, policy, responder; replay scripts.
5. **M4:** prompt tuning per family against the local judge; Hinglish quality pass; adaptation tests.
6. **M5:** load/determinism tests, README, final deploy, freeze, portal submission.

---

## 15. Known spec conflicts and decisions

| Conflict | Decision |
|---|---|
| URLs "allowed when valuable" (brief) vs "−3 hard fail" (API examples) | Never include URLs |
| Deliverable = `bot.py` + JSONL (brief) vs public URL (site/testing brief) | Public URL is primary; also generate `submission.jsonl` + README |
| Skeleton returns `accepted:false` on an equal version vs "no-op" | Return `200 accepted:true`, no change |
| Consent scopes in generated data rarely match trigger kinds | Non-empty consent = contactable (§6.2) |
| Local simulator loads only seed files (10 merchants / 15 customers / 25 triggers) | Healthz counts reflect whatever was pushed; never hardcode 255 |
