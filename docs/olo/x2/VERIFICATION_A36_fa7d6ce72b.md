# X2 A36: verification of fa7d6ce72b

**Result:** A36 is built. An owed memory refresh is settled by the confirmed completion of an operation requested after it was recorded, in the order of Olo's own records, and no longer by comparing times. The asynchronous probe passes 22 of 22 with the clock stepping back at the point that failed before, and the same probe fails there on the previous candidate. The full Linux suite and the other two probes pass on the exact commit. Fable's corrections to A34 and A10 and the other confirmed choices are in the specification, and cases 171–180 are demonstrated, with the clock's actual firing in case 178 left to Increment 6.

- **Candidate:** `fa7d6ce72b1ea483466e49656068d1245413da1b` on X2, local, two commits on the evidence head `6d9bea7aa8`. It replaces `e6e7858122`.
  - `926631f073` is A36: the code, its tests and the specification.
  - `fa7d6ce72b` corrects how two probes check that an operation is overdue. No Olo code changes in it.
- **Date:** 2026-12-22.
- **Spend and publication:** no paid or live model call, no real mailbox, no production access. Nothing was pushed or tagged. Nothing of Increment 6, and nothing of G1–G10.
- **Status:** not yet reviewed by Neon.

## What changed

| Part | Where |
|---|---|
| What an owed refresh asks for and what settles it. Moved out of `olo/projection.py`, which falls from 2,057 lines to 1,822 | `olo/hindsight/refresh.py` (new) |
| Asking for a refresh of named models only; the comparison of times removed | `olo/memory/mental_models.py` |
| One new column, `hindsight_operations.listed_before`, and a one-time step at the upgrade | `olo/hindsight/refresh.py`, `olo/store.py` |
| A36; A34 and A10 corrected; the other confirmed choices; what Increment 6 and the restoration owe | `docs/olo/SPECIFICATION.md`, sections 5, 6 and 11; `docs/olo/README.md` |
| Check 6d makes the clock step back 30 s between the request and the refresh, in every run | `scripts/olo/x2/hindsight_async_probe.py` |

**How the order is known.**

1. *Recorded, then requested.* Recording a requirement forgets the operations named against the earlier one, in the same transaction. Those named are therefore always newer than it.
2. *Requested, then started.* Hindsight 1.2.1 never says in its reply that it folded a request into an operation it had. So Olo lists the server's refreshes before it asks. One not on that list is new. For one that is on it, Olo asks its status after the request, and it counts only if it is still waiting to start.
3. *Confirmed complete.* From the server's own status for that operation.

**A second use of the clock, found and corrected with it.** When the reply to a request was lost, Olo looked for its operation by creation time. After a clock step it could have taken an older one and settled the requirement with it. It now takes only the one operation that the server did not list before the request.

## For Fable

Each is built as described and recorded in section 11 of the specification.

1. **Case 174 and a refresh that is still running.** The timeout asks again only where no operation was found for the request. One the server still reports running is not joined by another, however late: ruling A2 stands, since the older could overwrite the newer. It is reported overdue, and Olo asks again once it has ended without completing.
2. **Two new operations after a lost reply.** The server may have begun one of its own at the same moment. Which was Olo's cannot be told, so neither is taken, and Olo asks again after the timeout. With exactly one, it is taken as Olo's. It began after the requirement was recorded in either case.
3. **The upgrade asks once more.** An earlier build did not record whether the operation it named had already started. A refresh owed at the upgrade is therefore requested again: at most two model calls for each business.
4. **Two earlier tests changed, by the ruling.** `test_a_refresh_is_not_settled_by_deleting_the_document` expected a completed refresh to stay owed when the model reported an earlier time, and `test_refresh_times_compare_as_instants_not_text` tested the comparison itself. Both now expect A36. A third, on lost replies, now shows the server's older operation before the request, as the server would.
5. **Where Olo still compares clocks around Hindsight.** Read from the code, not reproduced, and not changed. For your decision.
   - **Whether a restart followed a cancellation** (`restart_evidence` in `olo/hindsight_service.py`). This one errs in the unsafe direction: if the clock stepped back just after a restart, a cancellation made within that second would look older than the restart, and its operation would be taken as ended while it may still write. It needs a cancellation within about a second of a restart.
   - How many consolidations were tried since the last clear (`olo/projection.py`). A step back could allow one more.
   - Whether an unconfirmed server copy is the latest submission (`olo/hindsight_reconcile.py`). It is only counted in a report.
   - Timeouts, which A36 allows.

