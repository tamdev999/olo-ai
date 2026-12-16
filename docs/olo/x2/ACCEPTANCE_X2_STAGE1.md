# X2 Stage 1: acceptance record

**The product owner accepted X2 Stage 1 on 2026-12-16, on Fable's final disposition.**

- **Accepted candidate:** `b333846c40150b091c3852a24647d31cb9eedbfc` (code `aef4b0cc34c777e0391a6c84b4ae3b9dccaa28a3`).
- **Prior approvals:** both independent verifications passed this candidate: Technical Neon's targeted re-verification and the narrow architectural re-verification.
- **Changes after the candidate:** acceptance documentation and evidence only, all under `docs/olo/`. This record and the specification's acceptance entry are among them.

**Raw verdicts preserved:**

- Check 4b stays **NOT_EXERCISED**.
- Both real-model isolation runs stay **INCOMPLETE**.
- Acceptance is a recorded decision, not a PASS.

## Wording correction to the referral

Fable corrected one statement in `REAL_MODEL_4B_REFERRAL_b333846c40.md`, which is preserved unchanged. The referral says each document's facts were consolidated into observations citing that document alone. The probe shows something narrower: **before the replacement, no observation cited several documents including one about to be replaced.** This record and the specification use the narrower wording.

## Evidence for acceptance

| Evidence | Result | Where |
|---|---|---|
| Full Olo suite | 2,722 passed, 0 failed, 2 skipped | `VERIFICATION_FINAL_aef4b0cc34.md` |
| Derived probe (stub model) | 16 pass, 4 preconditions demonstrated | `hindsight_derived_stub_aef4b0cc34.json` |
| Asynchronous probe (stub model) | 21 pass, finding D's precondition demonstrated | `hindsight_async_stub_aef4b0cc34.json` |
| Isolation probe (stub model) | 12 of 12 pass | `hindsight_isolation_stub_aef4b0cc34.json` |
| Isolation probe (real model), two runs | 11 pass each, 4b NOT_EXERCISED, INCOMPLETE | `hindsight_isolation_real_model_b333846c40.json`, `hindsight_isolation_real_model_b333846c40_attempt2.json` |
| Item 12 (real model) | Pass, positive controls satisfied | `hindsight_derived_real_model_b333846c40.json` |
| Final real-model spend | 0.373589 USD | `REAL_MODEL_FINAL_b333846c40.md`, `REAL_MODEL_4B_REFERRAL_b333846c40.md` |

## Fable's final disposition (as supplied)

> Candidate: b333846c40150b091c3852a24647d31cb9eedbfc (code aef4b0cc34). The later commits add evidence only.
> Basis: I read the changes since my last disposition, the raw evidence files and the 4b probe code. I ran no tests.
>
> Ruling: Stage 1 is ready for acceptance. I agree with your recommendation on 4b and found no material deficiency that would justify reopening implementation.
>
> **1. Check 4b: accepted, with the gap recorded**
>
> 4b needs an observation that cites several documents, one of which is then replaced. The real model did not produce one in either run. I accept 4b without it for three reasons:
>
> - The protection does not depend on citations. Since the derived-memory ruling, replacing a document clears every observation in its scope, whatever each one cites. Recall withholds that scope until then. The model's choice of citations can no longer decide the outcome.
> - The exact shape was tested on real Hindsight. In the stub-model run, two observations cited a replaced document and another. After the replacement neither remained, none still cited a deleted fact, and recall returned none.
> - The outcome was tested with the real model. Item 12 passed with its positive controls. In both isolation runs, check 4 found no observation that named the old spelling or cited a replaced fact.
>
> Do not change the harness to force the shape. Documents written to provoke it would test the model's consolidation habits, not Olo's protection.
>
> Keep the raw verdicts unchanged: 4b stays NOT_EXERCISED and both runs stay INCOMPLETE. Acceptance is a recorded decision, not a PASS.
>
> One wording correction: the referral says each document's facts were consolidated into observations citing that document alone. The probe shows something narrower: before the replacement, no observation cited several documents including one about to be replaced. The acceptance record should use that wording.
>
> **2. The corrections I required**
>
> | Correction | Finding |
> |---|---|
> | Superseded signal documents are retired; merely unprojected ones are kept and named in health | Implemented as ruled |
> | Uncited observations escalate to a whole-bank debt, recorded before the clear | Implemented as ruled |
> | A queued retirement blocks both the clear and learned recall | Implemented as ruled |
>
> I also agree with the later fixes from Technical Neon's review:
>
> - Bank-wide view: retirement, clearing and withholding now consider every source's documents, not only the current source's. This closes a real gap that my review missed.
> - Recall setting: recall now follows the projection's commitment setting.
> - Missing documents: a confirmed document found absent at replacement now owes an invalidation.
>
> **3. Evidence for acceptance** (tabulated above)
>
> **4. Text for the specification record**
>
> X2 Stage 1 accepted at b333846c40 (code aef4b0cc34). Check 4b (an observation citing several documents, one of them replaced) is accepted on deterministic tests and on real Hindsight with a stub model. Its real-model precondition was not exercised in two authorized runs: before the replacement, no observation cited several documents including one to be replaced. Both runs remain recorded as INCOMPLETE. The property rests on scope invalidation, which does not depend on an observation's citations.
>
> This is a documentation-only change and needs no new verification run.
>
> **5. Carried forward, not blocking**
>
> - Automatic Hindsight restart is still your open decision. Until then, a changed document whose retain failed or was cancelled waits for a manual restart, and that can hold the whole bank's consolidation.
> - Recall's commitment setting must be passed by the first production code that calls recall_counterparty. Nothing in production calls it yet.
> - Metadata and content copies that are both still wanted are left for Stage 2 canonicalization.
> - Production Hindsight stopped when WSL went idle and came back only when something started WSL. This is a hosting issue, not a Stage 1 defect, but it should be fixed before anything relies on Hindsight being continuously available.
> - The known limitations already recorded in section 11 stand.
>
> Acceptance is your decision; I recommend it.

The specification records section 4's text in section 11, under "X2 Stage 1 acceptance", with the carried-forward items and an amendments-register entry.
