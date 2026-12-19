# X2 commitment writing: verification of 5155abecda

**Result:** Fable's rulings C1–C14, with clarifications C15–C19 and C19.1–C19.5, are built. All 46 verification cases are demonstrated, cases 17 and 41 as far as the clock's eligibility rule: the clock's own firing is carried forward. The full Linux suite, the architectural build checks and the three Hindsight stub probes pass on the candidate.

- **Candidate:** `5155abecdaeb7eec580f18b74eecee86ee588f7a` on X2, local. It is one commit on `58f5ae3087`, the published acceptance of increment 3.
- **Date:** 2026-12-18 (UTC).
- **Spend and publication:** no live or paid model call and no production change. Every message is synthetic, and every model answer came from a typed double or a loopback endpoint. Nothing was pushed or tagged.
- **Scope exclusions unchanged:** scheduled discovery, clock execution, preparation, executor changes and real-mailbox processing. `olo/executor/` is untouched. Nothing schedules the writer.

## What was built

| Part | Where |
|---|---|
| Shared extraction and a matching pass per counterparty, over the existing generative-model seam (C2, C4) | `olo/promises/requests.py`, `passes.py` |
| When the writer is owed, what it waits for, what a late change replays (C6, C9–C11, C14, C17–C19) | `olo/promises/order.py` |
| A commitment as of a message (C16, C19.1) | `olo/promises/chronology.py` |
| One outcome, its stale check and its replay obligations, in one transaction (C12, C13, C19.3, C19.4) | `olo/promises/effects.py`, `records.py` |
| One signal's run, and every owed one in message-time order (C19.5) | `olo/promises/stage.py` |
| Health: outcomes owed and the oldest, failures, replays, unsettled counterparties, promisees not recorded | `olo/promises/health.py`, read by `olo/health.py` |
| `retracted`, a version's outcome and restored version, unsettled counterparties, the clock's eligibility rule | `olo/memory/business_commitments.py`, `schema.py` |
| Direction recorded with each decision, and a change of it as a trigger (C10) | `olo/canonical.py` |
| Unsettled commitments withheld from discovery, still barring Jev (M7) | `olo/discovery/candidates.py` |
| Unsettled commitments not projected and their documents kept; retracted ones retired | `olo/memory/documents.py`, `olo/projection.py` |
| Specification amendments | Sections 4, 5, 6, 9 and 11, and the amendments register |

## Fable's 46 cases

Tests are in `tests/olo/test_x2_promises.py`, named without their `test_` prefix.

