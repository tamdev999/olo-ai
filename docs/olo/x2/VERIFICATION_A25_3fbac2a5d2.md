# X2 A25 and calendar revisions: verification of 3fbac2a5d2

**Result:** Fable's A25 is built, with the exact test for calendar revisions. When this build first starts, and at the start of every worker run, any copy of purged content that an earlier build stored again is removed before anything is fetched, decided or read. Cases 131–139 are demonstrated, and A22–A24's still pass. The full Linux suite, the architectural checks and all three Hindsight stub probes pass on the committed candidate, each at the first run.

- **Candidate:** `3fbac2a5d264765c563d311cfccc6f1ed8e89670` on X2, local. It replaces `776d086e53`. Two commits on the evidence head `adb88b8c2a`:
  - `3ed42cf110` makes the change. **It failed the full suite** (below) and is not a candidate;
  - `3fbac2a5d2` corrects that failure.
- **Date:** 2026-12-22 (UTC).
- **Spend and publication:** no paid or live model call, no real mailbox, no production inspection or change. Nothing was pushed or tagged.
- **Not built, by mandate:** owner-authorised restoration, and any new treatment of derived material.
- **Status:** not yet reviewed by Neon.

## What was wrong at 776d086e53

The new tests were run on `776d086e53`'s code, with only the names they switch A23's check off by adapted to that build: 51 failed, 8 passed (log SHA-256 `8fbabe286a1f34d6026ec661c01023a9830e07821726f0868438305a63173a76`).

| Defect | Seen as |
|---|---|
| **A copy an earlier build had stored again stayed readable** until a second purge | Present after an upgrade (131–134, 139) |
| **An event with no revision marker was always taken for new.** Its record is named by the time it was fetched, so no two fetches looked alike | Stored after the purge (137) |
| **The purged content under a new marker was taken for new** | The same |
| **A withheld event's new record kept its title and place** | In the record |
| **The record of a message's calendar part kept the file name** someone had chosen | In the record (138) |

Some of the 51 fail because `776d086e53` has no reconciliation at all.

## What changed

| Part | Where |
|---|---|
| The rule, now for a message or one revision of an event, used by ingestion and the reconciliation alike | `olo/purges/rule.py` (was `olo/purges.py`) |
| The reconciliation | `olo/purges/reconcile.py` (new) |
| It runs at the end of the database's migration, which every process that writes the database calls first and every worker run begins with. One index on the audit log, and one table of one row saying that a reconciliation has completed | `olo/store.py` |
| Until that row exists, a database that records a purge gives no reader any content. This covers a process that cannot write (the executor, the preparation agent) and an interruption | `olo/blobs.py`; `olo/content.py` now reads through it |
| The wait recorded as ended by the owner's purge, in the removal's own transaction | `olo/waits/tend.py` |
| How many copies were removed, in health and `hermes olo status` | `olo/health.py`, `olo/hermes_plugin/cli.py` |
| No file name in the record of calendar parts | `olo/adapters/gmail_calendar.py` |
| Specification | Sections 6 and 11 |

**"The same content under a new marker" needed care.** The digest Olo kept is of the whole event, and the marker is inside it, so the same words under a new marker never have the same digest. The arriving event is therefore given the purged revision's marker, change counter and calendar, and its digest compared then.

Unchanged: both purge commands and what they name, the prompts, discovery, commitment writing, projection and `olo/executor/`.

## Cases

All in `tests/olo/test_x2_a25.py`, named without `test_`. All but one test run with a clock moving forward and with one stepping back.

| Case | Test | What it shows |
|---|---|---|
| 131 | `131_the_first_start_leaves_no_committed_state_with_it`, `131_a_worker_run_reconciles_before_it_does_anything_else` | Gone after the first start, its records kept. In a worker run, gone before the mailbox is asked for a message |
| 132 | `132_a_reader_that_starts_after_the_upgrade_never_sees_it`, `132_nor_does_a_reader_that_cannot_upgrade_the_database_itself`, control `132_a_database_never_purged_is_read_before_its_upgrade` | Nor is it given to a read-only connection that opens the database first |
| 133 | `133_the_removal_is_audited_against_its_purge_and_counted` | One entry: the source, the purge's own audit entry, the copies, and the reference health lists the gap by. Health counts one |
| 134 | `134_a_second_run_removes_nothing_and_writes_nothing` | The whole database is the same, row for row |
| 135 | `135_content_first_stored_after_the_purge_is_untouched`, `135_nor_are_bytes_a_later_message_also_has`, `135_nor_bytes_a_message_comes_to_share_while_the_copies_are_removed` | New content stays, also when it shares bytes with a purged message |
| 136 | `136_a_legacy_copy_is_kept_only_when_shown_to_be_a_new_revision`, `136_so_is_one_with_the_purged_content_under_a_new_marker` | New marker kept. Purged marker, no marker, and the same content under a new marker removed |
| 137 | `137_a_repeat_is_withheld_a_new_revision_stored_and_the_old_one_stays_purged`, `137_when_it_cannot_be_shown_to_be_new_the_purge_wins` (five forms), `137_an_unmarked_purged_copy_does_not_hold_back_new_revisions`, `137_an_event_first_seen_after_the_purge_is_stored_marker_or_not` | As ruled, by the ingestion that synchronisation uses |
| 138 | `138_the_record_kept_has_the_meeting_and_no_words` | The meeting's ID and the addresses kept; the title, description and file name nowhere in the record |
| 139 | `139_the_wait_is_recorded_as_purged_and_the_gap_stands`, `139_one_never_waited_for_gets_its_wait_with_the_removal` | Ended as purged, its one earlier absence still the only one, the gap standing, nothing escalated and nothing asked for |

