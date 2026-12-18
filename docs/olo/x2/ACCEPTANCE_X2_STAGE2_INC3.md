# X2 Stage 2, increment 3: acceptance record

**The product owner accepted X2 Stage 2, increment 3 (model access, Jev and triage behind discovery) on 2026-12-18, on Fable's disposition. The product owner also decided to adopt `jev-1.16.0` before calibration.**

- **Accepted implementation:** `72f004ccd14110e293452c1f13601352cf2aa980`.
- **Live evidence:** `8a097c0f50d3e5adac1070540a469fd74215406e`, the live verification of the model clients at `72f004ccd1` (`LIVE_MODELS_72f004ccd1.md`).
- **Recorded at:** `d1466b9eca`, documentation only, on `8a097c0f50`. The commit after it adds both complete Neon verdicts and corrects three references, also documentation only. `72f004ccd1..8a097c0f50` changes only the specification and three files under `docs/olo/x2/`; no file under `olo/`, `tests/` or `scripts/` changed (Fable).
- **Independent verification:** both Neon reviews passed `72f004ccd1`, the architectural and the technical. Both verdicts are reproduced in full at the end of this record.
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

Both reviews of `72f004ccd1` audited the code candidate with the documentation head `092cdd9604` on top. Their full texts are below. Fable confirmed that both stand. Neither covers the live verification, which came later (`8a097c0f50`).

`72f004ccd1` is one commit on `36546a70bb`. It corrects B1–B3, N1–N4 and the two architectural notes. The 41 tests in `tests/olo/test_x2_inc3_remediation.py` reproduce them: 38 fail on `72ab98fd02` and all 41 pass on `72f004ccd1`.

## Evidence for acceptance

| Evidence | Result | Where |
|---|---|---|
| Full Olo Linux suite on `72f004ccd14110e293452c1f13601352cf2aa980`, fresh checkout, 6 workers | 160 files: 3,011 passed, 0 failed, 2 skipped (359.4 s); log SHA-256 `d2858cb6c9d983694fe298a396def4cf0e62193db9901f4020398a60178cc431` | `VERIFICATION_STAGE2_INC3_REMEDIATION_72f004ccd1.md`; run log not committed |
| The remediation defects, reproduced on `72ab98fd02` and corrected on `72f004ccd1` | 38 of 41 tests fail on `72ab98fd02`, each for the defect it names; all 41 pass on `72f004ccd1` | Same record |
| Windows | 120 passed, 1 skipped (the POSIX key-file test). The POSIX key-file checks run in the Linux suite above; Neon did not re-run them on Linux | Same record; hardening note 4 |
| Technical Neon's own runs, on Windows, loopback only | 38 failed and 3 passed on `72ab98fd02` with the remediation tests added; 279 passed, 1 skipped on `092cdd9604`; adversarial script on concurrent budgets, interruptions, midnight, invalid usage and configuration | Technical verdict, below |
| Committed-tree build checks on `72f004ccd1` | Untracked files 0; `check_removed` 0 findings; `check_wording` 0 findings; `test_build_checks.py` 35 passed | Same record |
| `scripts/check --commit 72f004ccd1` | Exit 1, the same pre-existing failures as `72ab98fd02` (ruff 469, health 242 blocking and 7 advisory against `main`); one more file scanned | Same record |
| Live verification of both clients at `72f004ccd1`, unmodified, on synthetic data | Requests compatible and answers structured; usage reported and settled exactly. The output limit bounds reasoning, and reasoning is billed as output, so each attempt's admitted worst case is a true upper bound. `jev-1.14.0` and `jev-1.16.0` both serve Olo's requests unchanged | `LIVE_MODELS_72f004ccd1.md`, `live_models_72f004ccd1.json`, at `8a097c0f50` |
| Model spend for the increment | Live verification only: $0.13 billed by the generative provider (balance $10.70 to $10.57); about $0.0005 of Jev at list prices. 28 and 24 HTTP attempts, within the owner's bound of $2 and 30 per provider | `LIVE_MODELS_72f004ccd1.md` |
| Hermes core boundary | No file outside the allowed Olo paths; `olo/executor/` unchanged | Both verification records; the architectural review of `72ab98fd02` |

