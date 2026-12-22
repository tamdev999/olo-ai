# X2 A29 to A35: verification of e6e7858122

**Result:** Fable's A29–A35 are built and recorded. What a pass wrote from a purged message before the purge is withheld from every reader, by provenance and to the end of the chain. Commitments, work items and decisions keep their structured record, and no stored record is rewritten. Cases 150–170 are demonstrated, case 162 as amended and case 141 against statements written before the purge. A22–A28's tests still pass, unchanged. The full Linux suite and the architectural checks pass at the first run, and so do two of the three Hindsight stub probes.

**The third, asynchronous probe has 21 of 22.** Check 6d failed in both runs of it. The cause is found, is not in this change, and is a defect of Olo's that the previous candidate has too: a clock that steps back leaves a memory refresh unsettled for an hour (below). It needs a ruling and was not changed here.

- **Candidate:** `e6e785812262224ce92b2b5517a3080a8e183a4d` on X2, local, one commit on the evidence head `9211e6edc7`. It replaces `7fe8c1f8ac`.
- **Date:** 2026-12-22.
- **Spend and publication:** no paid or live model call, no real mailbox, no production access. Nothing was pushed or tagged. Nothing of Increment 6.
- **Status:** not yet reviewed by Neon.

## For the product owner

**Does a purge erase what memory learned?** Undecided, needed before X3, and recorded in the specification's outstanding decisions. Option A (leave it) is what is built, with one consequence to know: retiring a purged message's own memory document goes through the existing rule for obsolete documents, which also clears what was learned in that counterparty's scope and lets it consolidate again from what remains. For messages that had a memory document, that is close to option B, with no new code.

## For Fable

None of these stopped the work. Each is built as described and recorded in section 11 of the specification.

1. **A34's premise holds for shared passes of several parties only.** "Shared passes are never shown a participant's commitments" is not so on a message to one counterparty: its shared pass is shown their open commitments (M2). Such a pass is treated as that party's own. Case 167 uses a shared pass of two parties.
2. **A replay owed by a purged message would have held its counterparty's commitments back for ever.** Its content cannot be judged again, so the replay could never run, and while it was owed no due signal could fire for that counterparty, against A30. The purge now closes it with an outcome that covers no one, so what the message asserts stands, and a purged message is never owed another.
3. **Texts an earlier build wrote have no order against its purges.** The purge wins, except for a text whose own message was first stored after it. Some text written after such a purge is therefore withheld until something new is written.
4. **The purge command did not retire the memory document,** the question A29 asked. It left it on the server, not recalled. The next projection now deletes it.
5. **The owner's own reason in an outcome record is kept.** The proposal text beside it is withheld.
6. **The executor's journal is separate** and may hold a proposal that olo.db never sees. It is not checked against a purge. That is X4's, as A32 places it, and is recorded there.

## What was wrong at 7fe8c1f8ac

The new tests on that build's code, with a clock moving forward, and with the names they import given that build's behaviour (nothing withheld): **44 failed, 5 passed** (log SHA-256 `4efbd326ed864da6742369b7183ec9339ebf6b6186410ea9bdca4a59962948ad`).

- 28 fail otherwise, nearly all on behaviour (a few also need a field or a status line that build lacks): the purged words are read, a proposal stays usable, an item owes nothing, an answer made during a purge is kept, or the due-signal replay of defect 2 stays owed.
- 16 fail only because that build has no record of what a pass was shown, which those tests take away or inspect. They show the record is missing, not that words leaked.
- Among the five that pass is case 160, which that build already met.

## What changed

| Part | Where |
|---|---|
| What each text was written from, and whether it is withheld | `olo/purges/derived.py` (new) |
| Which texts a purge reaches: the recorded list, the conservative rule, and the chain | `olo/purges/provenance.py` (new) |
| What a purge records in its own transaction: texts withheld, restatements owed, proposals superseded, replays released | `olo/purges/effects.py` (new); called by both purge writers and by the upgrade |
| What a reader is given of a work item, a commitment and an outcome | `olo/purges/reading.py`; read through by discovery's and the writer's views, the timeline and its records, and the memory documents |
| A decision as a reader may see it. Nothing shows one yet; this is what the owner's surface is to call | `olo/discovery/evidence.py` |
| What was shown is recorded where a text is written; the judgement is checked against it in the same transaction | `olo/discovery/effects.py`, `olo/discovery/passes.py`, `olo/promises/effects.py` |
| No answer is kept if a purge was recorded since its question was read | `olo/models/answers.py` |
| A purged message's memory document is obsolete | `olo/projection.py` |
| A29–A35, the product decision, what Increment 6, X3 and X4 owe; the upgrade notes | `docs/olo/SPECIFICATION.md`, sections 6 and 11; `docs/olo/README.md` |