| Case | Test |
|---|---|
| 1, 6 | `a_promise_to_two_people_is_two_commitments_with_one_source`; `no_text_returns_from_a_matching_pass`; on the wire, `the_real_writer_extracts_once_and_matches_each_person_alone` (`test_x2_promise_models.py`) |
| 2 | `cannot_tell_gives_every_visible_person_a_commitment` |
| 3 | `a_promisee_outside_the_audience_is_refused` |
| 4 | `a_blind_copy_beside_others_is_never_a_promisee` |
| 5 | `a_signal_with_no_visible_party_records_nothing`; `an_undetermined_signal_is_written_once_identified` |
| 7, 8 | `a_later_message_changes_only_its_own_audiences_copies` |
| 9, 18 | `when_the_writer_is_called_for` |
| 10 | `the_writer_runs_on_content_and_never_on_metadata` |
| 11 | `a_second_decision_that_changes_nothing_writes_no_version` |
| 12 | `a_matching_answer_must_account_for_every_commitment_once` (4 faults) |
| 13, 28 | `a_kept_promise_is_not_made_again_by_a_rerun` |
| 14 | `a_party_who_leaves_loses_the_commitment_and_one_who_joins_gains_by_the_writer_only` (leaving is simulated: see Choices, 3) |
| 15 | `a_message_found_to_be_the_counterpartys_retracts_its_promise_without_a_model` |
| 16 | `a_disagreeing_update_returns_the_commitment_to_its_previous_state` |
| 17 | `a_retracted_commitment_is_no_candidate_never_due_and_its_document_is_retired`; probe 9 |
| 19, 40 | `a_crash_at_each_write_leaves_nothing_and_the_retry_writes_once` |
| 20 | `a_failure_for_one_person_writes_nothing_for_anyone` |
| 21 | `a_change_while_the_writer_works_makes_its_effect_stale` |
| 22, 31 | `a_later_message_waits_while_an_earlier_one_is_unsettled` |
| 23 | `a_reply_the_executor_sent_is_read_from_the_collected_message` (simulated as the collected message) |
| 24, 25 | `an_unresolved_promisee_is_listed_and_gains_a_commitment_when_identified` |
| 26 | `a_change_no_longer_supported_is_undone` |
| 27 | `an_unsupported_change_a_later_message_overtook_writes_nothing` |
| 29 | `a_flipped_judgement_retracts_nothing_unless_the_matching_pass_says_so` |
| 30 | `a_retracted_commitment_stays_retracted_and_a_found_again_promise_is_new` |
| 32 | `an_earlier_message_whose_identity_is_not_settled_holds_nothing_back` (pending, failed) |
| 33 | `a_late_promise_a_processed_message_kept_ends_kept` (2 variants); `a_processed_message_whose_writer_was_never_evaluated_is_replayed_too` |
| 34 | `a_late_message_that_changes_nothing_replays_nothing` |
| 35 | `a_replay_runs_each_later_message_once_in_order_and_resumes_after_a_stop`; a crash inside a replay, the test for cases 19 and 40 |
| 36 | `a_late_update_is_judged_as_of_its_own_time` |
| 37 | `a_replayed_effect_already_current_writes_nothing` |
| 38 | `a_replay_for_one_person_leaves_anothers_commitments_alone` |
| 39 | `a_write_outside_the_replays_counterparty_is_refused` |
| 41 | `a_due_commitment_does_not_fire_while_unsettled` (eligibility and identity; firing is the clock's) |
| 42 | `unsettled_commitments_reach_no_discovery_context_yet_bar_jev` |
| 43 | `an_unsettled_commitment_is_withheld_from_memory_and_returns`; probe 9 |
| 44 | `a_new_message_waits_for_the_replay` |
| 45 | `a_correction_of_the_late_message_replays_again_only_if_it_changes_something` |
| 46 | `two_late_messages_are_settled_by_one_run_of_each_later_one` |

## Beyond the inventory

- **Arrival order.** A five-message conversation with two people — two promises, one moved, one kept for one person only, one taken back — must end in the same commitments whatever order it arrives in. Eight orders are in the suite, each settled as messages arrive and only at the end. All 120 orders, both ways (240 runs), passed on the same code from the session's scratch folder.
- **What that check found.** A message that changes a promise can be processed before the message that made it, and then records the promise itself. The first version of the writer left two records of one promise. C7 already decides it, and the request now says so: the promise belongs to the earlier commitment, and the later record is "not in the message".
- **Mutation.** Each of 31 guards was broken in turn. 28 were caught at once. Two more were caught after tests were added for them (`a_late_update_a_later_one_overtook_does_not_stand`, `a_record_made_in_place_of_a_promise_not_yet_received_ends_retracted`). The last, that a retracted commitment is not shown, changes nothing the writer can produce: a retracted commitment has no standing version. It is kept as a second line of defence.
- **A leak closed.** The counterparty-scoped reader opens the source of any commitment on that person's timeline. A person no longer on a message would have kept a retracted commitment pointing at it. Such a version is now its own original.

## Checks

| Check | Result |
|---|---|
| Full Linux suite on the candidate, fresh checkout, 6 workers | 162 files: 3,092 passed, 0 failed, 2 skipped, in 376.1 s; log SHA-256 `2c3e26f8c38084df7b59bfbd59dbc69be40ba4a16a5512293d48afc95e64d355` (not committed) |
| Committed-tree checks | Untracked files 0; `check_removed` 0 findings; `check_wording` 0 findings; `tests/olo/test_build_checks.py` 35 passed |
| Core boundary | No Hermes core file changed; `olo/executor/` unchanged |
| Changed files | Ruff clean; code health 0 blocking and 0 advisory against `58f5ae3087` |
| `scripts/check --commit` | Exit 1, as for `72f004ccd1`: the same seven failing checks (footguns 40, shebangs, no-tmp, lazy-deps, blob-size, ruff, health 242 blocking and 7 advisory against `main`); 360 files measured instead of 348 |
| Isolation probe, real disposable Hindsight, stub model | 13 of 13 PASS: [`hindsight_isolation_stub_5155abecda.json`](hindsight_isolation_stub_5155abecda.json). New probe 9: an unsettled commitment's document stays on the server unchanged and is not recalled; settled, its new form replaces it and no earlier fact remains; retracted, it is gone (HTTP 404) |
| Derived-memory probe | 20 of 20 without FAIL (16 PASS, 4 DEMONSTRATED): [`hindsight_derived_stub_5155abecda.json`](hindsight_derived_stub_5155abecda.json) |
| Asynchronous probe | 22 of 22 without FAIL (21 PASS, 1 DEMONSTRATED): [`hindsight_async_stub_5155abecda.json`](hindsight_async_stub_5155abecda.json) |

The probes' `usd` figures are the stub server's own token accounting; no model was called. Their servers, database and working directories were removed afterwards.

## Choices for review

1. **A writer that nothing called for is recorded as an outcome** (`not_required`). C19 replays later signals that already have an outcome. A message judged to make no promise while nothing was open has had no run, so without a record case 33 would fail in its most ordinary form.
2. **What later messages made of a stand-in record is set aside by rule.** As of their time, nothing had made that record (C19.1), so the model is not asked.
3. **No present path removes a party from a message:** settled associations are permanent (section 6). C9's rule for a party who leaves is built, needs no new decision, and was verified by editing the recorded participants.
4. **An ambiguous message holds nothing back,** like a pending or failed one: its participants are not known.
5. **A day is due by its end** in the business's time zone, and a time with no offset is read in that zone.
6. **Matching is not asked when there is nothing to compare:** with no commitment to show, every promise is new.
7. **Discovery's stale check now covers the open commitments shown and whether there is open work.** Otherwise a judgement made just before a commitment became unsettled could still be written.

## Known limits

- **C19.1 read literally.** A replayed effect that equals the current state writes nothing, even when a *later* message's version made it current. If that later message then loses its support, the replayed message's own support is not on record, and the commitment could reopen. This needs a writer that answers the same message differently on a replay. Closing it would mean recording the support, which is the architect's to decide.
- **C18 can hold a person's commitment writing back indefinitely.** An old message waiting for content that never arrives blocks every later message to its participants. Health shows the count and the oldest. How such a wait ends is the open backfill decision.
- **Extraction and matching quality is not measured.** The doubles answer as told; no real model has been asked.

## Remaining obligations

- **Scheduled run:** call `olo.promises.settle_owed` after discovery's decisions.
- **Clock:** fire due signals from `due_commitments`, once for each commitment and due time (cases 17 and 41, W8).
- **X3:** preparation contexts must withhold unsettled commitments.
- **Quality:** extraction and matching on labelled material, with a real model.
- **Live check:** the two new requests against the real provider, when authorised.
- **Product owner:** whether a late or backfilled promise whose due time has passed may open work. It joins the open backfill decision.
- **From earlier increments, unchanged:** `ACCEPTANCE_X2_STAGE2_INC3.md`.