## Correction to the disposition

Fable's disposition says, under the live evidence: "No threshold set was created, so nothing could dismiss." The live record says the same. Both are imprecise.

- **Jev cannot dismiss.** With no dismissal threshold in force, Jev may never dismiss alone (U3). As built, with no set in force it concludes nothing at all, "yes" included (implementation choice 3, below).
- **Triage can dismiss.** Triage's "no work" dismisses the signal, with a required reason, whether or not a set is in force (U1, U3, I3). The record names triage as the decider and the set as "none".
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
  - The specification now names `jev-1.16.0` as the governing pin (section 6, Jev). Its dated verification records keep the version they ran on.
- **Effect later:**
  - The worker's Jev configuration, when written, names `jev-1.16.0`.
  - Calibration material is run on `jev-1.16.0`, and the first threshold set names it.
  - Moving to any other version later voids that set (U4).
- **Price:** `jev-1.16.0` is $0.021 per million input tokens to 2026-12-31, then $0.042, the specification's figure. The billing terms are still to be confirmed from the console (Decisions still open).

## Hardening notes

Raised by the technical Neon review (its section 3, below) and preserved by Fable. None blocks acceptance; each fails toward caution or needs a forged test double (Fable).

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

## Architectural Neon, on `72f004ccd1` (as supplied)

> **Independent Architectural Alignment Review — X2 Stage 2, Increment 3 Remediation**
>
> **Verdict: PASS** against candidate `72f004ccd14110e293452c1f13601352cf2aa980` (with docs-only verification record `092cdd9604a60c0cc659f99f98e858904c390818` on top).
>
> **1. Decision B & Allowlisted Request Configuration**
>
> * Allowlist over denylist (generative.py, L148-L153, L225-L238): `OPTIONS` permits only 8 provider-neutral sampling/stop/reasoning fields (`frequency_penalty`, `presence_penalty`, `reasoning_effort`, `seed`, `stop`, `temperature`, `thinking` restricted strictly to `{"type": "enabled"|"disabled"}`, `top_p`), each type- and range-checked. Validated options are recursively frozen (`MappingProxyType` / `tuple`), re-checked on every `_body()` build, and followed by seam-owned fields (`model`, `messages`, `max_tokens`, `response_format`) written last.
> * Architectural assessment (Choice 1): Aligned (strictly stronger). An allowlist blocks alternate output-limit names, tool/function execution, server-side search/storage, streaming, and billing-tier flags by construction while naming zero providers anywhere in `olo/models/` or `olo/discovery/` (I11). Requiring a reviewed one-line addition to `OPTIONS` for a future provider is proportionate to the trust boundary.
>
> **2. Revised Accounting & Trust Boundaries**
>
> * Double-entry append-only ledger (usage.py, L157-L204): Preserves strict `BEFORE UPDATE`/`BEFORE DELETE` append-only triggers on `model_usage`. Every attempt—retries included—is admitted before sending via a single atomic `INSERT ... SELECT ... WHERE` budget check charging the full worst case, then settled once (`admission INTEGER UNIQUE REFERENCES model_usage(id)`) with a delta row dated to `ticket.day` (keeping midnight-crossing attempts in one UTC day).
> * Attempt lifecycle & failure bounds (transport.py, L158-L210, generative.py, jev.py, L199-L225):
>    * Connection failure before request transmission (`conn.connect()`) settles as `not_sent` and refunds the call/charge (`calls = -1`).
>    * `temporary`, `no_reply`, and interrupted attempts (`unsettled` in `model_attempts`) retain full worst-case charges (Choices 2 & 3), failing conservatively toward higher spend and bounding retry storms.
>    * Both clients cap retries uniformly at `MAX_ATTEMPTS = 5`, replies are bounded at `MAX_REPLY_BYTES = 1 MiB`, and outcomes (`answered`, `refused`, `malformed`, `truncated`, `temporary`, `no_reply`, `not_sent`) are recorded accurately with HTTP status.
>    * `read_key()` is unchanged on POSIX (regular non-symlink, `0o077` mode check intact); only the POSIX permission/symlink test assertions are platform-gated.
>    * The open live-verification note on whether reasoning tokens are billed beyond `max_output_tokens` is accurately documented in SPECIFICATION.md.
>
> **3. U1–U7 & I3 Evidence Records**
>
> * Reason enforcement (shapes.py, triage.py, evidence.py, passes.py): Enforced at three layers—triage's answer shape (`required=True`, Choice 6), `evidence.conclusive()`, and `passes._shared()`—so no triage or Jev `no_work` decision can pass with a blank reason.
> * Business-side promise biconditional (passes.py): Business-authored signals must carry a validated `promise` answer, and non-business signals must not (U7).
> * Dismissal vs. informed distinction (evidence.py, effects.py, deciders.py): `decision_evidence` records `decision`, separating `no_work` dismissals from `informed` outcomes; `JEV_NO_WORK` replaces `JEV_DISMISSED`.
> * Per-candidate `same:<id>` conclusions (deciders.py, L131-L140, passes.py, evidence.py): Recorded per candidate across both shared and participant passes and validated against shown candidates, confirmed items, and `conclusive()`. Participant isolation remains intact (participant conclusions stay in `decision_evidence` only).
>
> **4. Migration Scope & Hard Boundaries**
>
> * Table DDL changes (Choices 4 & 5): Modifying `model_usage` and `decision_evidence` in place inside `adopt()` is appropriate—`72ab98fd02` was never accepted, pushed, or deployed (`origin/X2` remains at Increment 2 `08e97ebb3d`, where neither table existed), so upgrading from any accepted baseline creates the final schema cleanly.
> * Hard boundaries & spec: SPECIFICATION.md accurately documents all changes. Zero files outside allowed Olo paths changed since `X1.1-FINAL`, `olo/executor/` is untouched, and `check_removed.py` and `check_wording.py` both exit `0` with `0` findings.

