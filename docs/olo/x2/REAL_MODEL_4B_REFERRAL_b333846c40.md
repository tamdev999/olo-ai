# X2 Stage 1: check 4b with the real model — referral to Fable

**Status: 4b remained NOT_EXERCISED on the one additional authorized attempt. Per the authorization, attempts stop here and the complete evidence is referred to Fable. No check failed in either run.**

- **Candidate:** `b333846c40150b091c3852a24647d31cb9eedbfc` (code `aef4b0cc34`), unchanged. The harness and the acceptance criteria are unchanged too.
- **Authorization:** one additional real-model attempt, at most 0.50 USD more. The harness cannot run 4b alone, so the isolation probe was rerun whole, with its stop line set to 0.50 USD, covering every bank of the run.

## The two real-model runs

| | Attempt 1 ([report](REAL_MODEL_FINAL_b333846c40.md)) | Attempt 2 |
|---|---|---|
| Evidence | [`hindsight_isolation_real_model_b333846c40.json`](hindsight_isolation_real_model_b333846c40.json) | [`hindsight_isolation_real_model_b333846c40_attempt2.json`](hindsight_isolation_real_model_b333846c40_attempt2.json) |
| Time (UTC, main phase) | 2026-12-16 09:20 to 09:23 | 2026-12-16 09:29 to 09:31 |
| Stop line | 4.50 USD | 0.50 USD |
| Checks | 11 PASS, 4b NOT_EXERCISED | 11 PASS, 4b NOT_EXERCISED |
| Upgrade rehearsal (8) | PASS | PASS |
| Spend | 0.187069 USD | 0.173448 USD: counterparty 0.055194 (156,600 input / 6,845 output tokens), business 0.097449 (289,005 / 8,956), legacy 0.020805 (59,706 / 2,411) |
| Model key in evidence and logs | absent | absent |

Item 12 ran once, in attempt 1's session, and passed: 0.013072 USD, [`hindsight_derived_real_model_b333846c40.json`](hindsight_derived_real_model_b333846c40.json).

**Total real-model expenditure for the final verification: 0.373589 USD.** That is 0.200141 for the first runs and 0.173448 for this attempt, within its 0.50 USD allowance.

## What 4b needs and did not get

Check 4b (`probe4b_several`, `scripts/olo/x2/hindsight_isolation_probe.py`) needs, before Alice's documents are replaced, at least one observation that cites facts from two or more documents, one of which is then replaced. Only with such an observation can it check that afterwards the observation is gone or cites no deleted fact, and that Olo's recall does not return it. In both runs the deployed model consolidated each document's facts into observations citing that document alone, so the precondition never formed. The probe records NOT_EXERCISED, never a pass, and the overall result is INCOMPLETE.

## The other evidence for the property 4b checks

None of this is real-model evidence for 4b; it is listed for the decision.

- **Stub-model runs of this code:** 4b PASS in [`hindsight_isolation_stub_aef4b0cc34.json`](hindsight_isolation_stub_aef4b0cc34.json) and earlier stub runs. The stub forms the multi-source observation deterministically.
- **Deterministic tests:** `test_an_observation_citing_a_replaced_document_is_never_recalled` (both server behaviours) and the derived-invalidation regressions. Since the derived-memory ruling, a replaced document's whole scope is cleared, so an observation citing it, whatever else it cites, does not survive a discharged invalidation.
- **Real model, item 12:** the old wording is gone from every observation of the counterparty after correcting one of four documents. That covers the same outcome by scope, but not the multi-source citation shape 4b looks for.
- **Delayed-stub real-server runs:** F1's shape (an observation worded from one document citing another) was demonstrated and cleared (`hindsight_derived_stub_aef4b0cc34.json`).

## For Fable to decide

1. Whether 4b's real-model precondition must be produced. A harness change would be needed to make it likely, for example documents written to invite a cross-document observation. That is a change to the verification and needs authorization.
2. Or whether the property is accepted on the stub, deterministic and item-12 evidence above, with 4b recorded as not exercisable with the deployed model.

No further attempt was made, and none will be without authorization.

## Infrastructure note

Just before attempt 2, a read-only pre-flight found production Hindsight (127.0.0.1:18800) not answering. The WSL distro had stopped while idle; the attempt's first command started it again, and production's own boot service was still starting it. Read-only checks right after the attempt showed it answering HTTP 200, its boot service and Hindsight processes about 205 s old, and its database listening. The probe uses its own ports and a disposable database; nothing in either run touched production. No probe listener was left on ports 18931 to 18933.
