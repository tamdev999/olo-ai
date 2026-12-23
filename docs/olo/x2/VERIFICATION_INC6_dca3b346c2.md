# X2 Stage 2, increment 6: verification of the closing commit dca3b346c2

**Result:** A56.1 is built, and cases 307 and 308 are each shown by a test. Two full Linux suites on the exact commit, retries disabled, have no failure.

- **Closing candidate:** `dca3b346c2d038f5f6fc6cb6fb32536fb81e5e58` on X2, local: one commit on `be406b51cc`, whose code is that of `057b9a2ecf`.
- **Mandate:** Fable's closing disposition on `057b9a2ecf`, and nothing else: A56.1; cases 307 and 308; the wording of case 304, choice 3 and A57.7.3; the record of the disposition.
- **Date:** 2026-12-23.
- **Limits kept:** no production access, no paid or live model call, no key file read, no real mailbox, no external write. No Hermes core or executor change; `olo/projection.py` unchanged. Nothing pushed or tagged. No further work begun.
- **Status:** Fable accepted the increment subject to this commit. The acceptance attaches to it once Neon has confirmed the change alone.

## What changed

**A56.1.** A pass that left retries at their share of its time was recorded as `succeeded`. It is `partial` now, still exits 0, and the job's message and `hermes olo status` name the limit.

| File | Change |
|---|---|
| `olo/work/run.py` | Records whether retries were left at their share of the time (`retries_cut`). One table holds what is said of each limit within a pass; the status, the job's message and the health record read it |
| `olo/work/turns.py` | Two read-only answers about what is left: whether a retry is, and whether the day's ceiling holds something. Whose turn it is was not touched |
| `olo/work/report.py` | Health says the limits from the same table |
| `tests/olo/test_x2_schedule.py`, `tests/olo/test_x2_turns.py` | Cases 307 and 308, and what each limit says |
| `docs/olo/SPECIFICATION.md`, `docs/olo/README.md` | The amendments, the disposition and what is carried forward; what the operator sees |

What is attempted, and in what order, is as at `057b9a2ecf`: `Turns.next`, the shares, the ceilings and the attempts' records are unchanged. No test of `057b9a2ecf` was changed, except case 249, which now also states the status and what health says.

## Cases

| Case | Shown by |
|---|---|
| 307, eight retries and time for two: partial, exit 0, and the job's message, the health record and `hermes olo status` each say that retries were left at their share of the pass's time | `test_x2_schedule.py::test_307_retries_left_at_their_share_of_the_time_make_the_pass_partial[8-partial]` |
| 307, every retry asked within the share: not partial | The same, `[2-succeeded]` |
| 308, past the ceiling, the service down, a turn due and never-failed work waiting: one failed piece, the least recently attempted, then the never-failed one, and no other failed piece. Where no turn is due, the never-failed work is the test | `test_x2_turns.py::test_308_a_turn_due_past_the_ceiling_asks_one_failed_piece_then_what_never_failed` |
| 304, both readings | `test_x2_turns.py::test_304_the_answerable_one_is_not_kept_waiting`, unchanged |

Case 308 is what `057b9a2ecf` already did; only its description was wrong.

## What health says where more than one limit applies

A56.1 does not say, so this is stated for Neon and Fable to see:

- **Each limit that holds work back now is named.** Where the time ran out after retries had used their share, or while the day's ceiling held some, both are said. Before, only the time was.
- **Past the day's ceiling for repeats, that is named and not the retries' share of the time,** since the next pass that day will not ask them either. Its message says when the work is asked again, rather than "the next pass".
- **Once the day's budget is spent, that is named and not the retries' share.**
- **Retrieval stopped at its share** already made the pass partial, but health did not say so in words. It does now.

## Checks

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries disabled: first run | 186 files, 3,924 passed, 0 failed, 2 skipped, 425.8 s; log SHA-256 `ec9261293d9fbb20736917bcebb01710a051d809fb1d28b48211cbb8ef118716` |
| The same, second run | 186 files, 3,924 passed, 0 failed, 2 skipped, 430.0 s; log SHA-256 `6e5ff67346068e0a28b5c5e8b975e86011c55f2f283471e2754c59487e4eefb4` |
| Guards broken one at a time | 86, twelve of them new for this change; all are caught |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| Hermes core diff | OK: no core changes since `f65af53f28` |
| `scripts/check` | Exit 1, with the same 7 failing checks and 242 blocking findings as `057b9a2ecf`; its output differs only in a duration |
| Changed files | Code health 0 blocking, 0 advisory |
| Secret and personal-data scan of the unpublished commits, by pattern | Nothing found |

The three Hindsight stub probes were not run again. They were not asked for, and nothing they exercise changed; their verdicts on `057b9a2ecf` stand in `VERIFICATION_INC6_057b9a2ecf.md`.

## Failures

- **None on the closing candidate,** in either run. The known intermittent named below did not fail; its cause remains.
- **Before the commit,** four tests failed because this change's own test helper hid another of the same name. The helper was removed. One guard (the retries' share is not named where the time ran out before it was used) had no test, and one was added.

## Corrections to the record of `057b9a2ecf`

That record is left as it was written. Two of its sentences are replaced by this one:

- **Choice 3, second sentence.** Where a turn of failed work is due when the pass begins, the least recently attempted failed piece is asked first and is the test, and never-failed work of the kind is asked after it. Where no turn is due, never-failed work is the test. Either way the kind's other unattributed pieces wait for a usable answer.
- **Its first limitation.** Past the ceiling, one attempt of each kind in a pass is the bound for work that failed before. Where new mail is waiting an outage costs up to three of each kind.

## Accepted with the increment, and carried forward

Fable's disposition is recorded in the specification, section 11.

- **Accepted limitations:** a long outage can use up the day's budget; one-attempt passes never attribute an unanswerable piece; a failing piece alone in its kind fails the job; an outage that begins during a pass; activating a mailbox with history; one message no model can judge; new mail waits behind a running pass and memory lags one pass; every model in the evidence is a stand-in.
- **Before unattended production, and at the next change to that file:** the clock comparison in `olo/projection.py`, with case 306. Until then `test_hindsight_recovery.py::test_a_restarted_server_loses_in_flight_work_that_is_then_resubmitted` is a known intermittent failure with this cause.
- **Earlier single failures, still unexplained:** `test_gmail_draft_writer.py::test_killed_between_the_remote_draft_and_its_record_it_is_recovered_at_start`, `test_s5_cron_e2e.py`, `test_draft_conflicts.py`, derived check 6 and isolation phase 7.
- **Not X2's:** the owner's restoration of a purged message; G1–G10; X3's launch of turns and ceiling on attempts; provider records' due times (A55); X4's executor work.

## What X2 still needs

| Obligation | Waits for |
|---|---|
| Confirmation that this change is confined to the pass's status and report, its tests and the documents; cases 307 and 308 | Neon |
| Miss and false-work rates for each decider; quality of extraction, matching and the gap-aware prompts | Labelled material |
| Jev's calibration and an approved threshold set; audit sampling of dismissals | Labelled material; the owner's approval |
| Thread periods for each source | The product owner |
| How long new mail may wait; the daily budget and the interval between passes | The product owner, before unattended production |
| The X2 exit checkpoint | The independent auditor |
| Acceptance of X2 | The product owner |
