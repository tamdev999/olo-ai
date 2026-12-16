# X2 Stage 1: derived-memory recovery corrections — verification of 69cbbd62ff

**Result: the four required scenarios pass, and each fails on `4952155f02`. The full suite, the three stub probes and the committed-tree checks pass on the candidate.**

- **Candidate:** `69cbbd62ffc5e54a0c83dfff178284c321b8a5bb`, Fable's disposition on `4952155f02`.
- **Date:** 2026-12-16 (UTC). No model spend.

The earlier evidence (`HINDSIGHT_DERIVED_REAL.md` and its JSON, for `66e13954e8` and `5810371970`) is unchanged. This record adds the runs on the corrected commit.

## The corrections

| Correction | Change |
|---|---|
| 1. Superseded documents | `_obsolete_signal_document` also holds for a `sig:` document, or a participant's `sigfor:` copy, whose signal's commitment outcome is recorded as superseded. The existing retirement and invalidation path then retires it, clears its scope and restores learned memory. A document merely not projected at present is kept: content unreadable for now, or a commitment not yet settled. It withholds its scope, and the stage names it for health (`learned_withheld_documents`, a degraded projection count) |
| 2. Uncited observations | A successful read that finds observations left in a counterparty's scope, none citing anything, owes the whole bank's invalidation. The debt is recorded with its reason before the bank-wide clear, which a later pass sends under the whole bank's conditions. A failed request, or citations left after the last round, is retried as before |
| 3. Queued retirements | Any row in `hindsight_pending_retirements` blocks the clear and learned recall for its scope. A document with no outbox row counts as the whole bank |

Section 5 is amended with Fable's text. In section 11 the limitation is narrowed and its "needs a decision" wording removed, and a register entry is added. The projection comment that said signal documents are never retired is corrected.

## Required scenarios (deterministic; `tests/olo/test_x2_derived_invalidation.py`)

| Scenario | Test | On `4952155f02` |
|---|---|---|
| A superseded `sig:` document is retired, its scope cleared and learned memory restored | `test_a_superseded_signal_document_is_retired_and_its_scope_restored` | fails: not retired |
| The same for `sigfor:` copies | `test_superseded_participant_copies_are_retired` | fails: not retired |
| The same for a pre-upgrade row with no scope: while it is not current, every counterparty's learned memory is withheld; once it is retired, the whole bank is cleared | `test_a_superseded_row_from_before_the_upgrade_withholds_and_clears_the_whole_bank` | fails: not retired, no clear |
| Unreadable content: not retired, scope withheld, named by health (`olo.health.assess`) | `test_a_document_with_unreadable_content_is_kept_withheld_and_named_by_health` | fails: not named |
| An uncited observation escalates to a whole-bank debt, recorded before the clear (the whole bank withheld meanwhile), then clears and discharges | `test_uncited_observations_escalate_to_a_whole_bank_debt_then_clear` | fails: no escalation |
| A failed read, or citations left, does not escalate | `test_a_failed_read_or_citations_left_do_not_escalate` | passes (unchanged behaviour) |
| An untracked business document whose deletion fails: no clear, no discharge, no consolidation and no learned recall until the deletion succeeds; then all of them | `test_an_untracked_business_document_whose_deletion_fails_holds_everything_back` | fails: cleared while the document stays |

## Regression checks on the candidate

| Check | Result |
|---|---|
| Full Olo Linux suite, from a git checkout, 6 workers | 2,713 passed, 0 failed, 2 skipped; no file needed a retry |
| Committed-tree build checks | `check_removed` 0, `check_wording` 0, `test_build_checks.py` 35 passed; nothing untracked |
| `scripts/check --commit` against `e2393c1625` | footguns 40 = 40, shebangs 9 = 9, no-tmp 36 = 36, ruff 469 = 469, health 242 blocking (243 at `e2393c1625`). blob-size and lazy-deps fail identically on both, from pre-existing files |
| Hermes core boundary (`check_core_diff.sh 69cbbd62ff`) | OK |
| Derived probe, items 1 to 11 | 16 PASS, 4 preconditions DEMONSTRATED, no FAIL. Item 9: the server failed the stalled consolidation and the stalled refresh at 40.2 s each. No cancellation sent: [`hindsight_derived_stub_69cbbd62ff.json`](hindsight_derived_stub_69cbbd62ff.json) |
| Asynchronous probe | 22 of 22 without FAIL; D demonstrated; assumptions as before. Its cancellations are the retains its scenarios cancel on timeout: [`hindsight_async_stub_69cbbd62ff.json`](hindsight_async_stub_69cbbd62ff.json) |
| Isolation probe, stub model | 12 of 12 PASS, upgrade rehearsal included: [`hindsight_isolation_stub_69cbbd62ff.json`](hindsight_isolation_stub_69cbbd62ff.json) |

All three evidence files were scanned for credentials: none found. The only address is the synthetic `owner@biz.example`. No listener was left on ports 18931 to 18933.

Item 12 remains prepared, not run. It is to run on this commit after independent re-verification, at the 0.50 USD stop line.