- **Worked out once, looked up afterwards.** Everything readable in the purge's transaction was written before it, so no text needs a position in time, and nothing written later can be caught by it.
- **Closed until known.** Between a purge and the record of its effects, which only an upgraded database has, every derived text is withheld.
- **No wording is read** anywhere in the test. Fixed sentences supplied by the rules are recognised as such and never withheld.

**Found by the tests while building, and corrected:** a selection's saved answer could have been used again after a purge, because its question named items and versions and not the statements shown; a selection's reason was still readable; and a commitment whose words a later message set again, unchanged, was judged by the first message to set them.

## Cases

All in `tests/olo/test_x2_a29.py`, named without `test_`, each run with a clock moving forward and one stepping back. The judges write every word they are shown into their statement and reason. A purge covers a whole mailbox, so what must stay readable comes from a second one. "Both ways" means with the record of what was shown and with it removed.

| Case | Test | What it shows |
|---|---|---|
| 150 | `150_a_statement_written_before_the_purge_reaches_no_reader` | No later request, timeline, record or status output; stored rows the same |
| 151 | `151_its_item_stays_open_…`, `151_so_it_is_after_the_owners_command`, `151_a_statement_the_rules_supplied_is_not_owed_another` | Open, neutral wording, one restatement owed |
| 152 | `152_a_statement_written_after_the_purge_is_shown` | |
| 153, 154, 157 | `153_154_157_a_commitment_keeps_everything_but_its_words`, `157_a_replay_…` | ID, counterparty, due time, state, versions and outcomes the same; the fixed form in the timeline, its record, memory and a request; still due; nothing derived again |
| 155, 156 | `155_…` (two), `156_…` (two) | A later message that sets the words restores them; one that repeats the promise does not |
| 158 | `158_a_decision_reads_as_before_without_its_reason` | |
| 159, 160 | `159_…` (two), `160_one_prepared_after_the_purge_is_usable` | Waiting and in preparation; and one resting only on a withheld commitment |
| 161, 162 | `161_…`, `162_…` | Both ways |
| 163, 164, 166 | `163_164_166_the_chain_is_withheld_and_what_is_structured_is_not` | Both ways. The second step's pass was shown the statement and no commitment |
| 165 | `165_a_text_written_after_the_purge_for_the_same_party_is_shown` | |
| 167 | `167_unlisted_a_partys_own_pass_is_reached_through_their_commitment` | On one message to two people: her own pass's reason withheld, the shared reason and statement read |
| 168 | `168_a_list_without_the_commitment_keeps_the_text_readable` | Both ways: without the list it is withheld |
| 169, 170 | `169_170_the_words_are_the_last_setters_or_no_ones`, `169_a_purged_message_that_sets_the_same_words_again_withholds_them` | Never the first wording; the purged message's due time still shown; a later message's words read |
| 141 | `141_no_reader_is_given_what_was_written_before_the_purge` | A purged message's and a purged event's words, in statements, reasons, commitments and memory |
| During a judgement | `a_purge_while_…` (four tests), `a_saved_selection_…`, `an_answer_is_kept_only_if_…` | Discovery, the real model client, extraction, matching and a restatement: nothing is written, no answer kept, and the next run is shown the withheld form |
| Memory | `the_document_of_a_purged_message_is_retired_…` | Not recalled from the moment of the purge; deleted by the next projection |
| Upgrade | `an_earlier_builds_purge_withholds_everything_until_the_upgrade` | And what the upgrade records is recorded once |

