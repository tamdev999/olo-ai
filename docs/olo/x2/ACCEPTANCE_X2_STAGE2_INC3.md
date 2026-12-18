# X2 Stage 2, increment 3: acceptance record

**The product owner accepted X2 Stage 2, increment 3 (model access, Jev and triage behind discovery) on 2026-12-18, on Fable's disposition. The product owner also decided to adopt `jev-1.16.0` before calibration.**

- **Accepted implementation:** `72f004ccd14110e293452c1f13601352cf2aa980`.
- **Live evidence:** `8a097c0f50d3e5adac1070540a469fd74215406e`, the live verification of the model clients at `72f004ccd1` (`LIVE_MODELS_72f004ccd1.md`).
- **Recorded at:** this commit, documentation only, on `8a097c0f50`. `72f004ccd1..8a097c0f50` changes only the specification and three files under `docs/olo/x2/`; no file under `olo/`, `tests/` or `scripts/` changed (Fable).
- **Independent verification:** both Neon reviews passed `72f004ccd1`, the technical and the architectural (Review history, below).
- **Fable's sign-off:** aligned with decision B and U1–U7, and ready to accept with no code change. The live evidence closes the one question the remediation record left open.
- **Full Linux suite on the accepted commit:** 3,011 passed, 0 failed, 2 skipped.
- **One correction to the disposition:** without a threshold set, Jev cannot dismiss, but triage can (Correction, below).
- **Jev pin:** the product owner adopts `jev-1.16.0`, decided on 2026-12-18 (Jev pin, below).
- **Further review:** this record is documentation only and needs no further Neon review (Fable).
- **Next increment:** it may start from this commit. It inherits the four new obligations and the preserved obligations below.
- **Still open:** seven decisions: two for the architect, four for the product owner, and one unassigned (Decisions still open, below).

## Review history

| Candidate | Technical Neon | Architectural Neon | Record |
|---|---|---|---|
| `72ab98fd02` (documentation head `36546a70bb`) | FAIL: B1 request options could bypass the request's guarantees; B2 timed-out attempts cost nothing, retries were undercounted and the budget was checked once; B3 triage could dismiss with a blank reason. Notes N1–N4: unbounded reads, attempt outcomes, the business-side promise, the Windows key-file test | **PASS**, with notes: per-candidate conclusions not recorded; a dismissal not told apart from a signal that only informed items | `VERIFICATION_STAGE2_INC3_72ab98fd02.md`; defects in `VERIFICATION_STAGE2_INC3_REMEDIATION_72f004ccd1.md` |
| `72f004ccd1` (documentation head `092cdd9604`) | **PASS** | **PASS** | `VERIFICATION_STAGE2_INC3_REMEDIATION_72f004ccd1.md`; this record |

The two verdicts on `72f004ccd1` are recorded as Fable's disposition reports them: both PASS, and both stand. Neon's own runs were on Windows. Their full texts were not supplied with this acceptance, so they are not reproduced here. Fable's hardening notes (below) carry the points they raise.

`72f004ccd1` is one commit on `36546a70bb`. It corrects B1–B3, N1–N4 and the two architectural notes. The 41 tests in `tests/olo/test_x2_inc3_remediation.py` reproduce them: 38 fail on `72ab98fd02` and all 41 pass on `72f004ccd1`.

## Evidence for acceptance

