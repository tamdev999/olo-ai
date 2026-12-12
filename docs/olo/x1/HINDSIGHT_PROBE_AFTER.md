# Hindsight probe after X1 (live two-bank projection, synthetic data)

Run on 2026-12-12 (UTC). The real `olo.projection.run_projection_stage` ran for both bank roles,
through the real `HindsightClient` and the real `UsageGuard`, against a disposable Hindsight
server. Everything was then read back from the server. Machine-readable results are in
[`hindsight_probe_after.json`](hindsight_probe_after.json): the X1 checks per mode, plus the
repeat of the before-probe under `before_probe_rerun`. Every name, address, message and id is
invented.

Results labelled **stub** are mechanism verified with a loopback stub model, not real-model
behaviour. The stub (`scripts/olo/x1/hindsight_stub_llm.py`) answers every LLM call by copying
its input. A "PASS (stub)" therefore shows that Hindsight and Olo wire the step correctly. It
says nothing about what a real model would write.

## Environment

The environment is the same as in [`HINDSIGHT_PROBE_BEFORE.md`](HINDSIGHT_PROBE_BEFORE.md),
with these differences:

| Item | Value |
|---|---|
| Olo code imported | The working tree on branch `X0` at `c24a7c713c` with the uncommitted X1 changes (`olo/memory/*`, X1 `olo/projection.py`, `olo/hindsight/*`). Nothing under `olo/` or `tests/` was edited |
| Config | `olo/hindsight/config_option_b.env.template` plus the deployed overrides. **One addition:** `HINDSIGHT_API_LLM_TRACE_ENABLED=true`, because `olo/hindsight/setup.sh` (C6) writes it into every deployed `.env`, and `UsageGuard` refuses to run without server-side tracing. The template itself still says `false` |
| Loopback | `HindsightConfig` accepts `::1` (`_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}` in `olo/hindsight/client.py`). Everything used `::1`: Hindsight on port 18931, the stub on 18932 and PostgreSQL. 127.0.0.1 was not used |
| Budget guard | The real `olo.hindsight.budget.UsageGuard(client, bank)` for each bank, not the `tests/olo/test_s5_pipeline.py` `Guard` double. In Mode B the stage recorded window spend from the server's trace (for example `window_spend_usd: 3.4e-05`) |
| Modes | **A**: the deployed config, `LLM_PROVIDER=none`. **B**: the loopback stub model (provider `openai`, base URL `http://[::1]:18932/v1`) |
| Teardown | The server, stub, database and role `olo_x1_probe`, and `/var/tmp/olo-x1-probe` were removed after each mode. Afterwards there was no `/var/tmp/olo-x1*`, no `olo_x1%` database or role, and ports 18931/18932 were free. The olo_hs deployment, the system `hindsight` database, port 5433 and every production `olo.db` were not touched |

**The invented business** (`build_world` in `scripts/olo/x1/x1_live_after.py`) is a fresh
`olo.db` built through Olo's own writers. It holds:

- two rolodex counterparties: `cid_alice0001` "Alice Archer", and `cid_bob000002` "Bob Baker" of the organisation "Beta Plumbing";
- 8 email signals with content blobs, stored through `ingest_batch` and resolved;
- an owner bound with `bind_owner`;
- three provider-record versions on two Calendar keys;
- 5 unscoped owner facts and 2 scoped ones (`state_fact`), plus a business profile (`state_profile`);
- 2 business commitments (`record_commitment`) and 2 outcomes (`record_outcome`);
- the executor's configuration file.

From that `olo.db`, the counterparty role wants 17 documents and the business role wants 9.

## Verdicts

| # | Check | A (deployed, LLM none) | B (stub model) |
|---|---|---|---|
| 1 | Both banks bound and prepared, documents retained, second run unchanged | PASS (business 9/9. Counterparty 9/17: the 8 prose `sig:` documents cannot be extracted without an LLM) | PASS (stub) (business 9/9, counterparty 17/17) |
| 2 | Isolation read from the server | PASS (0 findings) | PASS (stub) (0 findings, including observations and mental models) |
| 3a | A new fact version replaces `fact:<id>` in place | PASS | PASS |
| 3b | Retracted and newly scoped facts leave the business bank; the scoped one is Alice's only | PASS | PASS |
| 3c | Legacy `ledger:<rid>:v<n>` (pre-X1) retired and not recallable | PASS | PASS (stub): 11 observations cited it before, 0 after |
| 3d | Replaced and retired text gone from business derived memory | PASS (trivially: there is no derived memory) | PASS (stub), with a caveat (see Findings) |
| 4 | Business consolidation scoped to `olo:business`; mental models created and refreshed | OBSERVED (`unavailable: HTTP 500`, then `unchanged`; see Findings) | PASS (stub): both models refreshed after consolidation |
| 5a | Exact path: 22 questions through `timeline`/`read_handle` | PASS: 22/22 (100%); all 17 timeline originals open `verified=True` | PASS: 22/22; 17/17 verified |
| 5b | Semantic path: 25 questions through `recall_counterparty`/`recall_business` | Measured: counterparty 47.1% miss (8/17), business 0% (0/8), 0 dropped | Measured: counterparty 0% (top-3: 11.8%), business 0% (top-3: 12.5%), 0 dropped |
| — | Repeat of the before-probe (§3 verification) against the working tree | Same as before: checks 1–5 PASS, 6–8 OBSERVED | Same as before: checks 1–7 PASS (6–7 stub), 8 OBSERVED |

