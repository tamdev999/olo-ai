# X2 work items remediation: verification of e6b08f56ad

**Result:** both reviews' established defects in `c45d7d9c12` are reproduced and corrected, and Fable's rulings P1–P5 and T1–T6 are built and written into the specification. The full Linux suite and the architectural build checks pass.

- **Candidate:** `e6b08f56ad68020ddfbd6cfba009793217342b67` on X2, local. It is one commit on baseline `b22130b089`, which is `c45d7d9c12` plus its verification record.
- **Date:** 2026-12-17 (UTC).
- **Spend and publication:** no model spend and no production change. Nothing was pushed or tagged. `origin/X2` is unchanged at `01ed3646fd`.
- **Still excluded:** Jev, generative triage, commitment writing, clock integration, preparation, proposal processing and executor changes. `olo/executor/` is untouched.

## Defects corrected

| Finding | Correction |
|---|---|
| Neon technical B1, architectural NB1: a merged item's signals, positive links and identified addresses were lost to its survivor | `items.merged_tree` gives the item and every item merged into it, at any depth. The survivor reads its signals (`_item_signals`, `shared_signals`, links, window, restatement) through that tree. `merge` copies the absorbed item's identified addresses, and refuses a merge if one address is identified as two contacts. Nothing is moved. Storage stays append-only and the answering index unchanged. `attach` refuses to take an answer held outside the item's tree, where before it ignored the insert silently |
| Neon architectural B2, technical B2: reconsideration skipped the passes, and Jev could dismiss a finished item's signal | `passes._reconsider` keeps the answering item but runs the participant and shared passes on the signal as it now is. The answering item is excluded from its own candidates. Confirmed matches are informed or stopped safely (M3, M4, K4). An equal-audience answering item may merge through selection while the answering item keeps its audience (R5, S1). Jev's no-work answer is refused whenever dismissal is not allowed, inside the shared pass |
| Neon technical B3: transitive or repeated merges crashed the decision, and malformed typed answers raised | Merges are written between each pair's current survivors: a chain, repeat or reversal is written once. Every answer type has a table of field shapes, and an answer that fails it is no answer: `undecided`, nothing written |
| Neon technical B4: a message whose other record's identity failed was decided on an incomplete audience | `signal_audience` returns no audience while any record of the message has identity pending or failed |
| Neon architectural B1: provider state was read from the highest version row | The record line reads `olo.ledger.held_state`: the current holder's current state, recorded since the latest change of counterparty |
| Neon technical M1 (blocking under T5): the answering item's version was not in the stale check | `Effect.prior` records the answering item and its version when judged. `apply` refuses (stale) if either moved on |
| Neon architectural NB2: undetermined and hidden items could take preparation statuses | `transition` lets them only be handed off, done or dismissed |
| Neon architectural NB3: relative days counted elapsed hours | Days count calendar dates in the business's time zone |

## Fable's rulings built

- **P1–P5.** `candidates._shown_records` states a linked record with no counterparty in `Context.records` under P1's table, testing the audience kind. Who is on the record comes from the newest revision of its provider object, read through a new neutral function, `olo.ledger.newest_revision`. It dispatches by record type, and Calendar's reader, `calendar_commitments.newest_revision`, finds the revision by provider key and provider time. A missing, unreadable, unprocessed, ambiguous, pending or failed newest revision withholds the record (P2). So does a Calendar deletion stub, which omits attendees. The state comes from `held_state` (P3), and the line gives type, opaque reference, status and current time only (P4). The record's ID still links (K2), and restatement never uses it (P5). The provider-record stage's own record of a revision (`signal_resolution.commitment_id`) now also links a signal to its record, so a revision that changed only attendees still names its record.
- **T1–T6.** An undetermined or hidden item whose signal now has another kind is matched in that decision. The new audience is written first, then any merge, informs and stops, in one transaction (T1, T2). An equal-audience answering item merges with it, and S1 selects among several. A different audience is informed. "No work" never closes an unfinished item, and a finished one merges nothing (T3). `merge` follows T4:
  - a handoff on either item stands, and only a safe stop's neutral reason crosses items, so no reason reaches an expanded audience (E1);
  - a finished survivor of an unfinished item becomes open;
  - a handoff made only because identity was unknown ends on identification.

  T5 is met by the checks above. T6: `decision_owed` adds a change of audience kind on a signal an undetermined or hidden item answers to olo.canonical's triggers, and `discover` uses it.
