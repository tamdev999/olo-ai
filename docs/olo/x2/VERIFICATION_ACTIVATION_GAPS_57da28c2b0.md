# X2 activation boundary, missing information and gaps (A1–A19): verification of 57da28c2b0

**Result:** Fable's rulings A1–A19 are built under the product policy of 2026-12-20, and verification cases 68–109 are each demonstrated. The one exception is the clock's own firing, which is not built: cases 74–79 show which commitments it may fire for. The full Linux suite, the architectural checks and the three Hindsight stub probes pass.

- **Candidate:** `57da28c2b00f557c27ebb3e1cc44d8ae98523ee4` on X2, local, one commit on the baseline `3e138d599b` (published acceptance `a349503707` plus the local documentation amendment).
- **Date:** 2026-12-20 (UTC).
- **Spend and publication:** no live or paid model call, no production activation or change, no real mailbox. Messages are synthetic; model answers came from typed doubles, loopback endpoints or the probes' stub. Nothing was pushed or tagged.
- **Scope:** nothing schedules `olo.waits.tend`, discovery, the writer or the clock. No preparation and no executor change.

## What changed

| Part | Where |
|---|---|
| The boundary record, its owner approval, and which signals are historical (A1–A3, A6) | `olo/boundary.py` |
| The "not asked" decision, by code; nothing decided for a source not activated | `olo/discovery/passes.py`, `effects.py` |
| The approved retry policy, the waits and their events, lost sources (A7, A15, A18, A19) | `olo/waits/policy.py`, `records.py` |
| What a signal lacks and whom that concerns | `olo/waits/missing.py` |
| Retries, the quiet period, unresolved, reopening (A8, A9, A14) | `olo/waits/tend.py`, `retrieval.py` |
| Gaps: matching and discovery passes, timeline, recall, health, the operator's review (A10–A13, A17) | `olo/waits/gaps.py`, `health.py`; `olo/promises/`, `olo/discovery/`, `olo/memory/timeline.py`, `recall.py`, `olo/health.py`, `olo/hermes_plugin/cli_operator.py` |
| A gapped party's own decision record | `participant_evidence`, `olo/discovery/evidence.py` |
| Validated answers used again (A16) | `olo/models/answers.py` |
| The build that answered, in triage decisions and commitment outcomes | `olo/models/generative.py` and its callers |
| The clock's eligibility (A6) | `due_commitments`, `olo/memory/business_commitments.py` |
| A record says when Gmail stated no message time | `olo/adapters/gmail.py`, `gmail_full.py` |
| Specification | Sections 3, 5, 6, 7, 9, 10 and 11, and the amendments register |

New tables, all append-only: `source_activations`, `wait_policies`, `information_waits`, `information_wait_events`, `source_losses`, `participant_evidence`, `model_answers`, `commitment_unknown_promises`. No existing table changed.

## Cases

Tests are named without their `test_` prefix. A = `tests/olo/test_x2_boundary.py`, B = `tests/olo/test_x2_waits.py`, C = `tests/olo/test_x2_gap_isolation.py`.