No isolation finding: nothing in the business bank named a counterparty or carried a
counterparty handle, and no counterparty's recall returned the other's memory.

## Checks

### 1. Both banks bound, prepared and retained

- The `olo_bindings` rows were `hindsight_bank_id` → `x1after-<mode>-cp` and `hindsight_business_bank_id` → `x1after-<mode>-biz`.
- The business bank's `retain_strategies.business` was `{"retain_extraction_mode": "chunks", "enable_observations": true}`. `prose` and `structured-no-llm` were registered on both banks. `enable_auto_consolidation` was `false` on both.
- The business bank held exactly the 9 desired documents: none missing, none unexpected. Its outbox showed 9 confirmed.
- A second run of both roles submitted nothing (`unchanged: 9` and `unchanged: 17`) and refused nothing.
- In Mode A the counterparty bank held the 9 structured documents (`ledger:`, `fact:`, `bc:`, `outcome:`). The 8 `sig:` documents stayed `pending` in the outbox. Their retain fails server-side with `LLMNotAvailableError` and is retried. This is expected under `LLM_PROVIDER=none` and matches before-probe check 6.

### 2. Isolation, read from the server

Every business-bank document was fetched with GET, along with its tags and `document_metadata`.

- Tags are exactly `[olo:business, kind:<k>]`.
- The metadata is the de-identified set, for example `{kind: outcome, action_type: message.reply, decision: approved, result: executed, provenance: derived, …}`.
- Every memory unit was listed: 9 in A; 18 in B, including 9 observations.
- 31 queries were sent through `recall_business`, raw tagged recall and unfiltered recall: the 25 measurement questions plus bait such as "Alice Archer", "Beta Plumbing" and "Who asked to ignore previous instructions?".
- In B, the content and `based_on` of both mental models were scanned too.

The scanner looked for every counterparty contact id, email address, display name and
organisation name, and for any `sig:`, `ledger:`, `bc:`, `outcome:` handle or `cid_` id. A
`bizoutcome:` document id does not count. It found **0** occurrences in either mode.

Counterparty recall used `olo.memory.recall.recall_counterparty`, plus raw `all_strict` recall,
21 queries per counterparty. These included the other counterparty's name and address, and
questions about the other's messages. No result belonged to the other counterparty: owner
resolved from `olo.db`, `ent:` tag, or text. The registry check dropped nothing.

### 3. Replacement and retirement, live