- **Specification:** section 6 (Processed once, Candidate gathering with P1–P5, Work items, W5–W7, Audience kinds, and a new "Reconsideration and K3 matching" with T1–T6); section 11 (verification entry, carry-forward note, amendments register).

## Reproduction on c45d7d9c12

The committed test file `tests/olo/test_x2_discovery_remediation.py` (39 tests, 55 cases) was run against the tree of `c45d7d9c12`: **49 failed, 6 passed**.
- **Neon's defects** fail on behaviour or crash. Examples:
  - Bob's context showed Carol's late slot ("set for Wednesday 20 January 2027");
  - the restatement request held `"signals": []`;
  - no pass ran on the Bcc upgrade;
  - Jev's dismissal was `decided`;
  - merge chains raised `MergeRefused`;
  - malformed fields raised `TypeError` and `AttributeError`;
  - the failed-sibling message had a `parties` audience;
  - a handoff-only item was allowed to prepare;
  - "today" was given for yesterday.
- **The P1–P5 cases** fail because the behaviour did not exist: no `Context.records`, no `held_state`.
- **The six that passed there** are cases where the old behaviour already matched: K3 with no match, undetermined to none with no link, a signal waiting for a blocked item, two notices linked by a withheld record, one malformed field, and one date direction.

On `e6b08f56ad` all 55 pass.

## Fable's 16 verification cases

| Case | Test | Observed |
|---|---|---|
| Event with Alice and Bob in their shared context | `test_an_event_with_alice_and_bob_is_stated_in_their_shared_context` | "calendar.event ‹id›: scheduled for Friday 15 January 2027 at 20:00…", with no address, name, organiser, count, title or provider key |
| Attendee-only revision replaces Bob with Carol | `test_an_attendee_only_revision_moves_the_record_out_of_bobs_contexts` | No new record version. Absent from the context serving Alice and Bob; stated to Alice and Carol |
| Email to Alice and Bob linking Alice's event, or Alice and Carol's | `test_an_email_to_alice_and_bob_states_no_record_bob_is_not_on` | Neither stated, and the record ID appears nowhere in the gathering |
| Record held by Alice never in a shared context | same test | Absent from the Alice-and-Bob context. Alice's own email states it in her one-party context |
| "None" signals, undetermined and hidden | `test_signals_with_no_party_see_only_records_with_none_and_undetermined_or_hidden_none` | A notice sees only the record of an event with no outside party. Undetermined and hidden signals see none, in shared and participant contexts |
| Several parties, then Alice, then others | `test_a_record_passing_from_several_to_alice_to_others_states_only_the_current_state`, `test_no_state_since_the_last_change_of_counterparty_states_nothing` | Only the slot recorded since the last change. With no state since that change, omitted, never "no stated time" |
| Late, unprocessed, ambiguous, failed, unreadable newest | `test_a_late_newest_is_ignored_and_any_other_doubtful_newest_withholds` (6 cases, including a deletion stub) | Late ignored; each other case withholds |
| Two notices linked through a withheld record | `test_notices_linked_through_a_withheld_record_are_candidates_without_its_contents` | Candidates; no request holds the record or its time |
| Ambiguous message settles beside Alice's item | `test_settling_beside_alices_item_merges_in_that_decision` | Merged in that decision; no third message |
| Each item opened first: survivor, blocking, restatement inputs | the test above, and `test_the_undetermined_item_opened_first_survives_blocked_and_is_restated_from_both` | The earlier item survives. Alice's keeps its statement unblocked. The identified item stays blocked and is restated from both items' signals, never from either old statement |
| Different audience, no match, several equal, M4 stop | `test_a_different_audience_is_informed…`, `test_with_no_match…`, `test_of_several_equal_matches…`, `test_the_identified_items_signal_stops_a_shared_item_safely` | Informed; alone, no request; selection names the one merged and the other is informed; stopped with the neutral reason |
| Finished with unfinished; a safe stop survives | `test_a_finished_and_an_unfinished_item_merge_into_an_unfinished_one`, `test_a_handoff_survives_the_merge_and_no_private_reason_crosses_items` (2 cases), `test_an_identity_handoff_ends_once_identity_is_known` | Unfinished; the handoff stands, with the neutral reason for a safe stop and an empty reason for a private one; the identity handoff ends |
| Undetermined to parties, to none with and without a link; hidden to parties; the T6 Bcc case | the K3 tests above, `test_undetermined_to_none_merges_only_with_a_linked_notice` (2 cases), `test_hidden_to_parties_when_the_messages_other_record_names_a_visible_party`, `test_a_bcc_recipient_found_to_be_the_business_makes_the_decision_owed` | Merged or alone as T3. In the T6 case `canonical.owed` is None and `decision_owed` says "audience kind changed"; Bob's item merges |
| Judge failure, crash, blocked candidate, concurrent change | `test_a_failure_or_crash_writes_nothing_and_a_retry_succeeds`, `test_a_blocked_candidate_makes_the_identifying_decision_wait`, `test_a_concurrent_change_to_the_answering_item_makes_the_judgement_stale` | Nothing written at any of the crash points; `waiting`; `stale`. Each retry succeeds |
| Old statement in no request; restatement failure | `test_the_old_statement_of_an_identified_item_reaches_no_request`, the "opened first" test | In no request; the item stays blocked and the merge stands |
| Signal arriving before restatement | `test_a_signal_arriving_before_restatement_waits_then_joins_without_a_duplicate` | Waits, then answered by the restated item; no new item |

