# X2 work items and candidate gathering: verification of c45d7d9c12

**Result: the work-item and candidate-gathering foundations are built to Fable's two sets of rulings.**
- **Rulings:** W1–W8 and M1–M8, plus the follow-ups S1–S3, E1–E7 and K1–K5.
- **Specification:** both sets are written into section 6, with the section 11 records.
- **Requirements:** every W, M, S, E and K requirement that can be shown before Jev, triage, the clock and preparation exist is demonstrated through Olo's own paths. The evidence is deterministic typed judge doubles that record every model request.
- **Checks:** the full Linux suite and the architectural build checks pass.

- **Candidate:** `c45d7d9c1251e6509ed1e22302f098784a73e2b5` on X2, local. It is one commit on baseline `01ed3646fd`, the accepted Stage 2, increment 1.
- **Date:** 2026-12-17 (UTC).
- **Spend and publication:** no model spend, no production change; nothing pushed or tagged.
- **Not built (excluded by the mandate):** Jev, generative triage, the commitment writer, clock integration, preparation, proposal processing and executor changes.

## What was built

All of it is in a new package, `olo/discovery/`, with a facade. `olo/store.py` gains two lines: the migration adopts the new tables.

| Module | Rulings | What it does |
|---|---|---|
| `audience` | K1, M1, M3, S3, K3–K5 | Derives a signal's audience kind and members from its message's combined dispositions. The kinds are `parties`, `none`, `undetermined` and `hidden`; a signal with pending or failed identity has no kind. `reach` decides what a signal may do to an item: answer it, inform it, stop it safely, or nothing. `equal_audiences` is the merge test |
| `items` | W1–W3, W6, W7, M4, M5, E1–E5, K3 | Each item has an opaque permanent `wi_` ID. Opening is unique per canonical signal, and at most one item answers a signal; both are database constraints. Versions are append-only (triggers refuse updates and deletes), and each version keeps its audience. Also: merge with the `merged` status, the safe stop with an operator-only link, and expansion that fails closed (no statement, no reason). Settling an address identifies the same party, so older versions stay readable. `readable` is the E2 read rule and `usable` the current-version check. `transition` holds the preparation-side lifecycle |
| `candidates` | §6, M2, M7, M8, E3, K2 | Retrieves by hard keys only and splits the result into a shared context and per-party private contexts. Blocked items stay in the gathering and its snapshot |
| `effects` | W5 | Writes in one transaction: the decision (`record_decision`), the audience judged and each candidate's version (`work_decisions`), and any merge, restatement, opening, attachment and stop. Nothing is written if the basis, the candidate set or a candidate's version moved on |
| `passes` | M2, M7, S1–S3, W4, W6, M5, E4 | Runs the typed passes: participant passes first, then the shared pass. Code classifies confirmed matches, and selection happens in the author's view with the fixed tie-break. Also: reconsideration, audience changes and restatement from shared signals only |

What `candidates` retrieves, per §6:
- the signal's authored text and sender;
- each counterparty's name, organisation, first and last interaction, scoped owner facts verbatim, and open commitments;
- provider records linked by ID;
- items that are open, finished within 30 days (configurable), or in the same thread;
- earlier messages in the thread;
- the business profile and unscoped owner facts;
- time facts in words, in the business's time zone.

## Requirements demonstrated

These are in `tests/olo/test_x2_discovery.py`: 31 tests, 62 cases. Messages are settled by the real worker on synthetic data.

### Identity (W)