## The probe failure, reproduced and corrected

The asynchronous probe's check 6d failed twice on `e6e7858122`, each time at a step back of this machine's clock. The check now makes that step itself: the run that requests the refresh reads a clock 30 s ahead, and later runs read the ordinary one. It passes only if the refresh was in fact written before its request by the clock.

| The new probe on | 6d | Seen |
|---|---|---|
| `e6e7858122`, the previous candidate | **Failed**: 19 of 22 | Requested at 06:23:58.05 by the clock, both models written at 06:23:28.75 and 06:23:28.96; never settled in 180 s. M2 and M3 failed after it, since the refresh stayed owed |
| `926631f073` | Passed: 22 of 22 | |
| `fa7d6ce72b`, this candidate | Passed: 22 of 22 | Requested at 07:22:35.57 by the clock, both models written at 07:22:06.41 and 07:22:06.43; settled |

This machine's clock also stepped back by itself about every 31 s through all of these runs, by 0.7 to 1.2 s; 17 steps during the probes of record.

**The first run of the derived-memory probe failed one check, 19 of 20,** on `926631f073`. Check 9b was not told that a refresh was overdue. That run used a timeout of 0, less than a second after the request, and the clock stepped back between them. The output shows it: with a timeout of 0 Olo answers "requested" and not "waiting" only when the run comes before the request by the clock. Reproduced without a server, half a second either side: the same on `e6e7858122` and `926631f073`. A timeout only decides when to ask again, so Olo is right and was not changed. The four probe runs that must be past a timeout now read a clock 30 s ahead (9a, 9b, C1, M2), and the whole record was run again on the new commit.

## Cases

All in `tests/olo/test_x2_a36.py`, named without `test_`. The server double lists, folds and orders refreshes as Hindsight 1.2.1's source does.

| Case | Test | What it shows |
|---|---|---|
| 171 | `171_completion_settles_whatever_the_clock_did` | Clock steady, and back 0.05 s, 0.7 s and an hour: settled at the next run, nothing asked twice |
| 172 | `172_an_operation_requested_before_the_deletion_settles_nothing` | Also where the clock makes that request look later than the deletion |
| 173 | `173_a_request_folded_into_one_already_started_settles_nothing`, `173_one_folded_into_a_refresh_still_waiting_to_start_settles_it` | Running, ended, put back in the queue, or its status unreadable: that model alone is asked for again |
| 174 | `174_with_no_confirmation_it_is_asked_again_after_the_timeout`, `174_one_still_running_past_the_timeout_is_joined_by_no_other` | Owed throughout |
| Lost replies | `a_lost_reply_is_…` (five tests), `an_earlier_builds_lost_reply_is_matched_to_nothing` | Never an older operation, another request's, or one of two; found although the server's clock stepped back and lists it below older ones |
| Around them | `nothing_is_requested_while_…`, `no_refresh_is_requested_before_…`, `only_the_model_whose_refresh_failed_…`, `an_operation_the_server_does_not_name_…`, `an_earlier_builds_request_…` | |
| 175, 176 | `175_176_the_shared_pass_of_a_message_to_one_party_is_that_partys` | With no list: withheld for one party, readable for two. Shown on a statement and on a reason alone |
| 177 | `177_the_replay_of_a_purged_message_is_closed_and_covers_no_one` | The record names the purge, covers no one and asserts nothing; assertions, versions and coverage unchanged; no model asked; the counterparty settled; the gap stands |
| 178 | `178_its_counterpartys_due_commitment_is_eligible_to_fire` | **Eligibility only.** That the clock fires is Increment 6's, and is recorded there |
| 179 | `179_text_with_no_order_against_a_purge_is_withheld` | Both halves, and one restatement owed |
| 180 | `180_the_owners_typed_reason_is_read_and_the_proposal_is_not` | In the memory document and in the record opened by handle |

