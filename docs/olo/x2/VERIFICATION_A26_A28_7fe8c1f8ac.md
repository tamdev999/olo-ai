# X2 A26 to A28: verification of 7fe8c1f8ac

**Result:** Fable's A26, A27 and A28 are built and recorded. The subject, title, place, notes and file names of a purged message or event stay in its stored records, and no reader is given them. An event is the provider's identifier in every calendar of its source. Cases 140–149 are demonstrated, and A22–A25's still pass. The full Linux suite, the architectural checks and all three Hindsight stub probes pass on the committed candidate, each at the first run.

**One question needs a ruling:** text that was *written from* a message before its purge still carries its words (below). It was not decided here.

- **Candidate:** `7fe8c1f8ac9691bcd201c6197ed3e209f8173853` on X2, local, one commit on the evidence head `05f0c979ef`. It replaces `3fbac2a5d2`.
- **Date:** 2026-12-22 (UTC).
- **Spend and publication:** no paid or live model call, no real mailbox, no production access. Nothing was pushed or tagged. Nothing of Increment 6.
- **Status:** not yet reviewed by Neon.

## The question for Fable

A26 restricts fields of source records. A25 adds no treatment of derived material. Between them lies text that a model, the owner or an approver wrote from a message while it could be read. In a scratch check on this candidate's code (`derived_text_7fe8c1f8ac.json`), m1's subject was repeated in a work item's statement and in a commitment before the purge. Afterwards, for a later message from the same person:

| | The subject's words |
|---|---|
| The new message and its thread, m1 included, in the model request | Withheld |
| The work item's statement, shown as a candidate in that request | **Still there** |
| The commitment, shown as open in that request | **Still there** |
| The commitment's entry in the timeline | **Still there** |

The same holds, by reading the code, for a decision's recorded reason and for a proposal already waiting for approval, whose subject line the operator is shown. Case 141 says no work item statement contains the subject. That is met for every statement written after a purge, and not for one written before it.

- **Leave them (as built).** They are Olo's own work: hiding a commitment's words could hide what the business promised, and A23 says a purge is never evidence that nothing was promised.
- **Restate or withhold them.** That needs a rule for what a withheld commitment, open item or waiting proposal then means to a reader.

The question is in the specification's outstanding decisions and known limitations.

## What was wrong at 3fbac2a5d2

The new tests on that build's code: 28 failed, 12 passed (log SHA-256 `eb58c88a059914171e29308bc132722991953ec9a1ee989458899a233f63a231`). The 12 are the control and what already held, cases 148 and 149 among them.

| Defect | Seen as |
|---|---|
| **A purged message's subject and file names reached readers** | In timelines and records opened by handle; and, for a message judged on its metadata, in model requests, the statements made from them, and memory documents (141, 143) |
| **So did a purged event's title and place** | In model requests, statements, timelines and records (142) |
| **A refused reply named the stored subject** | In the refusal the preparation agent is given |
| **File names were left out of every new calendar-part record,** and a withheld event's record lost its title and place | In the stored record (140, 147) |

## What changed

| Part | Where |
|---|---|
| The reading boundary: what a reader is given of a stored record | `olo/purges/reading.py` (new) |
| The six places that take descriptive fields out of the store, each now reading through it | The timeline and the read by handle (`olo/memory/timeline.py`), prepared text (`olo/signal_content.py`), discovery's and the writer's views (`olo/discovery/candidates.py`), projection, which recall checks against (`olo/projection.py`), and the reply check (`olo/verified_reply.py`) |
| Records are stored as they come again, file names included | `olo/store.py`, `olo/adapters/gmail_calendar.py` |
| A withheld repeat is still told by its record once its document is not held | `olo/purges/rule.py` |
| An index on the provider's event identifier | `olo/store.py` |
| A26, A27 and A28; the upgrade instructions | `docs/olo/SPECIFICATION.md`, sections 6 and 11; `docs/olo/README.md`, Upgrading |

- **Withheld by the field's name, never by its wording.** There is no list of words and no matching on text.
- **A16 and W5 needed no change of their own.** Both rest on what a request shows, so a purge changes the basis by itself.
- **How the six places were found.** Every use of a stored signal in `olo/` was read, and every use of these field names. The rest compare identifiers or addresses, or read records only to decide something.

**A gap the tests found.** A purged event's content arriving under a new marker is withheld, so its document is not stored. The digest could then never be compared again, and its record would have been read as a new revision's, title and all. Where the document is not held, the two records are compared instead; if the later one says nothing the purged one does not, the purge wins (A24, ties).

**A28.** The existing schema check was read: a version is only ever raised, and an older build does not refuse a newer database. There is nothing to use, so this is an operating rule, in both documents.

## Cases

All in `tests/olo/test_x2_a26.py`, named without `test_`, each run with a clock moving forward and one stepping back. Each withheld field holds words found nowhere else.