| Requirement | Test | Observed |
|---|---|---|
| Metadata first, content first, both together, retries: at most one item | `test_every_arrival_order_and_a_retry_give_one_item` | One item in every order |
| A second opening is refused by the database, including after a merge | `test_a_second_opening_is_refused_by_the_database_even_after_a_merge` | `IntegrityError` before and after the merge |
| A crash at each write leaves the whole effect or none | `test_a_crash_at_each_write_leaves_the_whole_effect_or_none` | Every one of the effect's writes was failed in turn; all seven work tables were unchanged each time, and the retry wrote all of it |
| A candidate that changes or appears while judging forces a fresh judgement | `test_a_candidate_that_changes_or_appears_while_judging_forces_a_fresh_judgement` | `stale` both times; the next judgement answers |
| Two signals on one matter in one run give one item | `test_two_signals_on_one_matter_in_one_run_give_one_item` | Second refused, rejudged, attached |
| One message concerning two items | `test_one_message_concerning_two_items_changes_both_and_has_one_answering_item` | Both versions +1, both `awaiting_approval` items back to `open`, one `answers` and one `informs` |
| Upgrades against open, awaiting-approval, done, dismissed and merged items | `test_an_upgrade_never_creates_a_second_item` | No second item. `kept` (a merged item's signal goes to the survivor), or `reopened` for done and dismissed; nothing owed afterwards |
| Merge chain, cycles, unequal audiences, proposals on merged items | `test_a_merge_chain_resolves_and_cycles_unequal_audiences_and_merged_proposals_are_refused` | The chain resolves to the final survivor. Merging a merged item, the same item or unequal audiences is refused; a merged item is not `usable` |
| One email in two mailboxes | `test_one_email_in_two_mailboxes_is_two_signals_and_one_item` | Two canonical signals, one item |

### Isolation (M)

| Requirement | Test | Observed |
|---|---|---|
| Unique private markers: no request holds both parties' markers, and neither reaches shared text | `test_private_markers_never_meet_in_one_request_nor_reach_shared_text` | Markers were placed in each party's scoped owner fact, an earlier thread message and an item. The shared pass echoed its whole request into the statement and reason. No request held both parties' markers, the shared request held neither, and neither was stored |
| Every M3 row, the Alice-and-Bob examples both ways, business author | `test_every_row_of_the_reach_table` (8 rows), `test_the_alice_and_bob_examples_in_both_directions`, `test_a_business_message_answers_only_an_item_of_its_exact_audience`, `test_sharing_only_a_thread_makes_no_candidate` | As ruled |
| A private cancellation stops the shared item, and nothing says why | `test_a_private_cancellation_stops_the_shared_item_and_says_nothing_why` | The shared item is `handed_off` with the neutral reason, its statement unchanged and no marker in it. The operator link names the signal and the answering item. A finished shared item is unaffected |
| Known and content-only Bcc recipients restrict context and appear nowhere else | `test_bcc_recipients_restrict_context_and_appear_in_no_other_request` | The shared request names neither recipient and holds no party's facts. Bob's own item is informed in Bob's pass, which never names Dave |
| Several Bcc recipients and no visible one: handoff only | `test_several_bcc_and_no_visible_recipient_can_only_be_handed_off` | A `hidden` item, not `usable`, never a candidate |
| Settling an unknown address, adding a visible party, ending ambiguity | `test_settling_an_address_keeps_earlier_versions_readable`, `test_expansion_fails_closed_and_old_text_reaches_no_later_request`, `test_two_ambiguous_messages_stay_separate_then_match_once_settled` | The same item each time. Signals not shared by all are withheld from restatement |
| Calendar attendees are not named to each other | `test_calendar_attendees_are_not_named_to_each_other` | Neither attendee appears in the shared request |
| A private match prevents dismissal without its content reaching the shared pass | `test_a_private_match_prevents_dismissal_without_reaching_the_shared_pass` | The shared request carries `jev_may_dismiss: false` and no item text. A Jev dismissal is undecided, nothing is written, and triage may decide |

### Selection (S)

| Requirement | Test | Observed |
|---|---|---|
| One selection request, in Alice's view, with nothing private to Bob | `test_one_selection_request_in_the_authors_view_holds_nothing_private_to_bob` | One request holding both eligible items and none of Bob's markers or items; the other item informed |
| "Equally applicable" gives the same choice on every run and in any order | `test_equally_applicable_gives_the_same_choice_on_every_run_and_in_any_order` | Four runs over copies of the database, in both orders, give one choice (the unfinished item); the other is informed |
| A triage failure writes nothing and does not use the tie-break | `test_a_triage_failure_writes_nothing_and_does_not_use_the_tie_break` | A timeout, an unknown item and an unequal-audience merge are each undecided; all seven work tables unchanged |
| A business message matching separate items informs both, and no request holds both | `test_a_business_message_matching_separate_items_informs_both_and_no_request_holds_both` | Both versions +1; no request names both items |
| Equal-audience items merge before the answer | `test_selection_may_merge_equal_audience_items_first` | The earlier-opened item survives and answers |

### Expansion (E)

| Requirement | Test | Observed |
|---|---|---|
| Markers in the old statement and handoff reason reach no later request, shared text, or Bob's readable versions | `test_expansion_fails_closed_and_old_text_reaches_no_later_request` | Expansion is written with no model request. The new version has no statement and no reason. The rewrite request holds only the message both now see, never Alice's own message or the old text. Bob may read only versions whose audience includes him |
| A crash or model failure between expansion and rewriting leaves the item blocked | `test_a_failure_before_restatement_leaves_the_item_blocked` | Still blocked; `preparing` refused; a signal needing it waits; after restatement it is decided |
| A turn running during expansion cannot have its result accepted | `test_expansion_fails_closed_and_old_text_reaches_no_later_request` | `usable` is false for the earlier version and for the blocked one |
| Settling an address keeps earlier versions readable | `test_settling_an_address_keeps_earlier_versions_readable` | Dave may read version 1; the statement stands; the item is `usable` |

### Audience kinds (K)

| Requirement | Test | Observed |
|---|---|---|
| Two unrelated notices from one automated sender are not candidates; notices in one thread are, and are still judged | `test_notices_from_one_automated_sender_need_a_positive_link` | As ruled |
| Every pairing of none, undetermined and hidden is refused for attaching and merging, except linked nones | `test_every_pairing_of_kinds_is_refused_except_linked_nones` (18 cases) | As ruled |
| Two ambiguous messages in one thread stay separate, then match normally | `test_two_ambiguous_messages_stay_separate_then_match_once_settled` | Two undetermined items. Each takes kind `parties` at a new version, blocked until restated; they then merge under selection |
| A Bcc to Bob and Carol informs each person's own item without naming the other | `test_a_bcc_to_bob_and_carol_informs_each_ones_item_without_naming_the_other` | Two participant passes, each naming one recipient and one item; the shared request names neither |

## Regression and build checks on the candidate

| Check | Result |
|---|---|
| Full Olo Linux suite, from a git checkout of the candidate, 6 workers | 2,828 passed, 0 failed, 2 skipped (the 2,766 of `a760bb40fc` plus the 62 new cases) |
| Committed-tree build checks | `check_removed` 0, `check_wording` 0, `test_build_checks.py` 35 passed; nothing untracked |
| `scripts/check --commit` | Identical to `a760bb40fc`: footguns 40, shebangs 9, no-tmp unchanged, ruff 469, health 242 blocking; blob-size and lazy-deps unchanged (pre-existing). The new package adds no finding |
| Hermes core boundary (since `c24a7c713c`) | No file outside the allowed Olo paths. The candidate changes `olo/discovery/` (new), `olo/store.py` (the migration adopts the new tables), `tests/olo/test_x2_discovery.py` (new) and `docs/olo/SPECIFICATION.md` |

## Deviations and interpretations

1. **Proposals.** Proposals do not exist until X3. A waiting proposal is superseded by any new version: the item's status goes from `awaiting_approval` to `open`. `usable(item, version)` is the check a proposal or preparation result must pass. X3's proposal record must be keyed by item and version and must use it.
2. **Handoff-only items.** Undetermined and hidden items open with status `open` and are marked handoff-only by their kind: they are never `usable` and never candidates. Preparation (X3) must hand them off.
3. **A signal with no work.** When the shared pass finds no work, confirmed matches are informed and none answers. Without confirmed matches, the decision is a dismissal (`no_work`), allowed to Jev only when M7 permits.
4. **Reconsideration without a model.** A signal an unfinished item answers is kept at a new version without a model request (W6). Only a finished item's signal is judged again.
5. **Records with no counterparty.** Provider records linked to a signal are shown only to their own counterparty's view. A record with no counterparty is shown in no view.

## Outstanding integration obligations

- **The clock (W8):** a due signal's identity is the thing it concerns plus its due time. It attaches to its item or follows W2–W5.
- **X3 preparation and proposals:**
  - M6: recipients only from the item's audience;
  - E5: sessions and transcripts per version;
  - E2/E7: preparation reads only shared signals (`shared_signals`) and readable versions;
  - M5: an item whose withheld signal still needs a response is handed off;
  - obligation 8: Bcc isolation in handoffs;
  - markers in rejection comments, proposals and transcripts are to be tested then.
- **E6:** work items in timelines and memory follow the E2 read rule when they are projected.
- **The integrated discovery run:**
  - schedule `discover` for owed signals, retrying `stale`, `undecided` and `waiting`;
  - restate blocked items;
  - count a signal whose identity settlement failed as undecided, never complete (obligation 6);
  - the promise check on an upgrade (obligation 3, with the commitment writer);
  - every wait for content ending (obligation 5, with the backfill decision).
- **K3:** the operator sees an undetermined item and its identity question as one matter.
- **Jev and triage:** they replace the doubles behind the `Judge` and `Writer` protocols. Same-matter quality is measured on the labelled evaluation.
- **Decision before the commitment writer:** how a commitment made to several participants is recorded (section 11, Outstanding decisions).