**On the previous candidate's code:** 27 failed, 22 passed. The 27 are of case 171, 173, the lost replies and the tests around them. The 22 include cases 172 and 174 to 180, which that build already met.

**Mutation.** Thirty-two guards were broken one at a time and 31 were caught. The one that was not is the wait for a retirement held open: the scope that retirement owes holds the refresh back as well, and with both removed a test fails. It dates from X1 and was kept. These ran on the working tree that became `926631f073`.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off | 176 files, 3,579 passed, 0 failed, 2 skipped, 384.7 s; log SHA-256 `3dc80fb4903af3aa342d422a9bdef92391b39c3f9ad3b80b976b57ff309d56e9` |
| Earlier Increment 5 tests, their files unchanged | `test_x2_a22.py` 12, `test_x2_a23_a24.py` 50, `test_x2_purge_order.py` 9, `test_x2_a25.py` 59, `test_x2_a26.py` 40, `test_x2_a29.py` 98, all passed |
| Cases 171 to 180 | `test_x2_a36.py` 49 of 49 |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| `scripts/check` | Exit 1 with the same seven failing checks and 242 blocking findings as `e6e7858122` |
| Hermes core diff | OK: no core changes since `f65af53f28` |
| A database written by the published build, upgraded, killed on the way and restarted (A25) | As at `e6e7858122`: 5 purged copies removed and audited, the 2 new ones kept, and a separate reader that looked 1,955 times given only those two |
| Hindsight isolation stub probe | 15 of 15 PASS (`hindsight_isolation_stub_fa7d6ce72b.json`); log SHA-256 `9a56374440f6e2e605a237758d679b5cf2665e1c0d7bcbd0a98ee04311dc1562` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_fa7d6ce72b.json`); log SHA-256 `099cd2a9cf11f8c82d383386172946a16fd5b30d278ad827854111807770f182` |
| **Hindsight asynchronous stub probe** | **22 of 22 without FAIL** (`hindsight_async_stub_fa7d6ce72b.json`); log SHA-256 `b7e710be56601bb8695eecafd8d5a3855d18adfec44949a3175fe412166509f5` |
| Probe evidence | 0 key-like strings; the only address is the synthetic `owner@biz.example` |
| Changed files | ruff clean; code health 0 blocking, 0 advisory |

Kept beside them: the new probe on the previous candidate (`hindsight_async_stub_e6e7858122_clock_step.json`, log `025d04ebe320969c5427fef51a3c15fc8f985e836c4c75b83bacd72e243cff33`), and the first record on `926631f073`: suite 3,579 passed (log `4b65c3afa5157674696aa01e499610cc00491500150e66f43cd7cf366868fbcc`), asynchronous 22 of 22 (`…_926631f073.json`, log `99bcf60871106bbe2d974a85d4553a23a0a50a25c12a46aec0065a8a7dfd62e4`), isolation 15 of 15 (log `0a8b54fe5d283ab8842f666fe3bc12c6296280eab8dacf08f2dc729b760612c7`), derived 19 of 20 (`…_926631f073.json`, log `cdeab4b4f5ad71e8d8d8291b40a1cde406efbd7506f4f36f868ca07bf3da6791`).

**Intermittent failures.** None in either suite of record; `test_s5_cron_e2e.py` passed 6 of 6 and `test_draft_conflicts.py` 12 of 12. The causes of their earlier failures are still not known, nor that of derived check 6 (`66fac185a5`). The isolation probe's stall in phase 7 (`cecbf7d19d`) also waited on a business refresh, so it may have been the defect corrected here. That was not examined.

## Not built, and owed

- **Increment 6:** the clock's firing in case 178; the scheduled run that writes the restatements a purge left owed.
- **The owner's restoration** (not built): when it is, a message whose replay a purge closed owes one again.
- **A reason a model drafted and the owner accepted** is to follow A29 and A34. Olo records only typed ones today, so there is nothing to withhold yet.
- **Learned memory after a purge:** the product owner's decision. My earlier remark that retiring a purged message's document comes close to option B is an unverified observation, and the specification now says so.
- **G1–G10:** before X3, scoped separately.