| Evidence | Result | Where |
|---|---|---|
| Full Olo Linux suite on `72f004ccd14110e293452c1f13601352cf2aa980`, fresh checkout, 6 workers | 160 files: 3,011 passed, 0 failed, 2 skipped (359.4 s); log SHA-256 `d2858cb6c9d983694fe298a396def4cf0e62193db9901f4020398a60178cc431` | `VERIFICATION_STAGE2_INC3_REMEDIATION_72f004ccd1.md`; run log not committed |
| The remediation defects, reproduced on `72ab98fd02` and corrected on `72f004ccd1` | 38 of 41 tests fail on `72ab98fd02`, each for the defect it names; all 41 pass on `72f004ccd1` | Same record |
| Windows | 120 passed, 1 skipped (the POSIX key-file test). The POSIX key-file checks run in the Linux suite above; Neon did not re-run them on Linux | Same record; hardening note 4 |
| Committed-tree build checks on `72f004ccd1` | Untracked files 0; `check_removed` 0 findings; `check_wording` 0 findings; `test_build_checks.py` 35 passed | Same record |
| `scripts/check --commit 72f004ccd1` | Exit 1, the same pre-existing failures as `72ab98fd02` (ruff 469, health 242 blocking and 7 advisory against `main`); one more file scanned | Same record |
| Live verification of both clients at `72f004ccd1`, unmodified, on synthetic data | Requests compatible and answers structured; usage reported and settled exactly. The output limit bounds reasoning, and reasoning is billed as output, so each attempt's admitted worst case is a true upper bound. `jev-1.14.0` and `jev-1.16.0` both serve Olo's requests unchanged | `LIVE_MODELS_72f004ccd1.md`, `live_models_72f004ccd1.json`, at `8a097c0f50` |
| Model spend for the increment | Live verification only: $0.13 billed by the generative provider (balance $10.70 to $10.57); about $0.0005 of Jev at list prices. 28 and 24 HTTP attempts, within the owner's bound of $2 and 30 per provider | `LIVE_MODELS_72f004ccd1.md` |
| Hermes core boundary | No file outside the allowed Olo paths; `olo/executor/` unchanged | Both verification records; the architectural review of `72ab98fd02` |

## Correction to the disposition

Fable's disposition says, under the live evidence: "No threshold set was created, so nothing could dismiss." The live record says the same. Both are imprecise.

- **Jev cannot dismiss.** With no threshold set in force, Jev concludes nothing, "yes" included (U3; implementation choice 3, below).
- **Triage can dismiss.** Triage's "no work" dismisses the signal, with a required reason, whether or not a set is in force (U2, I3). The record names triage as the decider and the set as "none".
- **In the live run, nothing was dismissed.** The probes called the clients directly, outside discovery, so no decision of any kind was written.

The disposition is reproduced below as supplied, with this correction marked where the sentence occurs. The live evidence record is left as committed.

## Jev pin

**Decided by the product owner on 2026-12-18: Olo adopts `jev-1.16.0`, before any calibration material is run.**

- **Basis:** Fable's leaning, which was not a ruling.
  - A threshold set binds to one Jev version (U4).
  - `jev-1.16.0` is supported to at least 2028-12-16. `jev-1.14.0` has no published retirement date, so calibrating on it risks doing the work twice.
  - Both versions serve Olo's requests unchanged (live evidence).
- **Not a basis:** the seven synthetic cases compared in the live record are not calibration material and support no finding.
- **Effect now:**
  - No code change. The accepted code takes the version from configuration and names none of its own; `jev-1.14.0` appears in code only as an example in a message and a docstring.
  - No threshold set exists, so the change voids none.
  - The specification now names `jev-1.16.0` (section 4, Jev).
- **Effect later:**
  - The worker's Jev configuration, when written, names `jev-1.16.0`.
  - Calibration material is run on `jev-1.16.0`, and the first threshold set names it.
  - Moving to any other version later voids that set (U4).
- **Price:** `jev-1.16.0` is $0.021 per million input tokens to 2026-12-31, then $0.042, the specification's figure. The billing terms are still to be confirmed from the console (Decisions still open).

## Hardening notes

None blocks acceptance; each fails toward caution or needs a forged test double (Fable).

1. **Zero-token usage:** an HTTP 200 reply reporting zero tokens settles at $0. Require positive prompt tokens, and positive completion tokens on answered or truncated replies.
2. **Overflowing token counts:** counts of 2^63 or more raise an overflow instead of settling at the worst case. The budget still fails closed.
3. **Missing same-matter conclusion:** a judge double can omit a same-matter conclusion for a candidate it was shown. The real judge always emits one for each.
4. **POSIX key-file checks:** Neon did not re-run them on Linux. The full Linux suite covers them.

