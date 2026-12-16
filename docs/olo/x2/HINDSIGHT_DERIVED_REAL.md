# X2 Stage 1: derived memory invalidation against real Hindsight

**Result: all 20 checks PASS, and the precondition of finding F1 was demonstrated on the real server in all four cases.** Fable's verification items 1 to 11, against a disposable Hindsight 1.2.1 with a delayed stub model. Item 9, on which ruling A2 rests, passed: Hindsight ended a stalled consolidation and a stalled refresh itself, and neither wrote anything afterwards. Item 12 (a real-model run) is prepared and was not run.

**Run identity:**

- **Candidate:** `66e13954e8b84176ddeddfecef943b4e9a983fac`. The code ran from a `git archive` of that commit, not from the working tree.
- **Command:** `OLO_CANDIDATE=66e13954e8b84176ddeddfecef943b4e9a983fac bash scripts/olo/x2/hindsight_isolation_run.sh derived OUT.json`, as root in the WSL distro.
- **Date:** 2026-12-16 (UTC), 06:00 to 06:04. No model spend: the model is a loopback stub.

## Environment

| | |
|---|---|
| Hindsight | `hindsight-api-slim` 1.2.1, venv `/root/olo_m3_hindsight_venv` (the deployed build) |
| Stack | X1's `scripts/olo/x1/hindsight_probe_stack.sh up --stub-llm`, from the candidate archive: a disposable PostgreSQL role and database on `::1`, the deployed configuration template and overrides (auto-consolidation off) |
| Server | The stack's server is replaced, with its environment, by one Olo's supervisor starts. Its home's `.env` sets `HINDSIGHT_API_CONSOLIDATION_WALL_TIMEOUT=40`, `HINDSIGHT_API_REFLECT_WALL_TIMEOUT=40` and `HINDSIGHT_API_CONSOLIDATION_MAX_MEMORIES_PER_ROUND=4`, as a deployment would set them. Everything else is the stack's |
| Model | `scripts/olo/x2/hindsight_delay_stub.py`: X1's loopback stub with held requests. Mechanism only, not model behaviour |
| Olo paths | `run_projection_stage` (counterparty and business roles) over a desired set the probe states, through the real `HindsightClient`; Olo's outbox, operation and invalidation records; the recall gate's scope check (`olo.hindsight_derived.learned_current`); Olo's supervisor (`start`, `supervise_once`, `stop`) |
| Banks | `x2dcp` (counterparty), `x2dbiz` (business) |
| Data | Synthetic one-line documents |
| Teardown | Server, stub, database, role and work directory removed; no listener left on ports 18931 to 18933 |
| Production | Untouched. Every process the probe stopped was one it or the stack started, by its recorded PID |

**Harness:**

- [`scripts/olo/x2/hindsight_derived_probe.py`](../../../scripts/olo/x2/hindsight_derived_probe.py): the probe. It reuses the asynchronous probe's classes.
- [`scripts/olo/x2/hindsight_isolation_run.sh`](../../../scripts/olo/x2/hindsight_isolation_run.sh) `derived`: the wrapper.

**Evidence:** [`hindsight_derived_stub.json`](hindsight_derived_stub.json). It holds every check with what was observed, Olo's calls to Hindsight by kind, the supervisor's events and the stub's request counts.

## Results

A check is PASS or FAIL. A precondition is DEMONSTRATED or NOT_DEMONSTRATED, never a pass by default.