| Case | Test | What it shows |
|---|---|---|
| 140 | `140_the_stored_records_still_hold_every_word` | The rows of the message, its content, its calendar part and the event are the same after a purge and a further sync |
| 141, 143 | `141_143_no_reader_is_given_a_purged_messages_words`, `141_143_nor_those_of_one_known_by_its_metadata_when_judged`, `141_memory_made_before_the_purge_is_not_recalled` | See "every reader" below. The second has the purged message itself judged, and shown in a later one's thread |
| Control | `141_before_the_purge_every_one_of_them_was` | With nothing purged, the same readers are given the words of both |
| 142 | `142_144_a_purged_events_words_are_withheld_and_its_facts_are_not` (three forms), `142_notes_are_withheld_wherever_a_record_holds_them` | The purged revision's record, and those kept since of a repeat with no marker or a new one |
| 144 | The same, and `144_a_purged_messages_facts_are_readable` | Meeting ID, start, end, guests' addresses with their names, message time, sender, direction and part types |
| 145 | `145_a_later_message_of_the_thread_keeps_its_own_subject`, `142_a_new_revision_keeps_its_own_words` | Their own words reach every reader |
| 146 | `146_an_answer_built_on_the_subject_is_asked_again_once`, `146_a_purge_while_a_model_answers_voids_the_judgement` | Real clients over loopback. Two questions had been answered; each is asked once more, then answered from what was kept |
| 147 | `147_an_ordinary_calendar_part_is_recorded_with_its_file_name` | |
| 148 | `148_a_second_calendar_of_the_source_repeats_the_event_or_revises_it`, `148_the_same_words_under_a_new_marker_there_are_a_repeat_too`, `148_the_match_is_the_providers_identifier_alone` | Withheld, withheld, and another event |
| 149 | `149_another_sources_event_is_untouched` | Stored and read whole |
| Beyond the cases | `a_refused_reply_does_not_tell_the_subject` | The stored subject is compared, and a right one still accepted, but never named |

**Every reader** is one helper that gathers: every request to the discovery judge and to the commitment writer; the statement and reason of every work item, made by a judge that repeats all it is shown; the memory documents of both banks' projection; the timeline and every record it opens; every stored record opened by handle; and the output of the operator's status, review and activity.

**Case 138** changed with A26. Its test now looks for the words in what a reader is given, not in the stored record.

**Mutation.** Twenty-one guards were each broken alone, among them each of the six places and each withheld field, and each was caught; the unbroken control passed. One was caught only after a test was added: the same words under a new marker in a second calendar. These ran on the working tree that became the candidate.

**In the executor's own interpreter** (`python -I -S`, a copy of `olo` alone) the reply check runs and names no purged subject.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off | 174 files, 3,431 passed, 0 failed, 2 skipped, 355.4 s; log SHA-256 `dcc72d8a30da3f0477aa411ec93bbe14151077c138e1a09222d3f2ad8f2b69d0` |
| A22 to A25 | `test_x2_a22.py` 12 of 12, `test_x2_a23_a24.py` 50 of 50 and `test_x2_purge_order.py` 9 of 9, unchanged. `test_x2_a25.py` 59 of 59: two of its tests (137, 138) now look for the words in what a reader is given, as A26 directs |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| Changed files | ruff clean; code health 0 blocking, 0 advisory |
| `scripts/check` | Exit 1 with the same seven failing checks and 242 blocking findings as `3fbac2a5d2` |
| Hermes core diff | OK: no core changes since `f65af53f28`; `olo/executor/` unchanged |
| A database written by the published build, upgraded, killed on the way and restarted (A25) | As at `3fbac2a5d2`: 5 purged copies removed and audited, the 2 new ones kept, and a separate reader that looked 1,951 times given only those two |
| Time of the reconciliation on 20,000 messages | 0.05 s with nothing to remove |
| Hindsight isolation stub probe | 15 of 15 PASS, `11_gap` included (`hindsight_isolation_stub_7fe8c1f8ac.json`); log SHA-256 `0a16dbdd04183788801a1ec26312bfb34df623b688d655727dc727f5a0c8969b` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_7fe8c1f8ac.json`); log SHA-256 `7a79e284e082eb013b88ad585e2a04de48560c7a0c9dfbc7a30af7fd79c9fed9` |
| Hindsight asynchronous stub probe | 22 of 22 without FAIL (`hindsight_async_stub_7fe8c1f8ac.json`); log SHA-256 `923b3d4f4b23dca39bc4b972fbb280594ff612dd5a5b49237ea082a12cacf699` |
| Probe evidence | 0 key-like strings; the only address is the synthetic `owner@biz.example` |

**One intermittent failure, seen before the commit and not in the runs above.** Two tests of `test_s5_cron_e2e.py` (`unattended_no_model_runs_stay_healthy`, `spam_rescue_reaches_sqlite_and_hindsight_through_the_shim`) failed four times in all, in three runs of the working tree under load: the scheduled job reported itself failed.

- **Established in one of the four,** by printing the job's own output: its loopback connection to the test's stand-in for Hindsight was closed without a reply ("Remote end closed connection without response"), and the run rightly reported a degraded projection. The other three were not captured; they are the same assertion.
- **Not tied to this change, and not shown to be independent of it by numbers alone.** All four were on the changed tree. In a direct comparison under load, 32 further tests on each tree gave no failure on either. The failure lies in a loopback connection, which nothing here touches.
- Both passed in the suite of record. The cause of the closed connection was not investigated further.

The three recorded earlier did not recur and are still not investigated: the draft-conflicts test and derived check 6 (`66fac185a5`), and the isolation probe's stall in phase 7 (`cecbf7d19d`).

## Readings, for review

1. **A refused reply no longer helps the agent once the message is purged.** It says that the subject differs and that the owner purged it. The agent cannot then propose a reply in that thread, unless a later message of the thread gives the subject.
2. **A record's own check is made on what is stored.** It is verified against its digest first and restricted afterwards, so "verified" stays true of a purged record.
3. **A calendar's own name is not withheld.** It describes the calendar, not an event.