## Technical Neon, on `72f004ccd1` (as supplied)

The architectural and technical reviews of `72f004ccd1` were supplied together. The technical review carries no title; it begins at its own verdict. In both, only the layout is changed: headings are in bold, and the finding table is set as a table.

> **Verdict: PASS**
>
> - Audited code candidate: 72f004ccd14110e293452c1f13601352cf2aa980
> - Documentation head: 092cdd9604a60c0cc659f99f98e858904c390818 — confirmed docs-only (git diff --stat 72f004ccd1..092cdd9604 modifies only VERIFICATION_STAGE2_INC3_REMEDIATION_72f004ccd1.md, +73 lines).
> - Baseline: 72ab98fd02547d7bc3aa42116b186833ed2831d8
> - Repository boundary: No Hermes core changes since c24a7c713c, olo/executor/ untouched, zero live/paid calls, all frozen refs and origin/X2 (08e97ebb3d) unchanged.
>
> All established blockers (B1–B3) and notes (N1–N4) reproduce on 72ab98fd02 and are cleanly resolved on 72f004ccd1. No blocking defects remain.
>
> **1. Defect Disposition & Independent Verification**
>
> | Finding | Baseline 72ab98fd02 | Candidate 72f004ccd1 | Code Reference |
> |---|---|---|---|
> | B1 — request_options limit/tool bypass & mutability | Accepted max_completion_tokens, max_output_tokens, tools, tool_choice, functions, function_call, parallel_tool_calls, web_search_options, store, service_tier, bad temperature; options remained mutable post-init and unchecked on wire. | Resolved. Replaced denylist with strict OPTIONS allowlist (frequency_penalty, presence_penalty, reasoning_effort, seed, stop, temperature, thinking, top_p) with per-option validators (_thinking restricts keys to {"type"} only). Options are deep-frozen (MappingProxyType/`tuple`), re-checked in _body(), _OWN fields (model, messages, max_tokens, response_format) are written last, and unknown wire keys are rejected before admission. | generative.py, generative.py |
> | B2 — Budget accounting across timeouts, retries, interruptions & Jev attempts | Timed-out attempts recorded at $0; retries checked once per call and counted as 1 call; Jev attempts unbounded; interrupted calls left zero record; connection-refused charged a call. | Resolved. Every attempt is atomically admitted via single-statement INSERT ... SELECT ... WHERE (SELECT COALESCE(SUM(...), 0) ...) + ? <= ? at worst case before sending, then settled in a second append-only row (admission INTEGER UNIQUE). Retries check remaining budget per attempt (OverBudget stops before sending); not_sent refunds; no_reply/`temporary`/unsettled interruptions keep worst case; JevConfig.attempts capped at MAX_ATTEMPTS (5). | usage.py, usage.py, transport.py, jev.py |
> | B3 — Blank-reason triage dismissal (I3) | reason="", " ", "\n\t" and forged blank-reason dismissals decided the signal. | Resolved. REASON = text(500, required=True) in triage.py, enforced in evidence.conclusive() and passes._shared(); blank reasons leave the signal undecided with zero DB writes. | shapes.py, triage.py, evidence.py, passes.py |
> | N1–N2 — Unbounded reads & misleading outcomes | 2 MiB replies read whole; truncated/malformed/wrong-model replies recorded as answered. | Resolved. resp.read(MAX_REPLY_BYTES + 1) caps reads at 1 MiB (malformed, worst case stands); attempts settle distinctly as answered, refused, malformed, truncated, temporary, no_reply, or not_sent (plus unsettled in model_attempts). | transport.py, transport.py, generative.py, jev.py |
> | N3 — Business-side promise & evidence completeness | Business-side messages could be decided with promise=None; per-candidate same-matter conclusions omitted; decision_evidence could not distinguish no_work vs informed. | Resolved. (answer.promise is not None) != business enforced; decision_evidence.decision distinguishes no_work vs informed; per-candidate same conclusions recorded and verified via conclusive(). | passes.py, evidence.py, deciders.py |
> | N4 — Windows key-file test | Failed on Windows at chmod(0o640). | Resolved. POSIX mode/symlink assertions split under platforms("posix"); bare/named key checks run on all platforms; read_key POSIX enforcement unchanged. | test_x2_models.py |
>
> **2. Independently Executed Evidence**
>
> **Suite & Build Checks (isolated scratch checkout, loopback only)**
>
> - Baseline reproduction (72ab98fd02 with test_x2_inc3_remediation.py): 38 failed, 3 passed in 19.02s (confirming every reported defect fails on baseline; the 3 passing are the pre-existing stream/`n`/wire-format controls).
> - Candidate regression suites (092cdd9604): pytest tests/olo/test_x2_models.py tests/olo/test_x2_inc3_remediation.py tests/olo/test_x2_model_discovery.py tests/olo/test_x2_dismissal_gate.py tests/olo/test_x2_discovery.py tests/olo/test_x2_discovery_remediation.py tests/olo/test_x2_discovery_hardening.py tests/olo/test_build_checks.py → 279 passed, 1 skipped (111.75s; the 1 skip is the POSIX-only key-file mode/symlink test on Windows).
> - Committed-tree checks: scripts/olo/check_removed.py → 0 findings; scripts/olo/check_wording.py → 0 findings; core diff vs c24a7c713c → 0 files outside allowed Olo paths.
>
> **Adversarial Loopback Script (repro_x2_inc3_remediation.py)**
>
> - Concurrent budget reservations:
>   - 16 threads (separate connect(db) connections, barrier-synchronized) racing Ledger.admit() against calls=3: exactly 3 admitted, 13 OverBudget, 0 errors, spent.calls == 3.
>   - 10 threads racing GenerativeClient.complete() over loopback (0.35s server delay so all overlap before any settlement) against budget_usd_per_day=0.025 (worst case ~$0.012 each): exactly 2 admitted and sent, 8 OverBudget, 0 errors, len(server.seen) == 2.
>   - 6 separate Python processes racing Ledger.admit() against calls=2: exactly 2 OK, 4 OVER, 0 errors, spent.calls == 2.
> - Interrupted calls, restarts, midnight & immutability:
>   - BaseException raised mid-`getresponse` leaves an unsettled admission (estimated=1, full worst-case charge); after closing the connection and opening a fresh connect(db) + new GenerativeClient ("restart"), the next call is blocked with OverBudget.
>   - Midnight crossing (2026-12-18T23:59:59+00:00 → 2026-12-19T00:00:02+00:00) keeps settlement in 2026-12-18 (day19 spend = $0.00).
>   - Double-settling the same Ticket fails with UNIQUE constraint failed: model_usage.admission.
>   - UPDATE and DELETE on model_usage both fail with model_usage is append-only.
> - Invalid usage reports:
>   - Missing usage, usage=null, {}, negative prompt_tokens/`completion_tokens`, floats, booleans (True/`False`), strings, and single-key usage are all rejected; worst-case reservation stands (estimated=1).
>   - HTTP 429 and 503 responses carrying spoofed usage: {"prompt_tokens": 0, "completion_tokens": 0} are ignored and settled as temporary at worst case (estimated=1).
>   - Usage exceeding worst case (5000/5000) is honored (estimated=0) so subsequent budget checks see the higher spend.
> - Config allowlist, deep mutation & Retry-After:
>   - Post-construction mutation of the caller's original request_options, nested thinking dict, and stop list does not affect cfg.request_options.
>   - All 16 adversarial request_options payloads (including thinking: {"type": "enabled", "budget_tokens": 50000}, temperature: NaN/inf/True, extra_body, max_tokens, response_format) rejected with ValueError.
>   - Retry-After values (nan, inf, -inf, -10, non-numeric, 999999) all stay bounded in [1.0, 30.0].
>
> **3. Non-Blocking Hardening Notes & Verification Limitations**
>
> 1. Zero-token usage on HTTP 200 replies (generative.py, jev.py): _usage() accepts v >= 0, so a buggy OpenAI-compatible proxy that returns usage: {"prompt_tokens": 0, "completion_tokens": 0} on an HTTP 200 answered/`truncated`/`malformed` reply settles GenerativeClient to $0.00 (estimated=0), which would not consume budget_usd_per_day (and on JevClient sets input_tokens=0, though calls=1 still applies). Worth hardening later to require prompt_tokens > 0 on HTTP 200 generative replies (and completion_tokens > 0 on answered/`truncated`), while keeping completion_tokens == 0 valid for content_filter/refusals.
> 2. Oversized integer token counts (>= 2\*\*63): A server reporting prompt_tokens: 10\*\*20 or 10\*\*400 triggers OverflowError during settle()/`_cost()` rather than falling back to worst-case settlement. It fails closed on budget (the admission remains unsettled at worst case), and on Jev would bypass _jev's ModelError fallback into passes._ask (undecided). Trivial future hardening: cap accepted token integers at SQLite's signed 64-bit limit.
> 3. Forged judge omitting same conclusions (passes.py): _same_matter() validates every recorded same conclusion in evidence.same_matter(), but does not require a forged judge supplying PassEvidence to include a conclusion for every shown candidate (ModelJudge always emits one per shown candidate; only custom Judge doubles can omit them).
> 4. Verification limitations: Executed on Windows against loopback test servers only. POSIX key-file mode/symlink checks (read_key) were verified by code inspection (skipped on Windows) and not re-executed on Linux here; no live or paid provider endpoints were called (reasoning-token billing beyond max_tokens remains documented in SPECIFICATION.md for live verification).