| Item | Check | Result | Observed |
|---|---|---|---|
| 9a | A stalled consolidation | PASS | The held consolidation was failed by the server after 40.1 s: "Task made no progress for 40s, its wall-clock limit for 'consolidation' … and was cancelled". Olo reported it overdue at once and sent no cancellation. Released 12 s after the failure, the model call wrote nothing (observations before and after: 0 and 0). Olo recorded it failed without a restart |
| 9b | A stalled refresh | PASS | Both of Olo's held refreshes were failed by the server after 40.2 s: "Task exceeded the 40s wall-clock limit for 'refresh_mental_model' … and was cancelled". Olo reported them overdue and sent no cancellation. After the release, neither model's `last_refreshed_at` changed. Olo then requested the owed refresh again, and it settled, with no restart |
| 1a-pre | F1's shape, counterparty | DEMONSTRATED | After sig:x2d:b was consolidated, sig:x2d:a's consolidation recalled its observation. The observation stating "Order A is paid by card" (sig:x2d:b's wording) then cited sig:x2d:a's fact as well as sig:x2d:b's, so it can outlive sig:x2d:b's deletion citing only a current document |
| 3 | Recall window | PASS | Once olo.db changed, and before any projection: the counterparty's learned memory was withheld; another counterparty's was not; the two unchanged documents remained admitted as direct facts |
| 1a | Counterparty replacement, no concurrency | PASS | The deletion owed `ent:cid_a`. The scope was cleared per memory (no bank-wide clear), confirmed empty and consolidated again. No observation with the old wording remained. The other counterparty's observations were unchanged, and the scope's learned memory was current again |
| 1b-pre, 1b | Counterparty retirement | DEMONSTRATED, PASS | The same shape for a retired document ("gift wrapped"). After the retirement, nothing with its wording remained |
| 1c-pre, 1c | Business replacement and retirement | DEMONSTRATED, PASS | The same shape in the business bank, for each. The bank's learned memory was withheld as soon as olo.db changed, then cleared bank-wide; nothing with the old wording remained |
| 2 | Deletion while a consolidation is held | PASS | The deletion was sent at once. The clear waited while the consolidation ran, and the scope's learned memory was withheld throughout: not admitted while owed, both before and after the release. Then the scope was cleared, and the old wording was gone |
| 4 | Successor consolidation | PASS | With a round limit of 4 and six documents, Olo's consolidation completed on the server and nothing of Olo's was unsettled. The server listed a successor Olo had not been told of (`dde913da…`), and the scope stayed owed while it ran. It was cleared once the server listed none |
| 5 | Interruption | PASS | A crash after the debt was recorded and before the deletion was sent left the scope owed and the document on the server. A clear whose read the server refused (HTTP 503) left the scope owed, and no consolidation started while it was owed. Both survived two Olo restarts (new connections), and the next runs completed |
| 6 | Rebuild with the attempt limit reached | PASS | With `max_consolidation_attempts=1` already used, a retirement with no new prose was cleared, and the scope was consolidated again: the clear reset the attempt count |
| 7 | Business refresh order | PASS | A refresh held over the content left by the first clear finished before Olo's next refresh, which was requested only after the second clear and settled the debt |
| 8 | Budget stop | PASS | With a consolidation and a refresh held, a budget stop sent no cancellation, no consolidation, no refresh and no retain of the new document. Both held operations completed and were settled, with no supervisor event |
| 11 | Unlinked prose and scoped requests | PASS | Unlinked prose was retained, but none of its facts was ever consolidated or cited by an observation. All 31 consolidation requests Olo sent were scoped (`[['olo:prose']]` or `[['olo:business']]`) |
| 10a | Start-up refused | PASS | With `HINDSIGHT_API_WORKERS=2` in the server's `.env` and the server crashed, two supervisor passes returned `misconfigured` without restarting it. Each invalid setting refused a start: workers 2, retention 3, and a consolidation or reflect wall timeout of 0. Nothing was spawned. Once the configuration was restored, the next pass restarted it |
| 10b | One-time upgrade clear | PASS | With the invalidation table and column removed from olo.db, learned memory was withheld before the migration even ran. The migration owed `*` in both banks, and each bank was cleared bank-wide and consolidated again |

Over the whole run Olo sent 11 per-memory clears, 10 bank-wide clears, 31 consolidation requests, 20 refresh requests and no cancellation.

## What this shows, and what it does not

- **Item 9 is established for Hindsight 1.2.1 as configured here.** The limits are enforced by the server's worker: the consolidation limit counts time without progress, and the refresh limit excludes time queued for a model permit. A limit of 0 disables enforcement, which Olo's supervisor now refuses. The 40-second limits were chosen to make the run short. The defaults are 7,200 s and 300 s.
- **F1's precondition** was produced through the route Fable describes without any concurrency: an observation recalled into a later consolidation call comes to cite that call's fact. The stub marks each recalled observation as repeated by each new fact, and Hindsight then adds the fact to the observation's sources. A real model chooses this itself; the stub fixes the choice. What the probe shows is the server's mechanism, not how often a model triggers it.
- **The deterministic regressions** (`tests/olo/test_x2_derived_invalidation.py`) cover the same items in-process. Item 1's tests fail on `e2393c1625` because the stale wording is kept or recalled, and pass on this candidate.
- **The probe states olo.db's desired set**, as the asynchronous probe does. Olo's renderers are covered by the suite and by the isolation probe.

## Regression checks on the candidate

| Check | Commit | Result |
|---|---|---|
| Full Olo Linux suite, from a git checkout, 6 workers | `66e13954e8` | 2,706 passed, 0 failed, 2 skipped; no file needed a retry |
| Committed-tree build checks | `66e13954e8` | `check_removed` 0, `check_wording` 0, `tests/olo/test_build_checks.py` 35 passed; nothing untracked in the checkout |
| `scripts/check --commit` against `e2393c1625` | `66e13954e8` | footguns 40 = 40, shebangs 9 = 9, no-tmp 36 = 36, ruff 469 = 469, health 242 blocking (243 at `e2393c1625`); blob-size and lazy-deps fail identically on both (pre-existing files) |
| Hermes core boundary (`scripts/olo/check_core_diff.sh`) | working tree at `66e13954e8` | OK: no change outside the permitted Olo paths |
| Isolation probe, stub model (`hindsight_isolation_run.sh stub`) | `66e13954e8` | 12 of 12 PASS, upgrade rehearsal included: [`hindsight_isolation_stub_66e13954e8.json`](hindsight_isolation_stub_66e13954e8.json) |
| Asynchronous probe (`hindsight_isolation_run.sh async`) | `5810371970` | 22 of 22 checks PASS; D demonstrated; assumptions as before (1 and 3 established, 2 refuted for a retain's 'failed'): [`hindsight_async_stub_5810371970.json`](hindsight_async_stub_5810371970.json) |

`5810371970` differs from `66e13954e8` only in the asynchronous probe. Its first run, on `66e13954e8` ([`hindsight_async_stub_66e13954e8.json`](hindsight_async_stub_66e13954e8.json)), gave 19 of 22, with three faults of the probe's own:

- **M2** held the next model calls before retiring a document. Under the new rule the owed refresh waits for the clear, and the clear waited for a consolidation still running. So the holds caught the server's automatic refresh after that consolidation, not Olo's request. The probe now waits until no consolidation or refresh of the bank runs, then holds and retires.
- **D2** looked for any "10 April". A document from an earlier scenario, still on the server, legitimately says that. D2 now looks for the deleted rendering's own wording.
- **M3**: the owed refresh did not settle within 180 s in that run. Re-run with the identical sequence and diagnostics (a scratch build, `66e13954e8` plus diagnostics only: [`hindsight_async_stub_m3_repro.json`](hindsight_async_stub_m3_repro.json)), it settled within two stage runs, about 6 s. It did so again with the corrected sequence. **The cause of the one miss was not captured.** M3 now records the stage runs, the owed refresh, the invalidations and the server's refreshes.

The suite on `339abcd9ee` (before `66e13954e8`) had one test fail once and pass on the runner's retry: `test_r1_a_superseded_holder_leaves_no_intent_that_blocks_the_owed_refresh`. Its fixture rewrote the executor configuration, whose time dates `config:enforced`. A rewrite in a later second owed a replacement as well as the scenario's retirement, and under the new rule the owed refresh waits for that clear. With every write forced into a later second, it failed every time on `339abcd9ee` and passed on `e2393c1625`. The configuration is now written once, as `e2393c1625` did for the lease-loss test. Forced: 5 of 5, and 136 of 136 across the six test files that build business configurations. Unforced: 20 of 20.

The derived probe was developed on three scratch builds before the candidate. Its first runs showed two faults of the probe's own: a round limit of 2 split a counterparty's documents across rounds, and an injected failure missed the clear. The product code also changed between those builds. A retirement's debt is now recorded before each deletion is sent, not after. The clear waits only for deletions Olo will send. The run on the candidate, above, is the evidence.

## Item 12, prepared and not run

[`scripts/olo/x2/hindsight_derived_real_probe.py`](../../../scripts/olo/x2/hindsight_derived_real_probe.py), run by `hindsight_isolation_run.sh derived-real OUT.json [STOP_USD]` with `OLO_MODEL_KEY_FILE` naming the owner's key file. It covers one counterparty with four synthetic one-line prose documents. It projects and consolidates them with the deployed model through Olo's projection stage and usage guard, then corrects one document. It checks that:

- the old wording is gone from the counterparty's facts, observations and recall;
- the other three documents' facts survive;
- the counterparty's learned memory was withheld before projection.

It records the spend, and stops at the stop line (0.5 USD by default) before submitting anything further. The wrapper checks the evidence, the probe log and the server log for the model key before anything is kept. It does not run the legacy phase in this mode. Run it only once independent review approves.
