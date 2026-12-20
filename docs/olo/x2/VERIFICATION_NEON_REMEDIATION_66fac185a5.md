# X2 remediation of both Neon reviews of 57da28c2b0: verification of 66fac185a5

**Result:** every finding of both Neon reports (B1, M1/NB3, N1, purge provenance, NB1, NB2, NB4) was reproduced on the remediation baseline `bfeecedddd` and is corrected. A16's identical basis is restored in full, and W5's stale check covers the same: everything each request showed. The full Linux suite, the architectural checks and the three Hindsight stub probes pass on the candidate.

- **Candidate:** `66fac185a5f1314a61a96e09fd2ab9c3a46aac57` on X2, local, one commit on `bfeecedddde7bf16a52855a047110f1033ef309d`.
- **Date:** 2026-12-20 (UTC).
- **Spend and publication:** no live or paid model call, no production change, no real mailbox. Model answers came from typed doubles, loopback endpoints and the probes' stub. Nothing was pushed or tagged.
- **Scope:** no scheduled integration (nothing schedules `tend`, discovery, the writer or the clock); no preparation or executor change; `olo/executor/` unchanged.

## Findings, reproduction and correction

Tests are in `tests/olo/test_x2_neon_remediation.py`, named without their `test_` prefix. On `bfeecedddd` the file ran 17 failed, 2 passed. The two that passed are controls: a disagreement recorded after the due time is not late, and a purge through the owner's command is never fetched back. Each failure is the defect reported (log SHA-256 `51e1248e6b0c5e51563c7e8268a900e6e813fa70673e25134ca918155dbe99ea`). On the candidate all 19 pass.

| Finding | Reproduced on `bfeecedddd` | Correction | Tests |
|---|---|---|---|
| **B1**: a kept answer was reused after an earlier thread message was read in full | Jev was asked once; its "no work" on the thread as metadata was reused, and the message dismissed | Each view's restriction is now the whole context it is shown, rendered with no distance from now. That covers the signal and each earlier thread message as now read, with the evidence (`olo.canonical.basis`) each is read from, plus the business's and counterparty's facts, candidates, records, commitments and gap facts. `Asked.digest` is built from it (`olo/discovery/candidates.py`) | `b1_an_earlier_message_read_in_full_is_asked_about_again` |
| B1: owner-stated facts were absent from the basis | One shared triage request where two were due, for a business-wide fact and for one scoped to the single party; Alice's own pass was reused after a fact was stated for her | The same | `b1_an_owner_fact_stated_since_is_asked_about_again[False/True]`, `b1_a_participant_pass_is_asked_again_once_their_facts_change` |
| B1 / W5: the context changed during a model call | The judgement was written (`decided`) after the parent's content arrived, and after an owner fact was stated, during the call. The parent's gap stayed, arrived but not yet decided, so nothing else showed the change | `_still` compares the same full restriction, so the result is `stale` and the retry is asked on the new context | `w5_an_earlier_message_read_in_full_while_judging_voids_the_judgement`, `w5_an_owner_fact_stated_while_judging_voids_the_judgement` |
| A16: selection re-read the database after the passes | The selection request showed a fact stated after the passes were gathered, and the decision was written | Selection is shown the view gathered with the passes (`Gathering.chooser`, `with_candidates`); the change makes the judgement stale | `a16_the_selection_request_is_the_one_its_basis_names` |
| **M1 / NB3**: `late` missed C20 withholding | `late=False` both with a replay owed only after the due time and with no replay at all | `_late` also counts each by-rule invalidation as a withholding. It runs from the first change to the message's records (a record stored, or its identity or addresses settled anew) after the last run that wrote the assertion, which was then supported (C20.6), until the run that took it back (`olo/memory/business_commitments.py`) | `m1_withheld_by_an_invalidation_with_no_replay[7-True]` (control `[9-False]`), `m1_withheld_while_the_replay_it_caused_was_not_yet_owed` |
| **N1**: invalid instants were accepted | `approve_policy`, `declare_lost` and `declare_restored` accepted `NOT-A-DATE`, an instant without an offset, and `""` | Each refuses an instant without its offset (`checked_instant`), writing nothing | `n1_a_policy_or_a_declaration_with_no_valid_instant_is_refused[…]` |
| **Purge provenance**: a missing row was taken for an owner purge | A blob row deleted with no purge recorded ended the wait as "purged by the owner" and was never asked for. So was one stored after the last purge | `purged` requires a `content.purged` audit event for the source, written by either purge command, at or after the content record was stored. A copy lost otherwise waits, is asked for again and is put back. A recorded purge is never fetched back (`olo/waits/missing.py`) | `a_copy_lost_without_a_recorded_purge_is_asked_for_again`, `a_copy_lost_after_the_last_purge_is_not_taken_for_it`, `content_purged_through_the_owners_command_is_never_fetched_back`, and the existing `content_the_owner_purged_is_never_fetched_back` |
| **NB1**: escalation listed a purged gap | `['promisee', 'content']` escalated where only the promisee wait had ended unresolved | `escalated` keys each wait by signal, what is missing and subject, and lists only gaps whose own wait ended (`olo/waits/health.py`) | `nb1_a_purged_copy_beside_an_unresolved_promisee_is_not_escalated` |
| **NB2**: a sole Bcc recipient's promisee gap was dropped | No gap for the sole Bcc recipient despite a waiting promisee wait | `involved` for a promisee is whom a commitment can be made to: those visible on the message, else its sole Bcc recipient (`olo/waits/missing.py`) | `nb2_a_sole_bcc_recipients_unsettled_promisee_is_their_gap` |
| **NB4**: an empty triage record in the shared evidence | The shared record held `TriageEvidence(same_matter=[])` for a pass whose candidates Jev had settled | `common` keeps triage's part only where triage judged a candidate (`olo/discovery/evidence.py`) | `nb4_a_pass_whose_candidates_jev_settled_leaves_no_triage_in_the_shared_record` |

