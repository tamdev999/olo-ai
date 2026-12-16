# X2 Stage 1: targeted final remediation — verification of aef4b0cc34

**Result: Technical Neon's B1, M1, M2 and M3 are corrected. Each new regression fails on `00fc19f6c4` and passes on the candidate. The full suite, the committed-tree checks and the three real-server stub probes pass, and healthy Calendar runs no longer report Gmail documents as withheld.**

- **Candidate:** `aef4b0cc34c777e0391a6c84b4ae3b9dccaa28a3`, Technical Neon's verification of `00fc19f6c4`.
- **Date:** 2026-12-16 (UTC). No model spend; production untouched.

Earlier evidence is unchanged.

## Corrections

| Finding | Change |
|---|---|
| B1 (blocking) | The counterparty stage still schedules only its own source's documents. Three decisions now use the whole bank's desired renderings (`desired_all`, with the stage's `await_commitment`): what is retired, what the invalidation clear waits for, and which documents withhold learned memory. One source's run therefore never mistakes another source's healthy documents for withheld ones, and never clears or discharges a debt while another source's replacement is still owed. The business stage is unchanged: its desired set is already bank-wide |
| M1 | `recall_counterparty` takes the projection's `await_commitment` (default `True`, as `ProjectionConfig`). It uses it for a signal document's current rendering, which decides both direct facts and the learned-memory gate. Olo's exact reads of olo.db are unaffected |
| M2 | Reproduced with reconciliation not due. A confirmed, tracked document that the replacement finds absent (deleted out of band) now owes its scope's invalidation, and in the business bank a refresh. This is recorded before anything else is sent, as reconciliation does for a missing document. A document never confirmed owes nothing |
| M3 | Item 12 now requires its positive controls before judging removal: the old date must have been learned, as a fact of the corrected document and as an observation. Otherwise the run reports `NOT_EXERCISED`, never a pass. It matches the date in either word order, and requires the corrected date as a fact and in recall. The isolation probe now stamps its evidence with the candidate SHA (`--candidate`, passed by the wrapper) |

## Regression tests (`tests/olo/test_x2_derived_invalidation.py`), red and green

All of the following fail on `00fc19f6c4` and pass on `aef4b0cc34`.

| Test | Failure on `00fc19f6c4` |
|---|---|
| A healthy Calendar run through `record_run` and `assess()` reports no Gmail document withheld | Calendar counts name the Gmail documents |
| Multi-source partial replacement: a name correction re-renders two Gmail emails, and Gmail's capped run replaces one. A Calendar run must not clear, and Gmail's next run completes and clears | Calendar clears and discharges |
| Upgrade: pre-contract Gmail confirmations and the whole-bank debt. A Calendar run must not discharge; Gmail's run replaces both rows and clears | Calendar discharges `*` |
| Recall with `await_commitment=True`, `False`, and by default, on a pending commitment | The default admits the document and its observation. The explicit cases fail with `TypeError`, because the parameter did not exist |
| A counterparty document found absent at replacement owes its scope; a business one owes the bank and a refresh | Nothing owed |
| A new document found absent owes nothing | Passes on both, as it should |

## Verification on the candidate

| Check | Result |
|---|---|
| Full Olo Linux suite, from a git checkout, 6 workers | 2,722 passed, 0 failed, 2 skipped; no retries |
| Committed-tree build checks | `check_removed` 0, `check_wording` 0, `test_build_checks.py` 35 passed; nothing untracked |
| `scripts/check --commit` against `e2393c1625` | footguns 40 = 40, shebangs 9 = 9, no-tmp 36 = 36, ruff 469 = 469, health 242 blocking (243 at baseline). blob-size and lazy-deps fail identically on both, from pre-existing files |
| Hermes core boundary (`check_core_diff.sh aef4b0cc34`) | OK |
| Derived probe (items 1 to 11) | 16 PASS, 4 preconditions DEMONSTRATED, no FAIL: [`hindsight_derived_stub_aef4b0cc34.json`](hindsight_derived_stub_aef4b0cc34.json) |
| Asynchronous probe | 21 PASS, D DEMONSTRATED, no FAIL: [`hindsight_async_stub_aef4b0cc34.json`](hindsight_async_stub_aef4b0cc34.json) |
| Isolation probe, stub model | 12 of 12 PASS, overall PASS, `candidate` = `aef4b0cc34c777e0391a6c84b4ae3b9dccaa28a3`. None of its 14 Calendar runs names a withheld document. On `69cbbd62ff`, 17 lines of the same evidence named healthy Gmail documents: [`hindsight_isolation_stub_aef4b0cc34.json`](hindsight_isolation_stub_aef4b0cc34.json) |

All three evidence files were scanned: no credentials; the only address is the synthetic `owner@biz.example`.

## Remaining limitations

- **Cost:** each counterparty stage run now computes the whole bank's desired set, every source's signals included, as reconciliation already did.
- **M1:** recall follows the projection's setting only if the caller passes it. The default matches `ProjectionConfig`'s. No production code calls `recall_counterparty` yet.
- **Item 12:** prepared, not run. With the stricter controls, a model that learns no observation with the old date gives `NOT_EXERCISED`.
- **Earlier limitations unchanged:**
  - a document merely not projected at present withholds its scope;
  - a replacement waiting on a restart holds the bank's consolidation (the restart decision is still open);
  - recall cost grows with a scope's documents;
  - a second Hindsight server on the same database cannot be detected;
  - the one unexplained refresh delay has not recurred.
- **Not addressed:** Technical Neon's architectural note on the `overdue()` cutoff's timestamp format. It is safe as called, and outside this remediation's scope.
