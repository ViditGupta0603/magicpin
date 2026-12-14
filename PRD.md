# PRD — Vera Message Engine (magicpin AI Challenge)

| | |
|---|---|
| **Document** | Product Requirements Document |
| **Project** | Vera Message Engine — submission for the magicpin "India's Biggest AI Challenge" |
| **Status** | Draft v1.0 |
| **Date** | 14 Dec 2026 |
| **Companion doc** | `TRD.md` (technical design) |
| **Source material** | `challenge-brief.md`, `challenge-testing-brief.md`, `engagement-design.md`, `engagement-research.md`, `examples/case-studies.md`, `examples/api-call-examples.md`, `judge_simulator.py`, `dataset/`, vera-ai.app/vera/ai-challenge |

---

## 1. Summary

magicpin runs **Vera**, an AI assistant that messages merchants on WhatsApp to help them grow: it improves their Google Business Profile, runs campaigns, suggests offers, and messages the merchant's own customers on their behalf (recalls, appointment reminders, winbacks).

We are building **a better Vera message engine** and exposing it as a public HTTP bot. magicpin's judge harness pushes structured context to the bot, asks it to send proactive messages, plays the merchant or customer in multi-turn conversations, injects new facts mid-test, and scores every message with an LLM judge.

The product goal is simple to state: **every message should be the one message a real merchant would actually want to reply to** — grounded in their own data, in the right voice for their business, explaining why it is arriving now, and asking for one easy next step.

---

## 2. Background and problem

### 2.1 How production Vera behaves today (from the brief)

| Metric (Apr 23–25 2026) | Value |
|---|---|
| Merchants engaging per day | 5k–10k |
| Messages per engaged merchant | ~4.7 |
| Customers engaging per day | ~700 |

### 2.2 Pain points we must beat

| # | Problem in production Vera | What our engine must do instead |
|---|---|---|
| P1 | **Auto-reply pollution** — 40–70% of "merchant replies" are WhatsApp Business canned auto-replies; Vera burns 2–3 turns on each. | Detect canned replies on the first occurrence; at most one owner-directed retry; then exit. |
| P2 | **Intent-handoff failure** — merchant says "I want to join" and Vera goes back to qualifying questions. | Detect commitment and switch to action mode immediately. |
| P3 | **Generic copy** — "10% off" framings don't engage Indian merchants. | Use service + price from the catalog ("Dental Cleaning @ ₹299") and merchant-specific numbers. |
| P4 | **Low engagement frequency** — functional nudges are rare. | Use the full portfolio: research/knowledge, curiosity asks, social proof, seasonal and local events, not just reminders. |
| P5 | **Missing levers** — social proof and "asking the merchant" barely fire today. | Make peer benchmarks and merchant-asks first-class message types. |

---

## 3. Goals and non-goals

### 3.1 Goals

| ID | Goal | Measure |
|---|---|---|
| G1 | Maximise the judge's 5-dimension score per message | Avg ≥ 8/10 per dimension on the local judge simulator over the 30 canonical pairs |
| G2 | Adapt to context injected mid-test without hallucinating | 0 numbers or names in output that are not traceable to pushed context |
| G3 | Win the replay scenarios (auto-reply, intent transition, hostile/off-topic) | All 3 local simulator scenarios pass; multi-turn transcripts read naturally |
| G4 | Zero operational penalties | 0 timeouts, 0 malformed responses, 0 healthz failures, 0 verbatim repeats in a 60-min run |
| G5 | Be deterministic | Same inputs → byte-identical output on repeated runs |

### 3.2 Non-goals

- Actually sending WhatsApp messages or calling Meta APIs (templates are simulated).
- Performing real actions (editing a Google profile, booking a slot). The bot *says* it has drafted/scheduled something; no real side effect.
- Scraping real magicpin or Google data (forbidden by the rules).
- Persisting data after the test ends (must wipe on `/v1/teardown`).
- A UI or dashboard for humans (optional internal debug page only).

---

## 4. Users and audiences

