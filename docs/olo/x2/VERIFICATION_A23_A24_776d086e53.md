# X2 A23 and A24: verification of 776d086e53

**Result:** Fable's A23 and A24 are built. A purge is a standing fact about a message: no synchronisation, backfill, retry, replay of invitations or repeated ingestion stores its content again, while its records, addresses, direction and mailbox state keep updating. Content returned across a purge is never committed. Cases 122–130 are demonstrated, each with a clock moving forward and one stepping back. The full Linux suite, the architectural checks and all three Hindsight stub probes pass on the committed candidate, each at the first run.

- **Candidate:** `776d086e537b35edbff33dd39d47a58e8afa31a0` on X2, local, one commit on the handover `48b607fee1`. It replaces `cecbf7d19d`, which A23 rules must not be accepted as it stood.
- **Baseline for reproduction:** `cecbf7d19da71a8e5dac200755f83b465d7cef8a`.
- **Dates:** 2026-12-21 and 2026-12-22 (UTC).
- **Spend and publication:** no paid or live model call, no real mailbox, no production change. Nothing was pushed or tagged.
- **Not built, by mandate:** owner-authorised restoration, and anything of Increment 6.
- **Status:** not yet reviewed by Neon.

## What was wrong at cecbf7d19d

The new test file was run on `cecbf7d19d`'s code: 30 failed, 20 passed (log SHA-256 `e25ddbc6cbe1b10c7b7fae35371490e593ecce2c7429cc99c46a0f81e0262c8a`). The 20 are controls and what already held: content never held is stored, content first seen since is stored and recovered, a retrieved copy is gone once the tick ends, and the reader sees a copy put back with no purge.

| Defect | Seen as |
|---|---|
| **A sync, a backfill, the replay of invitations and a repeated revision of a calendar event stored a purged message's content again** (`INSERT OR IGNORE`) | Copies present after each path (122, 123, 130). A calendar part first read after the purge was stored too |
| **A retry committed what it fetched across a purge, then removed it in a later transaction** | A second connection read the copy, and the text a memory document and a model request would be made of (126) |
| **An answer of "not there", or none, across a purge was counted** as an absence or an outage | The wait stayed open instead of ending as purged (128) |
| **A copy whose storing the audit log could not place was taken for unpurged** | It was asked for and stored after a purge; A24 gives a tie to the purge |
| **A purged message whose bytes were present but damaged was asked for and mended** | Asked for once |

## What changed

| Part | Where |
|---|---|
| The rule, in one place: whether a message's content is purged | `olo/purges.py` (new) |
| `ingest_batch`, the only place that inserts content, asks inside its own write transaction and withholds the content of purged messages alone. Everything else in the batch is stored as before | `olo/store.py` |
| A damaged copy of a purged message is not mended | `olo/waits/retrieval.py` |
| A purged message's wait ends without asking its source. One purged while its source is asked ends as purged, whatever the answer, decided in the transaction that would have counted it. The later removal added by `cecbf7d19d` is gone | `olo/waits/tend.py`, `missing.py` |
| Specification: A23 and A24 under Missing information; the reading, the verification row, a deferral, a limitation and the amendments register | Sections 6 and 11 |

Unchanged: both purge commands and what they name, every schema, the prompts, discovery, commitment writing, projection and `olo/executor/`. No migration is needed.

**Every path that stores content goes through that one check.** Content is inserted in one function, called by the worker's run (synchronisation and backfill, mail and calendar), the retries, the replay of invitations and the older M3 feeder. The only other statement that writes stored bytes is the mending of a damaged copy, which asks the same question.

## Cases

All in `tests/olo/test_x2_a23_a24.py`, named without `test_`. Synchronisation, backfill and replay go through the real Gmail adapter over a mailbox double.