## Obligations

### New obligations

1. **The worker's generative configuration:** set `thinking` explicitly, or give an output limit that covers reasoning. Otherwise triage truncates and retries at worst case.
2. **Budget exhaustion in the scheduled run:** a refused attempt must leave the signal undecided, to be retried. It is never dropped or dismissed.
3. **Shared generative account:** Olo's ledger bounds only Olo's spend, and Hindsight's model draws on the same balance. The owner may want a provider-side limit before scheduled runs.
4. **Jev availability:** TypeSafe has no balance endpoint. An empty account makes Jev unavailable and silently sends every decision to triage, so the run must report how often Jev was unavailable.

### Preserved obligations

- **From increment 2, unchanged:** the clock, X3, timelines and memory, the integrated discovery run, and the operator's view (`ACCEPTANCE_X2_STAGE2_INC2.md`, Preserved obligations).
- **Models:** the doubles are now replaced by real clients. Same-matter and triage quality on labelled material is still owed.
- **Calibration:** no approved threshold set exists, so Jev cannot dismiss; triage still decides, and may dismiss.
- **Scope exclusions:** commitment writing, scheduled discovery, preparation, executor changes and real-mailbox processing.

## Decisions still open

This acceptance decides only the Jev pin (above).

| Decision | Owner | Needed |
|---|---|---|
| How a commitment made to several participants is recorded | Architect | Before the commitment writer is built |
| The provider-record shape (I10) | Architect | X3, with I10 |
| Whether backfilled mail may open work | Product owner | Before discovery runs on a real mailbox |
| Jev's billing terms (charged price, output tokens, refused requests), from the console or invoice | Product owner | Before X2 relies on cost |
| Authorisation for the worker to use the generative key | Product owner | Before the worker's generative client runs |
| Where the worker's Jev key lives | Product owner | Before the worker's Jev client runs |
| Who supplies the labelled calibration material and the held-out evaluation material | Unassigned | Before X2 acceptance |

## Implementation choices accepted

These go beyond the rulings, and Fable accepts each:

1. **Allowlist of request options** instead of a longer denylist. It is stricter than decision B required and names no provider (I11).
2. **Admit, then settle:** each attempt is admitted at its worst case, then settled; uncertain outcomes keep the worst case.
3. **No set in force means Jev concludes nothing**, "yes" included. This is stricter than U4, which allowed provisional opening thresholds without a set. As a result, every signal costs one triage call until a set exists.
4. **Tables changed in place.** `72ab98fd02` was never accepted, pushed or deployed.
5. **A reason on every triage answer**, not only on dismissals.

## Fable's disposition (as supplied)