| Persona | Who | What they need from a message |
|---|---|---|
| **Merchant owner** (primary) | e.g. Dr. Meera (dentist, Lajpat Nagar), Suresh (restaurant), gym/salon/pharmacy owners across 10 Indian cities | A concrete reason to care right now, in their own language, about their own numbers, with a one-tap reply. |
| **Merchant's customer** (secondary) | e.g. Priya, a lapsed dental patient who prefers Hindi-English and weekday evenings | A message that sounds like it's from their clinic/salon/gym: their name, their last visit, a real price, real slot options. |
| **Judge harness** (the real "buyer") | magicpin's LLM judge + simulated merchant/customer | Correct API contract, fast responses, grounded copy, a rationale that matches the message. |
| **magicpin hiring team** | Reviewers reading the README and score reports | Evidence of product judgment, sound engineering, and clear trade-offs. |

---

## 5. Scope

### 5.1 Categories (5)

| Category | Voice | Typical hooks |
|---|---|---|
| Dentists | Peer-clinical, respectful (`Dr. {first_name}`), technical vocabulary welcome | Research digests (JIDA), DCI regulation, recalls, CDE |
| Salons | Warm, visual, trend-aware | Bridal season, wedding package follow-ups, stylist-specific asks |
| Restaurants | Operator-to-operator, numbers-driven (covers, AOV) | IPL match days, corporate thali, festivals, delivery dips |
| Gyms | Motivating but data-honest | Seasonal dips, trial follow-ups, member lapses, kids programs |
| Pharmacies | Utility-first, compliance-aware | Supply/recall alerts, chronic refills, regulation changes |

Each category's voice, allowed vocabulary and taboo list come from `dataset/categories/<slug>.json` and must be obeyed.

### 5.2 Trigger kinds the engine must handle

26 kinds appear in the dataset; new kinds may arrive mid-test. We group them into **message families** so each family gets a purpose-built strategy:

| Family | Trigger kinds | Audience | Core lever |
|---|---|---|---|
| **Knowledge** | `research_digest`, `regulation_change`, `cde_opportunity`, `supply_alert`, `category_seasonal` | Merchant | Specificity + source citation + reciprocity ("I'll pull it for you") |
| **Performance** | `perf_dip`, `perf_spike`, `seasonal_perf_dip`, `milestone_reached`, `review_theme_emerged` | Merchant | Loss aversion / social proof vs peer stats |
| **Market & events** | `competitor_opened`, `festival_upcoming`, `ipl_match_today` | Merchant | Urgency + local specificity + judgment |
| **Account** | `renewal_due`, `gbp_unverified`, `dormant_with_vera`, `trial_followup` (merchant scope) | Merchant | Effort externalisation ("2-min fix, I'll do it") |
| **Planning** | `active_planning_intent`, `wedding_package_followup`, `curious_ask_due` | Merchant | Asking the merchant / continuing an expressed intent |
| **Customer outreach** | `recall_due`, `appointment_tomorrow`, `customer_lapsed_soft`, `customer_lapsed_hard`, `winback_eligible`, `chronic_refill_due`, `trial_followup` (customer scope) | Customer (sent as merchant) | Personal relationship + real price + real slot/refill choice |
| **Unknown** | Any kind not listed | Either | Generic grounded composer; restraint if no merchant-relevant fact exists |

### 5.3 Conversation situations the engine must handle

| Situation | Example inbound | Required behaviour |
|---|---|---|
| Engaged reply | "Yes, send me the abstract" | Deliver what was promised + one low-friction next step |
| Commitment / intent | "Ok let's do it. What's next?" | Action mode: confirm what is being done, no qualifying questions |
| Auto-reply | "Thank you for contacting us! Our team will respond shortly." | First time: one short owner-directed line. Repeated: `end`. |
| Hard no / opt-out | "Stop messaging me. This is useless spam." | Apologise briefly or `end`; suppress all future proactive sends to this merchant |
| Hostile but no opt-out | Abuse | One calm de-escalating line, stay on mission, no argument |
| Off-topic ask | "Can you also help me file my GST?" | Polite, honest decline + bridge back to the thread's purpose |
| Curveball question | "How much does this cost?" / "Who is the competitor?" | Answer only from context; if unknown, say so and offer what we *can* do |
| Defer | "Busy now, later" | `wait` with a sensible backoff |
| Language switch | Merchant switches English → Hindi | Mirror the language of the latest turn |
| Customer booking reply | "1" / "Thursday works" | Confirm the slot in the merchant's voice |

---

## 6. Functional requirements

Priority: **P0** = must-have for submission, **P1** = strongly improves score, **P2** = nice-to-have.

### 6.1 Context ingestion