**Interruption and concurrency**

- `an_interrupted_reconciliation_shows_nothing_and_the_next_start_finishes_it`: stopped inside the first, second or third removal. The earlier ones are whole, that one is undone, no reader is given what remains, and the next start finishes with one entry for each message.
- `a_reader_throughout_the_upgrade_never_sees_any_of_it`: a second connection looks before every statement of the upgrade.
- `two_starts_at_once_remove_each_copy_once`.
- `a_start_leaves_no_transaction_open_on_any_connection`.
- `it_needs_no_activation_policy_model_or_budget`: with the activation table gone, no policy approved, and model calls and the usage ledger forbidden.

**A database made by a real earlier build.** The published build `a349503707` wrote a synthetic database: three messages and an event, purged, then stored again, with one new message, one new revision and one event with no marker. The candidate was started on it and killed inside the second removal, then started again, while a separate process read every document it could, read-only, throughout.

| | |
|---|---|
| After the earlier build | 7 copies stored: 3 purged messages, the new message, and the event's purged revision, new revision and unmarked one |
| While interrupted | Nothing readable |
| After the second start | 5 copies removed, each audited once and counted by health. The new message and the new revision kept |
| The separate reader | 1,925 looks. It was only ever given those two |

The script, its SHA-256 and the full output are in `legacy_upgrade_3fbac2a5d2.json`.

**Mutation.** Twenty-one guards were each broken alone, and each was caught; the unbroken control passed. These ran on the working tree that became the candidate.

**Time.** Measured on a synthetic mailbox of 20,000 messages. As first written, every start took over a minute; two queries were corrected. A start with nothing to remove now takes 0.05 s. A first start that had 10,000 copies to remove took 44 s, once.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off | 173 files, 3,391 passed, 0 failed, 2 skipped, 351.3 s; log SHA-256 `458ce7596a11d013b9b2b3f4cc1a06192812eec6f53aaaba358409c9d4f583ea` |
| A22 to A24 | `test_x2_a22.py` 12 of 12, `test_x2_a23_a24.py` 50 of 50, `test_x2_purge_order.py` 9 of 9, all unchanged |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| Changed files | Code health 0 blocking, 0 advisory. ruff: clean but for one finding `olo/content.py` already had, in a line not touched |
| `scripts/check` | Exit 1 with the same seven failing checks and 242 blocking findings as `776d086e53` |
| Hermes core diff | OK: no core changes since `f65af53f28`; `olo/executor/` unchanged |
| Hindsight isolation stub probe | 15 of 15 PASS, `11_gap` included (`hindsight_isolation_stub_3fbac2a5d2.json`); log SHA-256 `8ffbfda1b8f15f7845d9370c5df1b21126b77a3a8da0ba48b2b12a53f7eb6b5e` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_3fbac2a5d2.json`); log SHA-256 `386323e22bfefc44c7c1163da78508a4ca9d01607307022f1f092dabcee6f221` |
| Hindsight asynchronous stub probe | 22 of 22 without FAIL (`hindsight_async_stub_3fbac2a5d2.json`); log SHA-256 `264c0a620f41cbf32cb33fce894d21133d760acd75d90f1b23d5d6ca87b21a2c` |
| Probe evidence | 0 key-like strings; the only address is the synthetic `owner@biz.example` |

**The first attempt failed.** On `3ed42cf110` the full suite had 20 failures, all in `test_resolution.py` (3,369 passed; log SHA-256 `761d97a42b88ccbb2e040e9036f8388d85f58c16f07c3c35a681f9920a25feed`). They were not intermittent. The row saying a reconciliation has completed was written outside a transaction, which a connection in Python's default mode opens by itself and leaves open, so the next migration failed. Olo's own connections do not use that mode, and the focused tests used only those. The row is now written in its own transaction, with a test on such a connection, and everything above was run again from the start on the new commit.

**Intermittent results: none.** The three recorded earlier did not recur and are still not investigated: the draft-conflicts test and derived check 6 (`66fac185a5`), and the isolation probe's stall in phase 7 (`cecbf7d19d`).

## For Fable

**One question the ruling leaves open.** Choice 3 says titles are content. Every calendar event record written before a purge holds the event's title and place, and every mail record its subject: the purge command has never removed them. A25 also says that what a purge command names is unchanged, and that the reconciliation's effects are the command's and nothing more. Stored records are immutable evidence, so removing the words would mean rewriting them. That was not done. As built, no record written after a purge for a withheld calendar event or calendar part holds such words; one written before the purge keeps what it had.

**Readings**

1. **An event of which nothing was stored before the purge is not covered, even without a marker.** The ruling says the purge wins when a record has no marker. Case 124 says a message first seen after a purge is stored. The first is read as being about a revision of an event Olo had held.
2. **An event is one event in every calendar of its source.** An earlier build recorded the main calendar under a placeholder name, so the same purged revision could otherwise return under the calendar's real one.
3. **Names stay with addresses** in the record of a withheld event. They are how a participant is identified.
4. **The file name is left out of every new record of calendar parts, not only a purged message's.** Records are never rewritten, so one that must hold no such words after a purge must not be given them before it. The name is still in the message's own list of attachments. Reading an invitation again whose record an earlier build wrote now counts as a conflict in the audit log; the stored record stands.

## Limitations

- **Running a build from before A23 on a reconciled database again** can store purged content again. The next process that writes the database removes it; until then a read-only process may be given it.
- **What a legacy copy led to stays,** as after the purge command: a summary Hindsight learned, or a decision made.