> Disposition: X2 Stage 2, Increment 3 at `72f004ccd1`
>
> Aligned with decision B and U1–U7, and ready to accept with no code change. Both Neon PASS verdicts stand, and the live evidence closes the one question the remediation record left open.
>
> I read the remediation record, the live verification record and its specification change. I also spot-checked olo/discovery/thresholds.py, olo/discovery/evidence.py and the pin check in olo/models/jev.py. I ran no tests and repeated no audit.
>
> What I confirmed
>
> * Nothing but documents after the candidate. `72f004ccd1..8a097c0f50` changes the specification and three files under `docs/olo/x2/`; no file under `olo/`, `tests/` or `scripts/` changed.
> * Full Linux suite is recorded for the candidate: 3,011 passed, 0 failed, 2 skipped, with the log's hash in the record. Neon's own runs were on Windows.
> * U1–U7 are built as ruled:
>    * threshold sets are versioned, append-only, name their Jev version, calibration material and approver, and are void for any other version;
>    * a provisional set holds no low thresholds;
>    * a probability exactly at a threshold goes to triage;
>    * triage answers in three values and is never asked for a confidence figure;
>    * each decision records its decider, the set in force ("none" included) and the threshold a Jev conclusion passed.
> * Live evidence:
>    * Both clients worked unchanged against their providers on synthetic data, for $0.13.
>    * The output limit bounds reasoning, and reasoning is billed as output, so each attempt's admitted worst case is a true upper bound.
>    * No threshold set was created, so nothing could dismiss. **[Corrected at acceptance: with no threshold set, Jev cannot dismiss, but triage can. In the live run nothing was dismissed, because the clients were called outside discovery. See "Correction to the disposition".]**
>
> Choices I accept
>
> * Allowlist of request options instead of a longer denylist. It is stricter than decision B required and names no provider (I11).
> * Admit at worst case, then settle, with uncertain outcomes kept at worst case.
> * No set in force means Jev concludes nothing, "yes" included. This is stricter than U4, which allowed provisional opening thresholds without a set. The consequence is that every signal costs one triage call until a set exists.
> * Tables changed in place. `72ab98fd02` was never accepted, pushed or deployed.
> * Reason required on every triage answer, not only on dismissals.
>
> Jev pin
>
> The pin stays `jev-1.14.0`, and the decision stays open with the architect and the product owner, due before calibration material is run. Seven synthetic cases are not grounds to move it, and the live record rightly makes no finding.
>
> My leaning, not a ruling: calibrate on 1.16.0. A threshold set binds to one version (U4), 1.16.0 has published support to 2028-12-16, and 1.14.0 has no retirement date, so calibrating on it risks doing the work twice.
>
> **[Decided at acceptance: the product owner adopts `jev-1.16.0` before calibration. See "Jev pin".]**
>
> Hardening notes preserved
>
> None blocks acceptance; each fails toward caution or needs a forged test double.
>
> 1. Zero-token usage on an HTTP 200 reply settles at $0. Require positive prompt tokens, and positive completion tokens on answered or truncated replies.
> 2. Token counts of 2^63 or more raise an overflow instead of settling at worst case. The budget still fails closed.
> 3. A judge double can omit a same-matter conclusion for a shown candidate. The real judge always emits one for each.
> 4. POSIX key-file checks were not re-run by Neon on Linux. The full Linux suite covers them.
>
> Obligations added by this increment
>
> * Worker's generative configuration: set `thinking` explicitly, or give an output limit that covers reasoning. Otherwise triage truncates and retries at worst case.
> * Budget exhaustion in the scheduled run: a refused attempt must leave the signal undecided and retried, never dropped or dismissed.
> * Shared generative account: Olo's ledger bounds Olo's spend only, and Hindsight's model draws on the same balance. The owner may want a provider-side limit before scheduled runs.
> * Jev availability: TypeSafe has no balance endpoint. An empty account makes Jev unavailable and silently sends every decision to triage, so the run must report how often Jev was unavailable.
>
> Obligations preserved
>
> * From Increment 2, unchanged: the clock, X3, timelines and memory, the integrated discovery run, and the operator's view.
> * Models: the doubles are now replaced by real clients. Same-matter and triage quality on labelled material is still owed.
> * Calibration: no approved threshold set exists, and Jev's dismissal stays disabled.
> * Scope exclusions: commitment writing, scheduled discovery, preparation, executor changes and real-mailbox processing.
>
> Decisions still open
>
> * Architect:
>    * the Jev pin, with the product owner;
>    * how to record a commitment made to several participants;
>    * the provider-record shape (I10).
> * Product owner:
>    * whether backfilled mail may open work;
>    * Jev's billing terms from the console;
>    * authorisation for the worker to use the generative key, and where the Jev key lives.
> * Unassigned: who supplies the calibration and held-out material.
>
> Acceptance
>
> Record acceptance in a docs-only commit that:
>
> * names `72f004ccd1` as the accepted code and `8a097c0f50` as the live evidence;
> * includes both Neon verdicts and the full-suite result;
> * lists the hardening notes and the obligations above.
>
> That commit needs no further Neon review.