| Case | Test |
|---|---|
| 68. A mailbox with history opens nothing | A `68_activation_over_a_mailbox_with_history_opens_nothing` (no model call, no probability, no dismissal) |
| 69. The same memory as with no boundary | A `69_history_is_remembered_exactly_as_without_a_boundary` (commitments, timelines, projected documents and the bank's contents compared whole) |
| 70. A reply on a historical thread | A `70_a_reply_on_a_historical_thread_opens_one_item_with_its_history` |
| 71. Backfill arriving after activation | A `71_a_backfilled_message_opens_nothing_and_is_written_and_replayed` |
| 72. No establishable time | A `72_a_message_whose_time_is_not_stated_is_asked`, `72_a_calendar_revision_without_its_update_time_is_not_historical`; strictly before: `a_message_at_the_very_instant_of_the_boundary_is_work` |
| 73. A content upgrade of history | A `73_a_content_upgrade_of_history_reruns_the_writer_alone` |
| 74. Due after the boundary | A `74_history_due_after_the_boundary_is_due_once` (eligibility) |
| 75. Due before it | A `75_history_due_before_the_boundary_never_fires_and_is_shown_as_that` (eligibility) |
| 76. M7 for a later message | A `76_a_later_message_from_them_is_never_jevs_alone_to_dismiss` |
| 77. The due time moved | A `77_a_later_message_that_moves_the_due_time_makes_it_due` (eligibility) |
| 78. Settled after its due time | A `78_one_settled_by_a_replay_after_its_due_time_is_due_once_and_late`, `78_one_unsettled_across_its_due_time_is_late` (eligibility) |
| 79. Unsettled or unsupported | A `79_an_unsettled_or_unsupported_one_is_not_due_until_settled` (eligibility) |
| 80. The ceiling | B `80_at_the_ceiling_the_wait_is_unresolved_retries_stop_and_later_writers_go_on` |
| 81. Arrival afterwards | B `81_what_arrives_after_all_closes_the_record_and_is_written_and_replayed` |
| 82. A model outage past the ceiling's time | B `82_a_model_outage_past_the_ceilings_time_leaves_the_message_owed` |
| 83. An unresolved promisee | B `83_an_unresolved_promisee_leaves_the_others_untouched` |
| 84. The boundary moved earlier; unapproved refused | A `84_a_boundary_moved_earlier_by_the_owner_owes_the_work_question` |
| 85. A second source | A `85_a_second_sources_history_opens_nothing_and_leaves_the_first_alone` |
| 86. Covers no one | B `86_an_unresolved_signal_covers_no_one`, `86_neither_does_one_whose_audience_is_undetermined` |
| 87. The next passes carry the gap | B `87_the_next_passes_of_that_person_carry_the_gap_and_no_one_elses_do` |
| 88. Jev cannot dismiss; triage can | C `88_jev_cannot_dismiss_across_a_gap_and_triages_explicit_answer_can` |
| 89. "As promised" | B `89_a_reference_to_a_promise_olo_has_no_record_of_changes_nothing` |
| 90. A gap is not unsettled | B `90_a_gap_is_not_unsettled`, `90_the_timeline_marks_it_at_its_position_and_opens_to_no_content` |
| 91. The gap disappears after the replay | B `91_the_gap_ends_only_once_what_arrived_is_decided_written_and_replayed` |
| 92. Twenty retries, no model call | B `92_twenty_retries_make_no_model_call` |
| 93. Never asked again; one call on an upgrade | C `93_an_unchanged_signal_is_never_asked_about_again` |
| 94. Provider unreachable | B `94_a_source_that_cannot_answer_never_ends_the_wait` |
| 95. The count before the least time | B `95_enough_absences_too_soon_do_not_end_the_wait` |
| 96. A model outage during the wait | B `96_a_model_outage_during_the_wait_changes_neither_count_nor_state` |
| 97. Source lost; unapproved refused | B `97_only_the_owner_declares_a_source_lost` |
| 98. Malformed, refused, valid | C `98_only_a_validated_answer_is_kept`, `98_an_answer_discovery_refuses_is_not_kept` |
| 99. The basis moves before the answer is applied | C `99_an_answer_whose_basis_moved_is_discarded_and_asked_once_more` |
| 100. A build change | C `100_a_new_build_alone_asks_nothing_and_each_decision_names_its_own` |
| 101. Alice's gap, Bob not party to it | C `101_the_shared_request_and_bobs_are_the_same_with_her_gap_as_without` (whole requests equal) |
| 102. Jev beyond the threshold | C `102_nothing_is_dismissed_until_her_pass_answers_outright` |
| 103. The shared record and the handoff reason | C `103_the_shared_record_and_the_reason_name_no_gap_and_hers_does`, `103_with_items_of_her_own_the_shared_record_is_as_without_a_gap`, `103_a_merged_handoff_carries_the_generic_reason_at_most` |
| 104. A hidden recipient | C `104_a_hidden_recipients_gap_reaches_their_pass_alone` |
| 105. Undetermined audience, six days | B `105_an_undetermined_audience_is_unresolved_after_six_quiet_days`, `105_the_final_evaluation_finds_what_has_just_settled` |
| 106. A relevant record on day five | B `106_a_relevant_record_that_settles_nothing_starts_the_period_again` |
| 107. A failed identity run | B `107_a_failed_identity_run_suspends_the_period`, `107_so_does_an_unavailable_source` |
| 108. The fifth, not the fourth | B `108_the_fifth_absence_on_schedule_ends_it_and_the_fourth_does_not` |
| 109. An outage across a slot | B `109_an_outage_across_a_slot_uses_none` |

## Beyond the cases

- **On a real Hindsight 1.2.1 with the stub model** (isolation probe, new check 11): while a message to Gina could not be read, her commitment was still recalled, beside one marker. No one else had a marker, and hers went once the content was decided and written.
- **Random conversations.** Messages to two people arrived in random order, half of them without their content at first, across a random boundary, with retries in between. Once everything had arrived, the commitments were those of the same messages read in order, no gap or open wait was left, and no item was opened. 240 of 240 passed. Earlier runs failed in 1 of 60 and 8 of 240 conversations. In those the scripted reader let a message repeat, or take back, a promise that was no longer open, which the matching request rules out. With the reader corrected the same conversations pass, with no change to Olo's code. The script is not committed.
- **Mutation.** 41 guards were broken in turn. The tests as first written caught 36, one of them after its break, at first invalid code, was redone. Tests were added for the other five, and each is now caught.
- **Found and corrected while testing:** a message its source always fails on held up that source's other retries; a damaged stored copy was fetched again without being repaired; content the owner purged would have been fetched back.

## Checks

| Check | Result |
|---|---|
| Full Linux suite on the candidate, fresh checkout, 6 workers | 167 files: 3,238 passed, 0 failed, 2 skipped, in 429.5 s; log SHA-256 `486438b2c2d9b3f36bb2386e117a1c6c80106282a0103a8b0749e8d8839bea7b` (not committed) |
| Committed-tree checks | Untracked files 0; `check_removed` 0 findings; `check_wording` 0 findings; `tests/olo/test_build_checks.py` 35 passed |
| Core boundary | `check_core_diff.sh`: no Hermes core change; `olo/executor/` unchanged |
| Changed files | Code health 0 blocking and 0 advisory against the baseline. Ruff: only the ten quoted annotations `olo/adapters/gmail.py` already had |
| `scripts/check --commit` | Exit 1, as for the accepted `89ef80efcb`: the same seven failing checks (footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff, health 242 blocking and 7 advisory against `main`) |
| Isolation probe, real disposable Hindsight, stub model | 15 of 15 PASS: [`hindsight_isolation_stub_57da28c2b0.json`](hindsight_isolation_stub_57da28c2b0.json) |
| Derived-memory probe | 20 of 20 without FAIL: [`hindsight_derived_stub_57da28c2b0.json`](hindsight_derived_stub_57da28c2b0.json) |
| Asynchronous probe | 22 of 22 without FAIL: [`hindsight_async_stub_57da28c2b0.json`](hindsight_async_stub_57da28c2b0.json) |

The probes' `usd` figures are the stub server's own token accounting; no model was called.

## Existing tests changed

No assertion about accepted behaviour was relaxed.

- **Fixtures:** the synthetic businesses' sources are activated by their owner, before every message. Without that nothing would be decided (A1).
- **Typed doubles:** they answer the work question when told of a gap (A13). The loopback writer's matching reply has the new `unknown_promise` field, and its prompt version is `olo-promise-match/2`.
- **What waits on a person (I13):** the tests in three files that list every category now include `information_gaps`.

## Readings for review

1. **No approved boundary means not activated.** The rulings do not say what happens before one is approved. Nothing is decided, so a missing approval cannot open work from history. Case 69's "run with no boundary" is shown as a boundary before every message.
2. **The business's first source stays first.** A1's "never earlier than the business's first" is kept in both directions: the first source's boundary cannot be moved past another's until that one is moved.
3. **History's promise question is asked by the writer.** A3's decision uses no model; C11 owes the writer unless the question was conclusively "no".
4. **R3 is kept beside A7.** Evidence that content is gone still lets the message be judged on its metadata at once. The content is still asked for on the schedule, and still holds back later writers until it arrives or is unresolved.
5. **A party with a gap always has a pass of their own,** also on a message to them alone. That costs one more triage call for each such message, and keeps the shared request identical in every case.
6. **The matching pass runs for a counterparty with a gap though there is no commitment to show** (C4, A12). With neither, a reference to an unknown promise is not looked for.
7. **An undetermined message is never Jev's alone to dismiss:** what it lacks is its own audience, and no participant's pass can speak for it.
8. **An undetermined message records no outcome at all** (A10). Until now, one that nothing called the writer for was recorded as such.
9. **Content the owner purged** ends its wait at once, is never fetched back, and is not escalated. The rulings do not mention a purge.
10. **Restating an item's statement (E4)** does not reuse answers: A16's basis is a signal, and a restatement concerns an item.
11. **"Late"** (A6) is marked when the due time was recorded, or the counterparty settled, after it had passed. A commitment that becomes eligible only because the owner moved a boundary earlier is not marked.

## Unresolved choices (product owner)

- **How far A13 reaches.** Built as ruled: any gap, however old, sends all of that counterparty's later mail to triage. The alternative is to count only gaps since activation. Fable recommends accepting it as built.
- **A model budget for historical commitments.** The scope is the configured backfill. Each historical message the business sent costs at least one extraction, and today only the daily generative budget bounds it.

## Remaining obligations

- **Increment 6, the clock's firing:** cases 74–79 verified by firing. Once for each commitment and due time, never for one due before activation, once and marked late for one settled after its due time.
- **Increment 6, the scheduled run:** call `olo.waits.tend` before discovery, with each source's retriever, whether or not a model or a budget is available. Until then nothing is retried.
- **Before any source is activated:** commands for the owner to approve a boundary and the retry policy, and to declare a source lost or back. The functions exist and refuse anyone but the bound owner; A19's values are in the specification and must be approved into the record.
- **Live verification, when authorised:** two requests are new or changed, `olo-promise-match/2` and `olo-triage-participant-gap/1`, and no real model has answered either. Their quality belongs to the labelled evaluation.
- **X3 and X4:** insufficient context never justifies a speculative action (specification, section 7).
- **Cost:** finding a counterparty's gaps reads and verifies each of their messages, so it grows with their record (known limitation).