| Case | Test | What it shows |
|---|---|---|
| 122 | `122_a_normal_sync_stores_no_content_and_updates_the_metadata` | No content. The metadata record, a party only it names, and the mailbox state are recorded |
| 123 | `123_neither_does_backfill`, `123_nor_a_scheduled_retry`, `123_nor_the_replay_of_stored_invitations`, `123_nor_a_calendar_part_first_read_after_the_purge`, `123_nor_a_calendar_event_seen_again_but_its_new_revision_is_stored` | No path restores it. The retry is never made, and the function it stores through refuses too |
| 124 | `124_a_message_first_seen_after_the_purge_is_stored_and_recoverable`, `124_a_later_purge_covers_it_too`, `124_one_sources_purge_leaves_another_sources_messages_alone` | New content is stored, and recovered after an accident |
| 125 | `125_content_never_held_is_outside_the_purge` (sync, backfill, retry), `125_even_when_the_purge_is_recorded_while_it_is_first_fetched`, `125_two_messages_with_one_calendar_are_told_apart` | Metadata alone is no copy. The purge is of a message, not of a hash |
| 126 | `126_no_committed_state_ever_holds_it`, `126_nor_by_a_sync_that_fetched_it_before_the_purge`, control `126_the_reader_does_see_a_copy_put_back_with_no_purge` | The reader is a second connection that looks before every statement the storing connection runs, so at every state it commits. It never finds the copy |
| 127 | `127_nothing_is_derived_from_it` | The message's words are in no later model request, memory document, kept answer or database row |
| 128 | `128_the_wait_ends_as_purged_and_the_gap_stands` (found, absent, failed) | Ended as purged, the earlier absence still the only one, the gap standing, and nothing escalated |
| 129 | Every test above, with the clock stepping back a second at each run and purge | The same results |
| 130 | `130_a_disagreeing_record_still_withholds_and_invalidates` | The open commitment is withheld when the record arrives, with its content again in the same batch, and retracted by code alone |
| A24, ties | `a_copy_whose_storing_the_log_does_not_name_is_purged_by_any_purge`, `a_purge_between_two_batches_the_log_cannot_tell_apart_wins` | The purge wins |

**A22:** `test_x2_a22.py`, cases 116–121, 12 of 12, unchanged. The purge tests of `cecbf7d19d` also pass unchanged (`test_x2_purge_order.py`, 9 of 9), as do `test_x2_waits.py` (39 of 39) and the purge tests of the Neon remediation.

**Mutation.** Ten guards were each broken alone and the purge tests run on each. Nine were caught at once. The tenth, which let one source's purge cover another's messages, was not; a test was added and catches it. The unbroken control passes.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off | 172 files, 3,332 passed, 0 failed, 2 skipped, 339.6 s; log SHA-256 `2b4947edb83ebe1594e5079704e30fc9b9afbbd3f715a767d3eaf50676312962` |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| Changed files | ruff clean; code health 0 blocking, 0 advisory |
| `scripts/check` | Exit 1 with the same seven failing checks and 242 blocking findings as `cecbf7d19d` |
| Hermes core diff | OK: no core changes since `f65af53f28`; `olo/executor/` unchanged |
| Hindsight isolation stub probe | 15 of 15 PASS, `11_gap` included (`hindsight_isolation_stub_776d086e53.json`); log SHA-256 `eb68bc5a6e09bcdb87a49dd008fb2db8d1f2dfd3bbab64f717ad971da087901e` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_776d086e53.json`); log SHA-256 `f69f58426e8da9f620d05e59250ff8e0b5acc6b90f32c4c37e4d11233cfa15db` |
| Hindsight asynchronous stub probe | 22 of 22 without FAIL (`hindsight_async_stub_776d086e53.json`); log SHA-256 `89927b9345faa004184c6b7a0f6626d247ca4cc5c71032acbae4bd09d60c32a4` |
| Probe evidence | 0 key-like strings; the only address is the synthetic `owner@biz.example` |

**Intermittent results: none in these runs.** The suite, the committed-tree checks, `scripts/check` and the red run ran side by side; the probes ran afterwards, one at a time, because they share one disposable stack. The core diff was run twice: the first was started outside the repository and refused to run.

Three earlier intermittent results did not recur. None has been investigated, and one clean run does not show them fixed: `test_draft_conflicts.py::test_a_request_accepted_before_the_check_is_stopped_at_approval_and_execution` and derived check 6 (both recorded at `66fac185a5`), and the isolation probe's stall in phase 7 (recorded at `cecbf7d19d`).

## Readings, for review

1. **A message whose copy was already lost when the purge was recorded is covered.** A23 covers any message with "a stored copy" before the purge, and says one "with no stored content when the purge was recorded" is not. Case 126 needs the first: a message is only asked for because its copy is missing. "No stored content" is read as "never held", as the ruling's own closing note puts it.
2. **"Message" is read as canonical signal,** so a calendar event's stored revision is covered as a mail message is. A new revision is new content.
3. **A calendar part is content of its message.** Its record is still written, with the part's identifiers and the meeting's UID, as records written before a purge keep them. Its bytes are not.
4. **What a purge covers was not widened.** Olo still fetches older messages it had never read. Fable offers to widen A23 if the product owner intends otherwise.

## Limitations

- **A copy that a build from before A23 stored again after a purge stays readable** until the owner purges the source again. A23 keeps content out; it removes nothing. Whether any such copy exists in production was not checked.
- **An exact tie costs a recovery.** If two batches of one run carry the same instant and a purge fell between them, the later one's copy counts as purged and is not fetched again after an accident. That is A24's direction.

## Correction to the record of cecbf7d19d

`VERIFICATION_PURGE_ORDER_cecbf7d19d.md` says its suite ran with "retries off". The script did not set that, so the runner's default, one retry for a failing file, was in force. Its log shows no file retried, so its result stands. This run set it.