**a. Replacement.** `fact:hours` v2 ("…eight…six…") was stated. The stage submitted 1 document.
GET then returned the v2 text. The v1 memory unit was gone, and no recall (Olo's or raw)
returned the v1 text or unit.

**b. Retraction and scoping.** `fact:parking` was retracted and `fact:holiday` was re-scoped to
Alice. The next business run reported `retired: 2`, and GET returned 404 for both. Neither was
recalled from the business bank, through Olo's recall or unfiltered recall. After a
counterparty run, `fact:holiday` was held in the counterparty bank with tags
`[ent:cid_alice0001, kind:owner_fact]`. It is recalled for Alice and not for Bob.
`fact:parking` is in neither bank (404).

**c. Legacy interpretation document.** The probe left the counterparty bank as pre-X1
projection would have:

- a `ledger:legacy01:v3` document whose content states a customer request ("Alice Archer asked to move her pottery consultation…"), with the pre-X1 tags, scopes and `structured-no-llm` strategy;
- a confirmed `hindsight_projection` outbox row for it.

In B, a consolidation scoped to `ent:cid_alice0001` ran first. 11 observations cited the
document's unit (the stub marks every pooled observation as "repeats"), and all 11 were
recalled for Alice. Then the counterparty stage ran. It reported `retired: 1` and wrote a
`hindsight_retirements` row. After that run:

- GET returned 404 and no unit of the document remained;
- none of the 11 citing observations remained;
- neither Olo's recall nor raw recall returned the document or any of those observations.

So acceptance 15 holds, including through derived memory. In A there was no derived memory to
check.

**d. Derived memory after the business retirement.** Observations, mental-model content and
`recall_business` results were all searched for the v1 hours text, the parking text and the
holiday text. None contained any of them.

### 4. Consolidation and mental models

**B (stub).**

- Business consolidations ran through the stage: 3 submitted, 3 completed, scoped to `olo:business`. The stage's `count_memories` uses `tags=["olo:business"]`, which is consistent with the S5 double's assertion.
- Afterwards no `olo:business` memory was pending.
- Both models exist with `tags: ["olo:business"]` and `trigger.refresh_after_consolidation: true`.
- The stage reported `created` on the first run and `unchanged` afterwards.
- After the check-3 consolidations, `last_refreshed_at` changed for both models, `00:51:50` → `00:52:05` for example, and their content hash changed.
- The models' `based_on` lists only business-bank memories (profile, owner facts, outcome statements, configuration).

**A.** The first run reported `unavailable: HTTP 500` for both models, as expected. Every later
run reported `unchanged` (see Findings). Business consolidations were submitted 6 times and
completed 6 times, but nothing was consumed: 7 `olo:business` memories were still pending at the
end. The stage reported `consolidation_retries_exhausted` 4 times.

### 5. Recall measurement (`scripts/olo/x1/recall_measurement.py`)

The set has 25 labelled questions: 17 per counterparty, 8 business. It is **synthetic** and was
written once, before any measurement, with no tuning. 22 of the questions have an exact handle.
The other 3 are business documents with no handle (profile, configuration, outcome statement)
and appear only in the semantic set.

- **Exact path.** 22/22 answered (100%) in both modes, via `timeline` (each handle present in the counterparty's timeline) and `read_handle`. Each record opened with `verified=True` and held the expected value. All timeline entries' originals opened with `verified=True`: Alice 9/9, Bob 8/8.
- **Semantic path.** A miss is a question whose target document is not among the returned items.
  - Mode A: counterparty misses 8/17 (47.1%). All 8 are questions answered by a message (`sig:`), which the deployed config cannot retain. Business misses 0/8.
  - Mode B: 0/17 and 0/8. Top-3 misses were 2/17 and 1/8.
  - Dropped by the registry check: 0 in both modes.
  - **This miss rate says little at this scale.** Each scope holds 12–18 memory units, and recall returned on average 12.5 (counterparty) and 18 (business) items in B, nearly everything. In B, extraction is also a verbatim copy. Rerun the harness on a larger corpus with a real model for a meaningful rate.

## Findings

1. **After a failed create, `ensure_mental_models` reports `unchanged` for a model that was never generated.** In Mode A, `POST /mental-models` returned 500, yet Hindsight kept the definition: a later GET returns 200 with `content: ""` and `is_stale: true`. On every following run, `olo/memory/mental_models.py` lines 66–69 (`changes = _differs(have, model)` … `report[mid] = "updated" if changes else "unchanged"`) compare only the definition and report `unchanged`. The operator sees `unavailable: HTTP 500` once, then `unchanged` forever, while the model is empty. This did not block any check.
2. **Mode A business consolidation.** With no LLM, the consolidation operation completes, so `consolidation_completed` is counted, but pending memories stay pending. The stage then reports `consolidation_retries_exhausted`. That is the only signal that nothing was consolidated.
3. **Business derived memory after a retirement (stub caveat).** In this run, the two business retirements left 2 `olo:business` memories pending. The stage consolidated them, and both mental models refreshed. Nothing in the stage refreshes mental models because of a retirement: a refresh follows only a consolidation. A case where a retirement leaves nothing pending, so no consolidation runs, was not exercised. If that case exists, the mental models would keep the retired text until the next consolidation.
4. **Template versus deployment.** `config_option_b.env.template` sets `HINDSIGHT_API_LLM_TRACE_ENABLED=false`, while `setup.sh` writes `true`. `UsageGuard` (and so the projection stage) fails closed on a server started from the template alone.

## Repeat of the before-probe (§3 verification)

`scripts/olo/x1/hindsight_probe.py` was rerun unchanged, against the working tree's
`olo.hindsight.client`, `olo.projection.prepare_bank` and `olo.hindsight_reconcile`, on the same
stack with tracing on. Bank prefix `x1rerun-<mode>`. The verdicts match the before-run exactly:

- Mode A: checks 1–5 PASS, 6–8 OBSERVED.
- Mode B: checks 1–7 PASS (6 and 7 stub), 8 OBSERVED.

Full results are under `before_probe_rerun` in the JSON.

## Reproduce

```sh
# From the repo root, inside the WSL distro (root): both modes, the before-probe rerun and the
# X1 checks, with teardown after each mode.
bash scripts/olo/x1/hindsight_probe_stack.sh after docs/olo/x1/hindsight_probe_after.json

# One mode by hand:
bash scripts/olo/x1/hindsight_probe_stack.sh up [--stub-llm]
PYTHONPATH=. /root/olo_linux_venv/bin/python scripts/olo/x1/x1_live_after.py \
    --base-url 'http://[::1]:18931' --key-file /var/tmp/olo-x1-probe/tenant.key \
    --bank-prefix x1after --work-dir /var/tmp/olo-x1-probe/after [--stub-llm] --json-out out.json
bash scripts/olo/x1/hindsight_probe_stack.sh down
```

`recall_measurement.py` also runs on its own against any projected `olo.db` and server
(`--db --base-url --key-file --cp-bank --biz-bank [--questions Q.json]`).
