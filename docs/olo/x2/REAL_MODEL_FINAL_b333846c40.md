# X2 Stage 1: final real-model verification of b333846c40

**Verdict: INCOMPLETE — not a PASS.**

- Item 12 (derived memory) **PASS**, with every positive control satisfied.
- The isolation and replacement verification passed 11 of its 12 checks, upgrade rehearsal included. Check **4b was NOT_EXERCISED**: the real model never wrote the observation that check needs. An unexercised scenario is not a pass, so that run's overall result is INCOMPLETE.
- **No check failed.**

**Run identity:**

- **Candidate:** `b333846c40150b091c3852a24647d31cb9eedbfc` (code `aef4b0cc34`), approved by both independent verifications. Code ran from a `git archive` of that commit; the working tree was clean at that commit.
- **Date:** 2026-12-16 (UTC).
- **Infrastructure:** X1's disposable stack (`hindsight_probe_stack.sh up --real-model`): a disposable PostgreSQL role and database plus Hindsight 1.2.1 on `::1`, removed on exit. No listener was left on ports 18931 to 18933. Production Hindsight (127.0.0.1:18800) was not touched; it answered HTTP 200 before and after.
- **Model key:** read in-process from the owner's key file, into the server's environment only. The wrapper checked the evidence, the probe log and the server log for it before keeping anything: absent. The kept JSON was checked again: 0 occurrences.
- **No implementation, production or remote change.**

## Expenditure

| Run | Command | Stop line | Actual spend |
|---|---|---|---|
| Isolation and replacement, with the upgrade rehearsal | `OLO_CANDIDATE=b333846c40… OLO_MODEL_KEY_FILE=… hindsight_isolation_run.sh real OUT.json` | 4.50 USD (default) | **0.187069 USD**: counterparty bank 0.055657 (157,574 input, 6,987 output tokens); business bank 0.110604 (330,184 / 9,624); legacy (pre-contract) bank 0.020809 (59,631 / 2,433) |
| Item 12 | `… hindsight_isolation_run.sh derived-real OUT.json` | 0.50 USD (default) | **0.013072 USD** (35,905 input, 1,917 output tokens) |
| **Total** | | | **0.200141 USD** |

Spend is Olo's usage-guard measure (Hindsight's per-bank LLM statistics at the configured prices), the same measure the stop lines use.

## Isolation and replacement (real model)

Evidence: [`hindsight_isolation_real_model_b333846c40.json`](hindsight_isolation_real_model_b333846c40.json), stamped with the candidate SHA. Run 09:20 to 09:23 UTC after the legacy phase (pre-contract build `f3fa3b9e8e`).

| Check | Verdict |
|---|---|
| 1 Retention and retrieval | PASS: 6/6 participant copies held and recalled; exact path verified 4/4 |
| 2 Isolation | PASS: 0 findings over two scans; positive controls 14/14 participant-marker pairs found |
| 3 Participant growth | PASS |
| 4 Replacement | PASS: 3 of 3 re-rendered documents. Before confirmation, Olo returned none of them, while raw Hindsight returned 10, 4 with the old spelling |
| **4b Multi-source observations** | **NOT_EXERCISED**: no observation cited facts of several documents including a replaced one, so removal of such an observation could not be judged |
| 4c Unlinked to linked | PASS |
| 5 Retirement, 5b interrupted replacement | PASS |
| 6 Historical provider record | PASS |
| 7 Business bank, 7b business fact correction | PASS |
| 8 Upgrade rehearsal | PASS: 3 documents confirmed by the pre-contract build were not recalled before the upgrade (raw Hindsight 5) and were replaced once; none of their original facts remained |

The same check, 4b, passed on the stub-model runs of this code: `hindsight_isolation_stub_aef4b0cc34.json` and earlier. The deterministic suite also covers it (`test_an_observation_citing_a_replaced_document_is_never_recalled`). Whether a real model forms such an observation is the model's choice, and in this run it did not.

## Item 12 (real model)

Evidence: [`hindsight_derived_real_model_b333846c40.json`](hindsight_derived_real_model_b333846c40.json). One counterparty, four synthetic one-line prose documents; one is corrected ("ships on 10 April" → "ships on 24 April").

| Control or check | Observed |
|---|---|
| Positive control: old date learned as a fact of the corrected document | "Order R-100 for the walnut table ships on 10 April. \| When: 10 April" |
| Positive control: old date learned as an observation | "Order R-100 for the walnut table ships on 10 April." |
| Learned memory withheld once olo.db changed, before projection | yes |
| Old date, in either word order, left in facts or observations after | none |
| Old date in recall | none |
| Corrected date as a fact | "Order R-100 for the walnut table ships on 24 April. \| When: 24 April" |
| Corrected date in recall | yes: the fact and its observation |
| The other three documents' facts | all survive |
| **Verdict** | **PASS** |

## What remains

The final verdict cannot be PASS while check 4b is unexercised with the real model. Two ways to close it:

- **Re-run the real-model isolation probe** (about 0.19 USD per run, same stop line). The model may or may not form a multi-source observation citing a replaced document.
- **Accept 4b on its stub and deterministic evidence.** That is a decision for the architect and the product owner, not one made here.

Nothing was re-run without authorization.