## Specification

- **A16 (section 6, "A validated answer is used again"):** the narrowed wording "as the stale check covers it" is replaced by the full identical basis: everything the request showed, apart from the hour. The stale check covers exactly the same, and selection is shown the view gathered with the passes.
- **Section 6, also amended:** approvals and declarations carry a valid instant. Escalation is by each wait's own end. A promisee gap attaches to a sole Bcc recipient. A pass told of a gap appears in the shared record only as one told of none would. The clock's `late` covers withholding under C20.
- **Section 11:** the purge choice now states how a purge is known. The verification table gains this remediation, and the amendments register gains a row.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite, from a checkout of `66fac185a5`, 6 workers | 168 files, 3,257 passed, 0 failed, 2 skipped, 444.6 s; log SHA-256 `1b67f306751d788cc05fc4452b1d12015e7aa0ba4f90eedb3af5722c07947fe4`. One file, `test_draft_conflicts.py`, failed once and passed on the runner's retry (below) |
| `check_removed`, `check_wording`, `test_build_checks` on the committed tree | 0, 0, 35 passed |
| ruff, code-health ratchet on the change | Clean; 0 blocking, 0 advisory on the 10 changed files |
| `scripts/check` | Exit 1 with the same seven failing checks and the same 242 blocking health findings as `57da28c2b0`, none in a changed file |
| Core boundary | Only `olo/`, `tests/olo/`, `docs/olo/` changed; `olo/executor/` unchanged |
| Hindsight isolation stub probe | 15/15 PASS, `11_gap` included (`hindsight_isolation_stub_66fac185a5.json`) |
| Hindsight asynchronous stub probe | 22/22 without FAIL (`hindsight_async_stub_66fac185a5.json`) |
| Hindsight derived stub probe | First run 19/20: check 6 failed (`consolidations_before == consolidations_after == 15`, retries exhausted). Two further runs 20/20 each; the second run's results are committed (`hindsight_derived_stub_66fac185a5.json`) |

**The two intermittent results.** Neither touches what changed: the probes and `olo/projection.py` use only `current_commitment` and `RETRACTED` from the changed modules, and no draft or executor code changed.

- **Draft conflicts:** `test_draft_conflicts.py::test_a_request_accepted_before_the_check_is_stopped_at_approval_and_execution` returned `approval_pending` where `draft_exists` was expected, once. It passed on the retry, in the working-tree run, and in 15 consecutive isolated runs.
- **Derived check 6:** it depends on the server's consolidation timing.

Both are recorded as flaky, not fixed here: neither is in this remediation's scope.

## Readings, for Fable's confirmation

1. **A thread message's evidence is part of the basis**, not only its rendered text: a message read from a new representation is a new basis even where it renders the same.
2. **Counterparty facts include first and last interaction:** the request shows them, so a later message from that party also voids a kept answer and makes a running judgement stale. This follows from "everything the request showed". In a very busy thread it can cost extra calls.
3. **When a C20 withholding began** cannot be read from the records directly, since addresses keep no history. It is taken as the first change to the message's records after the last run that wrote the assertion. That run was supported, so the withholding can have begun no earlier. Where several changes followed, this is the earliest, so the flag errs toward late. With no recorded change it counts from that run.
4. **A purge is known per source and time**, as both purge commands record it. Content stored at the same instant as a purge is taken as purged: intentionally purged content is never retrieved.
5. **Jev's same-matter probabilities in a gapped party's pass** are still given the party's gaps (A12) and are recorded in the shared evidence for a party who also has their own candidates, as both reviews accepted. They name nothing, but strictly they are not the probabilities a pass told of no gap would have produced.

## Obligations carried forward

- Increment 6: actual clock firing, with cases 74–79 and the firing portion of case 90 verified by firing; a scheduled run calling `olo.waits.tend` before discovery; `settle_owed` and `settle_by_rule` scheduled.
- Owner commands to approve a boundary and a retry policy and to declare a source lost or back, before any source is activated.
- A live check of `olo-promise-match/2` and `olo-triage-participant-gap/1`; the labelled evaluation.
- Insufficient context never justifies speculative action, carried into X3 preparation and X4 execution.
- The two intermittent results above, for whoever owns those areas.