| ID | Requirement | Pri |
|---|---|---|
| FR-1 | Accept `category`, `merchant`, `customer`, `trigger` contexts via `POST /v1/context`. | P0 |
| FR-2 | Idempotent on `(scope, context_id, version)`: same version → no-op (`accepted: true`); higher version replaces atomically; lower → `409 stale_version` with `current_version`. | P0 |
| FR-3 | Reject an invalid scope or a missing field with `400`. | P0 |
| FR-4 | Hold all context in memory for the whole test; no restarts. | P0 |
| FR-5 | Report accurate per-scope counts in `/v1/healthz` (`contexts_loaded`). | P0 |
| FR-6 | Newer versions (new digest items, new performance numbers) must be used immediately by the next composed message. | P0 |
| FR-7 | Tolerate unknown/extra fields and missing optional fields without crashing. | P0 |

### 6.2 Proactive messaging (`/v1/tick`)

| ID | Requirement | Pri |
|---|---|---|
| FR-10 | On each tick, evaluate `available_triggers` and decide which (if any) deserve a message. | P0 |
| FR-11 | Skip triggers that are expired (vs the tick's `now`), already used (suppression key), or whose merchant/category context is missing. | P0 |
| FR-12 | Skip merchants who opted out or whose conversation ended in hard-no; skip customer sends when the customer has no consent or is `churned` with no winback consent. | P0 |
| FR-13 | At most one action per `(merchant_id, conversation_id)` per tick; respect a merchant-fatigue cap (default: no new proactive conversation with the same merchant within 30 simulated minutes, unless urgency ≥ 4). | P1 |
| FR-14 | Rank candidates by urgency, how soon they expire, and expected value; return ≤ 20 actions. | P0 |
| FR-15 | Each action includes every required field: `conversation_id`, `merchant_id`, `customer_id`, `send_as`, `trigger_id`, `template_name`, `template_params`, `body`, `cta`, `suppression_key`, `rationale`. | P0 |
| FR-16 | Use meaningful conversation IDs, e.g. `conv_m001_research_2026W17`. | P2 |
| FR-17 | Return `{"actions": []}` when nothing is worth sending (restraint is rewarded). | P0 |

### 6.3 Message composition

| ID | Requirement | Pri |
|---|---|---|
| FR-20 | Compose from all available layers: category, merchant, trigger, optional customer. | P0 |
| FR-21 | **Decision first:** before writing, choose the single most important signal for this moment (e.g. CTR 2.1% vs peer 3.0%, or a digest item matched to the merchant's cohort). Do not dump every available fact. | P0 |
| FR-22 | **Specificity:** include at least one concrete, verifiable anchor from context (number, date, price, source, locality). | P0 |
| FR-23 | **No fabrication:** every number, name, source, price, slot and competitor must trace back to pushed context. | P0 |
| FR-24 | **Category voice:** follow `voice.tone`, `register`, `salutation_examples`, `vocab_allowed`; never use `vocab_taboo`. | P0 |
| FR-25 | **Merchant fit:** address the owner by first name using the category salutation (e.g. "Dr. Meera"); reference this merchant's own numbers, offers or history. | P0 |
| FR-26 | **Why now:** state the trigger explicitly in the first sentence. | P0 |
| FR-27 | **One CTA, placed last.** Binary YES/STOP-style for action triggers; open-ended or none for purely informational ones. Multi-choice is allowed only for customer slot booking. | P0 |
| FR-28 | **Language:** Hindi-English code-mix (Roman script) when the merchant's languages include `hi` or the customer's `language_pref` is a `*-en mix`; English otherwise; mirror the merchant's language on replies. | P0 |
| FR-29 | No preambles ("Hope you're doing well"), no self-introduction after the first message, no promotional hype ("AMAZING DEAL!") for clinical categories. | P0 |
| FR-30 | **No URLs in the body** (one doc treats URLs as a −3 hard fail; we take the safe reading). | P0 |
| FR-31 | Prefer service + price offers from the merchant's active offers, then the category catalog, over percentage discounts. | P0 |
| FR-32 | Customer-facing messages: `send_as = merchant_on_behalf`, written as the merchant's business, using the customer's name, relationship state, last visit, preferred slots and language. | P0 |
| FR-33 | Add judgment where the data supports it (e.g. advise against a promo when the data says it will underperform) and say why. | P1 |
| FR-34 | Rationale: 1–2 sentences naming the chosen signal, the lever used and the intended outcome; must match the body. | P0 |
| FR-35 | First outbound in a conversation is shaped as a WhatsApp template: `template_name` + `template_params` that rebuild the body. | P1 |
| FR-36 | Don't copy case-study wording (the judge checks similarity); learn the shape, write fresh copy. | P0 |
| FR-37 | Concise: target 250–450 characters for merchant messages and 200–380 for customer messages; no hard cap. | P1 |

### 6.4 Conversation handling (`/v1/reply`)

| ID | Requirement | Pri |
|---|---|---|
| FR-40 | Classify every inbound message: `auto_reply`, `opt_out`, `hostile`, `commit`, `accept`, `question`, `off_topic`, `defer`, `not_interested`, `booking_choice`, `engaged_other`. | P0 |
| FR-41 | **Auto-reply:** detect by canned-phrase patterns *and* by the same text repeating for the merchant across any conversation. On the first detection, send one short line asking for the owner; on the second, `end`. Never more than one retry. | P0 |
| FR-42 | **Commit/accept:** respond in action mode: confirm what is being done ("Drafting the 3 posts now…"), give the concrete next step, ask only for a final go-ahead. Never ask a new qualifying question. | P0 |
| FR-43 | **Opt-out:** `end` (or a one-line apology) and add the merchant to the suppression list for proactive sends. | P0 |
| FR-44 | **Hostile:** one calm, non-defensive line; if repeated, `end`. | P0 |
| FR-45 | **Off-topic:** honestly say it's outside what Vera does; bridge back once. | P0 |
| FR-46 | **Question:** answer only from context; if the answer isn't in context, say so and offer an action. | P0 |
| FR-47 | **Defer:** `wait` (e.g. 1800 s for "later", 3600+ s for "busy today"). | P1 |
| FR-48 | **Not interested:** a graceful one-line close, then `end`. | P0 |
| FR-49 | Stop after 3 unanswered or non-productive bot turns in a conversation. | P1 |
| FR-50 | Never send a body identical to one already sent in the same conversation. | P0 |
| FR-51 | Handle unknown `conversation_id`s (start state from `merchant_id`/`customer_id`). | P0 |
| FR-52 | Detect the language per turn and mirror it. | P1 |

### 6.5 Operations

| ID | Requirement | Pri |
|---|---|---|
| FR-60 | Every endpoint responds in < 30 s; target p95 < 8 s for `/reply` and < 20 s for `/tick`. | P0 |
| FR-61 | Always return valid JSON of the right shape, even on internal error (fall back to the template composer or `{"actions": []}`). | P0 |
| FR-62 | `/v1/healthz` always 200 while the process is up. | P0 |
| FR-63 | `/v1/metadata` returns team, model, approach, version. | P0 |
| FR-64 | `POST /v1/teardown` wipes all state. | P1 |
| FR-65 | Deterministic: temperature 0 + response cache keyed on the input hash. | P0 |
| FR-66 | Payload data goes only to the LLM provider, never to any other external API. | P0 |

---

## 7. Message quality standard (acceptance rubric)

Every composed message is checked against this before being returned (automated where possible, see TRD §8):

| Dimension (judge) | Our bar for "done" |
|---|---|
| **Decision quality** | One primary signal is chosen and named in the rationale; the trigger + merchant state + category fit agree with each other. |
| **Specificity** | ≥ 1 verifiable anchor; every number appears in the context's fact sheet; research claims carry their `source`. |
| **Category fit** | Correct salutation and tone; ≥ 1 allowed-vocab term where natural; 0 taboo terms. |
| **Merchant fit** | Owner first name; ≥ 1 merchant-specific fact (their metric, offer, history, locality); language preference honoured. |
| **Engagement compulsion** | ≥ 1 named lever (curiosity / loss aversion / social proof / effort externalisation / reciprocity / ask); single, low-friction CTA as the last sentence. |

**Hard blockers** (the message is regenerated or falls back to a template): invented number or name, taboo word, URL, more than one CTA, empty body, a verbatim repeat, wrong `send_as`.

### 7.1 Worked example — shape only, not to be copied

Merchant: Dr. Meera, Lajpat Nagar; CTR 2.1% vs peer 3.0%; 124 high-risk adult patients; languages en/hi. Trigger: `research_digest` → JIDA Oct 2026 p.14 fluoride-recall item.

> Dr. Meera, JIDA ka Oct issue aaya hai — ek finding seedha aapke 124 high-risk adult patients pe lagti hai: 3-month fluoride varnish recall ne 6-month ke comparison mein caries recurrence 38% kam ki (2,100-patient trial, p.14). Chahein to main abstract + ek patient-ed WhatsApp draft bhej doon? Reply YES.

Why: why-now (new issue), merchant-specific cohort number, cited source, clinical vocabulary, effort externalised, single CTA.

---

## 8. Evaluation plan (how we know we're winning)

| Stage | What | Pass criteria |
|---|---|---|
| Unit | Validators, classifier, store versioning | 100% of test cases pass |
| Golden set | Run the engine over all 30 canonical `test_pairs.json` → `submission.jsonl` | 0 blockers; every message hand-reviewed once |
| Local judge | `judge_simulator.py` (warmup, auto_reply, intent, hostile, phase2) | All scenarios pass; avg ≥ 8/10 |
| Adaptation | Our own injection script: bump digest/performance versions, add unseen trigger kinds and new customers | Output changes to reflect new facts; 0 stale facts; 0 invented facts |
| Replay | Our own 5-turn scripts for auto-reply hell, intent transition, hostile→GST, language switch, customer booking | Transcripts reviewed; correct `end`/`wait` usage |
| Load | 60-min simulated run, 12 ticks, 10 rps bursts | 0 timeouts, 0 malformed responses, p95 within target |
| Determinism | Same run twice | Identical outputs |

---

## 9. Deliverables

1. **Public bot URL** exposing the 5 endpoints (plus `/v1/teardown`), submitted on the portal along with name, email, phone and LinkedIn.
2. **README.md** (one page): approach, model choice, trade-offs, what extra context would help.
3. **submission.jsonl** (30 lines, one per canonical pair) — produced by our harness; useful as a self-check and as an attachment if asked.
4. **Source repo** (this folder): code, prompts, tests, the evaluation harness.

---

## 10. Milestones

| # | Milestone | Exit criteria |
|---|---|---|
| M0 | Repo + skeleton API deployed | 5 endpoints live on a public URL with stub responses; `judge_simulator` warmup passes |
| M1 | Context store + planner | Versioning/409 correct; tick selects triggers correctly; fallback template composer for every family |
| M2 | LLM composer + fact sheet + validators | 30 pairs generated with 0 blockers |
| M3 | Conversation engine | auto_reply / intent / hostile / off-topic / defer / booking handled; local scenarios pass |
| M4 | Quality pass | Per-family prompt tuning against the rubric; Hinglish tuning; adaptation tests |
| M5 | Hardening + submit | Load/determinism tests, README, final deploy, portal submission |

---

## 11. Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| LLM latency/timeouts push a call past 30 s | −1 per timeout, missed messages | Per-call deadline ~12 s, parallel composition, deterministic template fallback, cache |
| LLM invents numbers or names | Case capped at 5/dimension | Fact-sheet prompting + a numeric-provenance validator + regenerate/fallback |
| Free-tier hosting sleeps or restarts (state lost) | Healthz failures, lost context → disqualified | Always-on instance; single worker; no auto-deploy during the test window |
| Unseen trigger kinds mid-test | Bad or no messages | Generic family composer driven by the payload; restraint if nothing grounded |
| Over-messaging the same merchant | Spam penalty, low engagement | Suppression keys + fatigue cap + one action per merchant per tick |
| Spec conflicts (URLs allowed vs −3; JSONL vs URL deliverable) | Penalties | Choose the conservative reading: no URLs; deliver both URL and JSONL |
| LLM API quota exhausted mid-test | Fallback-quality copy | Budget alerts; cache; template fallback keeps us valid |

---

## 12. Open questions

1. Is the `submission.jsonl` still required on the portal, or only the URL? (Plan: produce it anyway.)
2. Will the judge send `POST /v1/teardown`? (Plan: implement it; harmless if unused.)
3. Exact merchant-reply simulator behaviour for customer conversations (`from_role: "customer"`) — not shown in the simulator; we design for it from the brief.
4. Should `hi`-only customers get Devanagari? (Plan: Roman-script Hindi-leaning Hinglish, the WhatsApp norm and safer for a judge to read; revisit if scores suggest otherwise.)
