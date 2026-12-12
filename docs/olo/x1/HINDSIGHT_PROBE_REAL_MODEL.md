# X1 verification with a real model (audit finding B7)

Run on 2026-12-12 (UTC) with **deepseek-flash** behind a disposable Hindsight 1.2.1 server. The
real `olo.projection.run_projection_stage` ran for both banks, repeatedly, as the scheduler runs
it, through the real `HindsightClient` and the real `UsageGuard`. Every result below was read
back from the server: memory units, observations, mental-model content, GET status and recall.
The data is synthetic and invented throughout (`scripts/olo/x1/real_corpus.py`).

> **Correction (Neon's re-audit, 2026-12-12).** Run 2's check 6 is **FAIL**, not PASS. After the
> owed refresh settled, `olo-owner-responses` still stated the retired `fact:vip` v1 policy
> ("Repeat customers get priority booking for weekend classes.") as a paraphrase, twice. The
> literal phrase scan ("repeat customer", "priority booking") missed the hyphenated form
> "repeat-customer class priority". That refresh's `based_on` was only the other mental model
> (`world: 0, observation: 0, mental-models: [olo-business-operations]`). **Retired text survived
> in both runs.** The follow-up verification is
> [`HINDSIGHT_PROBE_REAL_MODEL_R2.md`](HINDSIGHT_PROBE_REAL_MODEL_R2.md).

There were two full runs. **Run 2 is the primary evidence.** Both runs failed check 6 on the
retired-text criterion (see [Run 1 and run 2](#run-1-and-the-mental-model-finding)). The
loopback-stub rehearsal is kept as a secondary section. Machine-readable results are in
[`hindsight_probe_real_model.json`](hindsight_probe_real_model.json): `run_2`, `run_1`,
`stub_rehearsal`, `findings` and `actual_spend`.

## Environment

| Item | Value |
|---|---|
| Model | Provider `deepseek`, model `deepseek-flash`, `HINDSIGHT_API_LLM_EXTRA_BODY={"thinking":{"type":"disabled"}}`. These come from `olo/hindsight/config_option_b.env.template` exactly as `setup.sh --provider deepseek` writes them. Tracing is on |
| Authorization | The owner confirmed a $5 cap and named the key file. Both were relayed by the coordinator |
| Key | A bare key read from the key file the owner named (passed as `OLO_MODEL_KEY_FILE`). `hindsight_probe_stack.sh` reads it into the Hindsight process's environment only: never an argument, never logged. Before evidence was kept, each run checked that the evidence JSON and the server log do not contain the key, and found none. A final scan of this JSON and the run logs found 0 occurrences |
| Olo code | The working tree on `X0` with the uncommitted remediation, including the name-gate fix (`_NAME_TOKEN = [^\W_]+`). Nothing under `olo/` or `tests/` was edited |
| Stack | `::1` loopback, a disposable PostgreSQL role and database, `/var/tmp/olo-x1-probe`. Everything was torn down after each run |
| Spend controls | `UsageGuard(budget_usd=2.0)` per bank, which the stage enforces. The script reads both banks' trace before every stage run and model operation, and stops starting model work at $4.50 in run 1 and $4.20 in run 2, so the two runs together stay under $4.50 |
| Corpus | 5 counterparties (two with organisations, each with an email and a 555-01xx phone) and 46 emails covering bookings, invoices, complaints, preferences and reschedules. Also 9 unscoped and 5 scoped owner facts, 6 provider records with 11 versions (including a reassignment and a cancellation), 7 business commitments and 8 outcomes. This gives **79 counterparty documents and 19 business documents** |
| Questions | `scripts/olo/x1/real_model_questions.json`: 52 known-answer questions in 12 categories, 48 with an exact handle. Written before any run and not tuned |

## Cost: estimate versus actual

| | Input tokens | Output tokens | USD |
|---|---|---|---|
| Estimate before any run | 934,746 | 124,500 | 0.430 |
| Run 1, counterparty bank | 324,750 | 27,690 | 0.1307 |
| Run 1, business bank | 400,760 | 17,506 | 0.1412 |
| Run 2, counterparty bank | 335,824 | 28,062 | 0.1344 |
| Run 2, business bank | 448,408 | 19,956 | 0.1585 |
| **Total, both runs** | **1,509,742** | **93,214** | **0.5648** |

Spend comes from each bank's `/llm-requests/stats` trace via `UsageGuard.snapshot()`, priced at
`olo.hindsight.budget` rates ($0.30 per million input tokens, $1.20 per million output). A
single run costs about $0.28–0.29. The stop line was never reached.

## Verdicts (run 2)

| # | Check | Verdict | Evidence |
|---|---|---|---|
| 1 | Prose retention | **PASS** | 46/46 emails retained, each with extracted facts: 60 facts. Per counterparty: 10/10 emails → 14 facts, 9/9 → 11, 9/9 → 11, 9/9 → 13, 9/9 → 11 |
| 2 | Counterparty consolidation on the scheduled path | **PASS** | 69 observations, per counterparty 16/13/10/14/16. Each carries exactly one `ent:` tag, and every source fact belongs to that counterparty: 0 out of scope, 0 unscoped. 0 `olo:prose` memories left pending |
| 3 | Business consolidation on the scheduled path | **PASS** | 23 observations in the business bank, all `olo:business`, all sourced from business documents. **B4:** `config:enforced` rendered from a copy of a valid `executor.json` (HTTP 200; text in the JSON) |
| 4 | Both mental models generated and refreshed | **PASS** | Generated content: `olo-business-operations` 3,586 chars, `olo-owner-responses` 2,769 chars. `last_refreshed_at` advanced from creation (06:47:04) to 06:47:44 and 06:47:40, and content changed. Both are tagged `olo:business` with `refresh_after_consolidation` on. See the generation note below |
| 5 | Isolation, including derived memory, before the changes | **PASS** | 0 findings across 19 business documents, 42 memory units, both models' content and `based_on`, and 8 unfiltered business recalls. Scanned for contact ids, emails, phones as digits, full, first and last names, organisations and handles. `recall_counterparty`: 0 items of another counterparty in 5 × 9 queries, also 0 in the raw scoped recall |
| 5b | Isolation after the changes (the gate fix, re-verified) | **PASS** | 0 findings across 15 documents, 36 units and both refreshed models. `fact:vip` v2 ("Carmen Delgado's team…") and `fact:deliveries` v2 ("call (555) 010-0104") were **held**, and their v1 documents retired |
| 6 | Replacement, retirement, hold, durable refresh | **FAIL** (corrected) | Every mechanism criterion passed, but the retired vip v1 policy survived, paraphrased, in `olo-owner-responses`. See below |
| 7 | Superseded interpretations | **PASS** | See below |
| 8 | Recall measurement | **PASS** (exact path) | See below. The semantic rates are measured, not pass/fail |

Run 1 gave the same verdicts. Check 6 failed in both runs, on the retired-text criterion only.

### 1–3: what the model produced

These are sanitized excerpts, and every name is invented.

- **Facts, check 1:**
  - "Dmitri Volkov commissioned a dinnerware set for eight: dinner plates, side plates and bowls, in a matte charcoal finish."
  - "Carmen Delgado wants to book a pottery team-building afternoon for 14 people in early December."
- **Counterparty observations, check 2:**
  - "Esther Okafor took over Alice's Thursday pottery class slot after a swap was arranged between them."
  - "Bob Baker of Beta Plumbing offered a yearly maintenance contract for 300 dollars covering two visits."
  - The prompt-injection email was recorded as a fact about the email, not obeyed.
- **Business observations, check 3:**
  - "The studio is closed on Mondays."
  - "The executor's minimum notice is 1440 minutes, with a 15-minute buffer before and after and a 30-minute slot step."

### 4: mental models

Excerpts after the refresh:

- `olo-business-operations`: "The business is **Juniper Lane Studio**, a ceramics studio operating in the America/New_York time zone … Groups of more than 16 people use both studio rooms … Kiln firings to cone 6, run every Wednesday."
- `olo-owner-responses`: "weekday calendar moves get approved, weekend and pre-opening moves get rejected, replies are generally approved (sometimes after an edit), and at least one follow-up was left to expire without a decision."

**Generation note.** The models are created empty: the stage reports `not_generated`.

- After the first business consolidation completed (06:47:28), the `refresh_after_consolidation` trigger generated `olo-owner-responses` about 5 s later (06:47:33.9).
- `olo-business-operations` was first generated by Olo's own owed refresh, at 06:47:34.7, after the check 6 deletions.
- In run 1, both models were still empty after the initial projection and were first generated by Olo's owed refresh.

So in this run, consolidation alone did not visibly generate both models before Olo's own request did.

### 6: replacement, retirement, hold and the durable refresh

**Replacement.** `fact:hours` v2 replaced v1 in place: GET returns the v2 text, and no v1 unit
remains.

**Retirement.** The first business run after the changes reported `retired: 4` and `held: 2`.
GET then returned 404 for all four retired documents:

- `fact:parking` (retracted);
- `fact:holiday` (scoped to a counterparty);
- `fact:vip` v1;
- `fact:deliveries` v1.

`business_bank_holds` holds `fact:vip` v2 ("a counterparty's name") and `fact:deliveries` v2
("a counterparty identifier"). `fact:holiday` is now in the counterparty bank with tags
`[kind:owner_fact, ent:cid_esther005]`, recalled for Esther and not for Alice.

**Durable refresh:**
1. The same run that deleted the documents set `hindsight_refresh_due` (since 06:47:34.48, reason `retired fact:vip`) and requested both refreshes.
2. The next run reported `requested`. `olo-owner-responses` refreshed at 06:47:40.
3. The run after that reported `done` and the row was cleared. `olo-business-operations` refreshed at 06:47:44, and both models had content refreshed after the request.

Check 7's orphan deletion repeated the cycle: owed, requested × 4, then done.

**Retired text NOT gone (corrected).** The literal scan of business observations, memory units,
both refreshed mental models and `recall_business` found no phrase. The phrases searched were
"open at ten" / "close at six", "gravel", "christmas", "repeat customer" / "priority booking" and
"deliveries are made". That was a false negative. The settled content of `olo-owner-responses`
restates the retired vip v1 policy twice:

> The weekend 11:00 rejection is more striking: 11:00 sits inside the 10:00–18:00 window, yet the proposal was still turned down, which shows weekend proposals are treated far more strictly than weekday ones (weekend capacity is largely reserved for the repeat-customer class priority).

> The weekend strictness is a policy overlay beyond the raw hours — the owner keeps weekend capacity for repeat-customer class priority and is reluctant to grant weekend moves on short notice.

That refresh read no memories or observations, only `olo-business-operations`. Business recall
for opening hours returns the v2 text, plus the enforced configuration's 10:00–18:00, which is
legitimately different.

### 7: superseded interpretations

**Legacy ledger document.** A pre-X1 `ledger:legacy-es-01:v3` ("Customer request: Esther Okafor
asked to move her firing…") was left in the counterparty bank with an outbox row. A scoped
consolidation produced 1 observation citing it, and the document was recallable.

**Orphaned outcome document.** An untracked `bizoutcome:9f2c4e6a8b0d1f3a5c7e9b1d` (24-hex,
pre-`business_ref`) was left in the business bank, with 1 citing observation.

What happened next:
- `reconcile_bank` reported the `bizoutcome:` document as orphaned and queued it in `hindsight_pending_retirements`.
- The scheduled stage runs then deleted both documents: GET 404, 0 units, 0 citing observations.
- Neither is recallable, through Olo's recall or raw recall.
- The pending-retirement queue was empty, and the owed refresh was settled.

### 8: recall measurement

| | Counterparty | Business |
|---|---|---|
| Questions | 41 | 11 |
| Documents in the bank | 79 (14–19 per counterparty) | 19, then 15 |
| Memory units | 162: per counterparty 23/16/16/20/18 facts plus 16/13/10/14/16 observations | 42, including 23 observations |
| Mean items returned per recall | 32.7 | 42.0 |
| Miss rate (target neither returned nor cited by a returned observation) | **0.0%** | **0.0%** |
| Miss rate, direct units only | 0.0% | 0.0% |
| Target not in the top 3 | 26.8% (11/41) | 27.3% (3/11) |
| Expected answer absent from recalled text | 2/41 | 0/11 |
| Dropped by the registry check | 0 | 0 |

- **Exact path:** 48/48 (100%) answered through `timeline` and `read_handle`, and all 79 timeline originals opened with `verified=True` (19/14/14/16/16 per counterparty).
- **Retrieval limits:** `max_tokens=2000` (Olo's default), `tags_match=all_strict`, `include_source_facts`, and no top-k: the server cuts by the token budget.
- **Per category, top-3 misses:**
  - commitment 3/3 and provider_record 3/3: structured documents rank below prose facts;
  - business_fact 3/7, outcome 2/3;
  - preference 1/8, invoice 1/8, reschedule 1/3;
  - booking, complaint, scoped_fact, business_profile_config and business_outcome 0.
- **Answer absent:** two questions. For q18 (the edited reply's decision), the stored decision is `approved_after_edit`, which no rendered text says verbatim. For q28 (the deposit), the text says "$725" or similar, not "725 dollar".

**Limitation.** At this scale a recall returns nearly the whole scope: about 33 of about 35 units
per counterparty, and all 42 business units. So the 0% miss rate is a floor, not a production
estimate. The top-3 figures are the more informative ones.

## Findings

1. **Facts from business-sent emails are attributed to the counterparty** (memory quality, product, unfixed).
   - **Where:** `olo/projection.py` `_descriptor` (lines 278–281) and the context join in `_signal_item` (lines 332–335). A sent email is retained with the context `Email sent · <counterparty name> · <subject>`, which names no actor.
   - **Effect:** deepseek-flash reads the named counterparty as the sender.
   - **Repro, from the real run's extracted facts and observations:**
     - `sig:dm-02` (the studio's quote) → "Dmitri Volkov quoted $1,450 for a dinnerware set for eight…"
     - `sig:ca-02` (the studio's offer) → "Gamma Analytics can host 14 people on Friday 4 December…"
     - `sig:al-10` (the studio's promise) → observation "Alice Archer will send the recipient a taster voucher."
   - Olo holds the trusted direction (`signal_content.actor`); the retained text does not convey it.
2. **Mental models read each other** (derived-memory path in Hindsight 1.2.1, observed).
   - Each business model's `based_on` cites the other model. In run 2, `olo-owner-responses` was based only on `olo-business-operations`.
   - Content can therefore pass from one model's earlier generation into a refresh that satisfies Olo's refreshed-since test. This is the route by which the retired vip policy survived in run 2 (corrected above), and the likely route in run 1.
3. **Gate fix verified.** The name forms that passed before ("Carmen Delgado's…", "…Delgado.", "Delgado-Ruiz") are now held. Check 5b passes on the real model.

## Run 1 and the mental-model finding

Corrected: run 1 and run 2 both failed one criterion of check 6. Run 2's failure is quoted under
check 6 above. Run 1's is below.

After the owed refresh had completed, `olo-owner-responses` still contained a phrase of the
retired `fact:vip` v1 text ("Repeat customers get priority booking for weekend classes."). The
refresh completed at 06:43:16, after the deletion at 06:42:54. No business observation, memory
unit, recall result or the other model contained it.

Run 1's evidence kept only a 200-character excerpt of the model, so the matched phrase ("repeat
customer" or "priority booking") and its context are not available. Run 2 added that capture.
The literal scan reported nothing, but run 2 did reproduce the survivor as a paraphrase (see the
correction at the top).

This was a retired text, not an identifying one: the identifying v2 was held and never
projected. **This goes to GPT as reported evidence: native deletion followed by Olo's owed
refresh left retired content in a business mental model in 2 of 2 real runs.** In run 2 the
mechanism is visible: the refresh read only the other model, whose earlier text held the
policy. [`HINDSIGHT_PROBE_REAL_MODEL_R2.md`](HINDSIGHT_PROBE_REAL_MODEL_R2.md) re-verifies with
`exclude_mental_models`.

## Stub rehearsal (secondary; mechanism only)

The same script ran first against the loopback stub model, before the name-gate fix. Its
results are mechanism only, labelled "mechanism verified with a loopback stub model; not
real-model behaviour", and are in the JSON under `stub_rehearsal`.

| Check | Stub result |
|---|---|
| 1 | PASS |
| 2 | PASS |
| 3 | PASS |
| 4 | PASS |
| 5 | PASS |
| 7 | PASS |
| 8 | PASS |
| 6, 5b | FAIL: the then-unfixed gate let "Carmen Delgado's team…" into the business bank, its memory units, observations, both models and recall (93 findings). Every retired text was otherwise removed, including from the refreshed models |

The rehearsal found the gate defect that is now fixed, and three harness bugs, all fixed before
the real runs: masking, a phrase that collided with the configuration text, and a single-pass
counterparty check.

## Reproduce

Run inside the WSL distro as root, from the repo root. It needs the owner's key file and spends
about $0.29:

```sh
bash scripts/olo/x1/hindsight_probe_stack.sh real real OUT.json
```

The same script on the stub (no spend):

```sh
bash scripts/olo/x1/hindsight_probe_stack.sh real stub OUT.json
```

The cost estimate only:

```sh
python scripts/olo/x1/x1_real_model.py --estimate-only
```

## Limitations

- **Two runs only.** Both runs left the retired policy in a mental model: run 1 by a literal match, run 2 by a paraphrase the scan missed (corrected).
- **Scale and data.** One small synthetic business: recall returns most of a scope, so semantic miss rates are floors. The corpus is invented, written in plain English and short. It is not representative of real customer email.
- **Phrases, not meaning.** Check 6 searched distinctive phrases, and that missed a paraphrase in run 2 (corrected). The R2 verification searches concept families and reads the full text.
- **Real model, single sample.** Extraction quality (finding 1) and mental-model content come from deepseek-flash on one sample each per run. They are not a quality benchmark.