"Hidden to parties" is shown through the message's other record: a metadata record never carries Bcc, so a hidden kind is known only from content, and the visible party here is the metadata's Cc.

## Checks on e6b08f56ad

| Check | Result |
|---|---|
| Full Olo suite, Linux, from a git checkout of the SHA (6 workers) | 155 files, **2,883 passed, 0 failed, 2 skipped** (353.6 s) |
| Committed tree: untracked files; `check_removed`; `check_wording`; `test_build_checks` | 0; 0 findings; 0 findings; 35 passed |
| `scripts/check --commit` | Identical to `c45d7d9c12`'s output apart from one more file counted: footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff (469) and health (242 blocking, 7 advisory) fail as before, all pre-existing |
| Ruff, code health on the change | Clean; 0 blocking |
| Core diff since `c24a7c713c` | Nothing outside `olo/`, `tests/olo/`, `docs/olo/` and the other allowed paths |

## Deviations

1. **One existing test changed for a ruling.** `test_two_ambiguous_messages_stay_separate_then_match_once_settled` now expects the second settled message to merge in its own decision (T1), where it needed a third message before.
2. **Linking by the provider-record stage's own record.** A record is also linked to a signal through `signal_resolution.commitment_id`, which the Calendar stage writes for every revision it records, including one that changed only attendees. Without it, P1's "may appear in one serving Alice and Carol" could not hold for an attendee-only revision.
3. **P3 applied to every record.** P3 applies to records with a counterparty too (an earlier period under the same holder is history).
4. **A deletion stub withholds.** Google omits its attendees, so who is on the event cannot be read from it.
5. **Selection on reconsideration.** Selection decides only merges; the answering item stays the signal's whatever selection names (W6). An item it names that is not merged with the answering item is informed.
6. **`operator_links` unchanged.** An item merged into another keeps its own links, reachable through `merged_tree`.

## Outstanding integration obligations

All of these are carried from the first record unless stated:
- **W8:** due-signal identity (the clock).
- **X3:**
  - M6 recipients;
  - E5 sessions and transcripts;
  - E2 and E7 for preparation;
  - M5's handoff of a withheld signal that still needs a response;
  - Bcc isolation in handoffs;
  - markers in comments, proposals and transcripts;
  - proposals keyed by item and version and checked with `usable`.
- **E6:** work items in timelines and memory.
- **The integrated discovery run:**
  - scheduling signals by `decision_owed` (new);
  - retrying `waiting` and `undecided` signals;
  - restating blocked items with retry;
  - obligation 3 (promise check);
  - obligation 5 (every wait for content ends, with the backfill decision);
  - obligation 6 (a failed settlement counted as undecided; such a message now receives no decision on any record).
- **K3:** the operator's single view of an undetermined item and its identity question.
- **Jev and triage:** they replace the typed doubles.
- **Architect decisions still open:**
  - how a commitment made to several participants is recorded;
  - how the provider-record store stops taking its shape from calendar events. P2's revision reader exists for Calendar only, the one record type built.