**Mutation.** Forty-five guards were each broken alone and each was caught; the unbroken control passed. The first run caught 36 of 44. The rest led to tests that were missing, to the correction above on a wording set again, and to the removal of a branch that could not be reached. These ran on the working tree that became the candidate.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off | 175 files, 3,529 passed, 0 failed, 2 skipped, 391.5 s; log SHA-256 `4a57fb1a6391e3271490bb85bed4d687051481f6e46ccce36f97eeae6ee7c0c5` |
| A22 to A28, tests unchanged | `test_x2_a22.py` 12, `test_x2_a23_a24.py` 50, `test_x2_purge_order.py` 9, `test_x2_a25.py` 59, `test_x2_a26.py` 40, all passed |
| A29 to A35 | `test_x2_a29.py` 98 of 98 |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| `scripts/check` | Exit 1 with the same seven failing checks and 242 blocking findings as `7fe8c1f8ac` |
| Hermes core diff | OK: no core changes since `f65af53f28` |
| A database written by the published build, upgraded, killed on the way and restarted (A25) | As at `7fe8c1f8ac`: 5 purged copies removed and audited, the 2 new ones kept, and a separate reader that looked 1,945 times given only those two |
| Hindsight isolation stub probe | 15 of 15 PASS, `11_gap` included (`hindsight_isolation_stub_e6e7858122.json`); log SHA-256 `0e6fc47f1fa80334a42cea594d83a157604b8149ab0b699e8818347b657274ae` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_e6e7858122.json`); log SHA-256 `7b1249b6ccde23bbe8e58361690dfeca6304ef792f49068c1e67b4531aaafd80` |
| **Hindsight asynchronous stub probe** | **21 of 22, twice: 6d failed.** First run `hindsight_async_stub_e6e7858122.json`, log `259a11b9c6b3da95e73419a311c7759762d611c080fcb1ce261419ecf2032ef9`; second `…_run2.json`, log `7e95c382e78a07d3ef91f49994e657faf6811ce254c99958fe26d0e89b424c3d` |
| Probe evidence | 0 key-like strings; the only address is the synthetic `owner@biz.example` |
| Changed files | ruff clean; code health 0 blocking, 0 advisory |
| The executor's own interpreter (`python -I -S`, a copy of `olo` alone) | Loads the reply check and the purge package with nothing outside the standard library; `olo/executor/` unchanged |
| Time on 20,000 messages, 10,000 items and 10,000 commitments, all of them purged | The purge 1.2 s; an upgrade with nothing listed 2.4 s; a start with nothing to do 0.02 s |

## The failed probe check: a clock that steps back

**What failed.** 6d: after a restart the business bank's owed mental-model refresh is requested, then settled. It was requested once and never settled in the 180 s the check waits.

**Why.** Olo calls a refresh settled when the server's operations have completed *and* each model's `last_refreshed_at` is not before the time Olo wrote on its request (`_refresh_owed` in `olo/projection.py`, `refreshed_since` in `olo/memory/mental_models.py`). Two readings of the wall clock are compared. If the clock steps back between them by more than the refresh takes, a completed refresh looks older than its own request. Olo then waits out the operation timeout, 60 minutes, before it asks again.

| Evidence | Seen |
|---|---|
| This machine's clock, measured against the monotonic one for 6 minutes | Steps back 0.63 to 0.88 s every 31.6 s |
| How long the stub's refresh takes | About 0.65 s |
| First run | The check began after 05:23:02.7; the journal has a clock change at 05:23:04 |
| Second run | It began after 05:41:26.3; the clock stepped back 0.691 s at 05:41:28.2 |
| A diagnostic run of the same code, printing the comparison and waiting 20 s in 6d instead of 180 | The nearest step was 9 s before; settled; 22 of 22 (`…_diagnostic.json`, log `de227661b659e6d70b48009db6423854133407da2541d5b0fedfa50cc54c9a92`) |
| Reproduced with neither clock nor server, the refresh dated 0.05 s before its request | Unsettled at 3, 30 and 59 minutes; asked again at 61; settled at 62. The same on `7fe8c1f8ac` |

In the two failed runs the timestamps compared were not kept, so for those the match of times and the reproduction are the evidence, not a direct reading. Another session on this machine used up its memory from 05:23:34. That was not the cause: the first run was already waiting, and memory was free again when the second began.

**Not of this change.** The two functions are the same as at `7fe8c1f8ac` and date from X1.

**What it means for Olo.** Nothing unsafe is read. The refresh stays owed, health says so, and it settles after the timeout at the cost of one further refresh. It needs a clock that steps back by more than a refresh takes, and a real model takes far longer than the stub.

**For Fable:** should a refresh be settled by its own operation completing, which needs no clock? The operation is requested after the deletion is recorded, and one the server folds into a queued refresh still runs afterwards. The time was added in X1 so that a refresh begun before a deletion can never settle it, so this is an accepted rule and was not changed here.

**Other intermittent failures.** None in the suite of record; `test_s5_cron_e2e.py` passed 6 of 6. The cause of its earlier failures is still not known, nor of the draft-conflicts test and derived check 6 (`66fac185a5`). The isolation probe's stall in phase 7 (`cecbf7d19d`) also waits on a business refresh, so it may be this same defect. That was not examined.

## Not built, and owed

- **Learned memory after a purge:** the product owner's decision, above.
- **Increment 6:** the scheduled run that writes the owed statements. They are recorded in `work_restatements_owed` and counted by `hermes olo status`.
- **X3:** preparation never reads withheld text; a superseded proposal is prepared again from permitted evidence or not at all; no reply in a thread whose subject no readable message shows.
- **X4:** a proposal is checked against A32 at the moment of acting, the executor's journal included; and whether a reply may be threaded without its subject passing through a model (A33).
- **The owner's restoration,** the only thing that lifts any of this.
