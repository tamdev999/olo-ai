# X2 commitment writing, C19.6 and the audit remediation: verification of 9980fd3485

**Result:** Fable's C19.6 and its clarification are built, and Neon's five findings on `5155abecda` are corrected. Each finding was reproduced on that commit first. The six C19.6 cases and the clarification's three are demonstrated. The full Linux suite, the architectural checks and the three Hindsight stub probes pass.

- **Candidate:** `9980fd3485507b0ef92631c51d461a623baba88d` on X2, local, one commit on the baseline `0080d7267c`.
- **Date:** 2026-12-19 (UTC).
- **Spend and publication:** no live or paid model call and no production change. Messages are synthetic; model answers came from a typed double or a loopback endpoint. Nothing was pushed or tagged.
- **Scope:** unchanged. No scheduled discovery, clock execution, preparation, executor change or real mailbox. Nothing schedules the writer.

The earlier record, [`VERIFICATION_COMMITMENTS_5155abecda.md`](VERIFICATION_COMMITMENTS_5155abecda.md), is kept as it was. Its case map for the 46 cases still holds, with the changes listed under "Tests changed".

## What changed

| Part | Where |
|---|---|
| What each outcome's message asserts of each commitment, append-only; the outcome's `contacts` are whom it covered (C19.6a, C19.6b) | `olo/promises/records.py` |
| A commitment's state, now or as of a message, derived from the standing assertions (C19.6c, C19.6e) | `olo/promises/chronology.py` |
| Answers turned into assertions; a version only when the derived state differs (C19.6d); who must be replayed | `olo/promises/passes.py` |
| Assertions and versions written with the outcome; a retracted commitment takes no assertion | `olo/promises/effects.py`, `olo/memory/business_commitments.py` |
| B2, B3, N1, N2 | `order.py`, `olo/discovery/audience.py`, `health.py`, `passes.py` |
| Specification amendments | Sections 5, 6 and 11, and the amendments register |

Removed: the set-aside table, the `restores` column and the rule for stand-in records. Derivation covers what they did. Only `5155abecda` had them, and it was never published or deployed.

## The findings

Tests are in `tests/olo/test_x2_promise_support.py`, named without their `test_` prefix. Nine of these checks failed on `5155abecda`, each for the reported reason, and all pass on the candidate.

| Finding | Correction | Test |
|---|---|---|
| B1, the promise's message found to be the counterparty's | Nothing that stands made the promise, so it is retracted at once, and the message that kept it is replayed | `b1_a_promise_that_loses_its_maker_does_not_stay_kept` |
| B1, a change of terms found to be the counterparty's | The kept promise returns to the terms the business gave it | `b1_a_counterpartys_terms_do_not_survive_in_a_kept_promise` |
| B1, the promise no longer found on re-derivation | As the first | `b1_a_promise_no_longer_found_does_not_stay_kept` |
| B1, related check | Replays follow when the state a message *leaves* changes, whatever the current state | `b1_a_late_change_equal_to_the_current_state_still_replays_what_follows` |
| B2 | A signal still asserting something of a person's commitments holds back later ones to them, though they have left it | `b2_a_party_who_left_holds_back_the_later_messages_to_them` |
| B3 | A member is named by the addresses visible on the message; by a blind-copied one only when that is the whole audience | `b3_a_visible_persons_hidden_address_is_not_named_to_the_others` |
| N1 | A promisee is counted only while the message is the business's and its latest judgement still calls for the writer | `n1_…` (2 tests) |
| N2 | Every ISO form of a day alone is due by its end | `n2_every_iso_form_of_a_day_is_due_by_its_end`, `n2_a_compact_time_of_day_is_kept` |

## The C19.6 cases

| Case | Test |
|---|---|
| 1. An effect already current writes an assertion and no version | `an_effect_already_current_is_recorded_without_a_version` |
| 2. Two messages keep one promise | `a_promise_kept_twice_is_open_only_when_neither_keeping_stands` (either set aside first) |
| 3. A signal whose only trace is an assertion must account for it | `a_message_whose_only_trace_is_an_assertion_must_still_account_for_it` |
| 4. A second outcome drops an assertion | `a_second_outcome_that_drops_an_assertion_removes_its_effect` |
| 5. The outcomes alone reproduce the current versions | `the_outcomes_alone_reproduce_every_current_version`. The same recomputation, written separately from the code it checks, also runs after every test in both writer test files |
| 6. No standing create: retracted, and a later assertion refused | `without_its_maker_a_commitment_is_retracted_and_takes_no_assertion` |
| Clarification 1 and 2. A replay for Alice leaves Bob's assertions and commitments alone; one that asserts nothing removes hers only | `a_replay_for_one_person_replaces_only_their_assertions` (both variants) |
| Clarification 3. A full re-derivation replaces both | `a_full_rederivation_replaces_everyones_assertions` |

## Beyond the cases

- **Random conversations.** Each has four to six messages to one or two people that make, change, keep and take back promises. They arrive in random order, with random settling points, and some are later found to be the counterparty's, judged again with other content, or lose a person. Each must end in the same commitments as a fresh run, in order, of the final facts, with every state recomputable from the outcomes. 1,000 passed. The same check on `5155abecda` failed 10 of 80. The script is not committed.
- **Arrival order.** All 120 orders of the five-message conversation, settled each time and at the end (240 runs), pass.
- **Mutation.** 46 guards were broken in turn. 42 were caught at once; tests were added for the other four, and each is now caught. "C8 terminal", untestable before, is now caught.

## Checks

| Check | Result |
|---|---|
| Full Linux suite on the candidate, fresh checkout, 6 workers | 163 files: 3,120 passed, 0 failed, 2 skipped, in 387.3 s; log SHA-256 `2717e0c78628ad92ece2833df57946cb456ffe9e5deb79fea39fd83dc0088f44` (not committed) |
| Committed-tree checks | Untracked files 0; `check_removed` 0 findings; `check_wording` 0 findings; `tests/olo/test_build_checks.py` 35 passed |
| Core boundary | No file outside the permitted Olo paths; `olo/executor/` unchanged |
| Changed files | Ruff clean; code health 0 blocking and 0 advisory against the baseline |
| `scripts/check --commit` | Exit 1, as for `5155abecda`: the same seven failing checks (footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff, health 242 blocking and 7 advisory against `main`) |
| Isolation probe, real disposable Hindsight, stub model | 13 of 13 PASS: [`hindsight_isolation_stub_9980fd3485.json`](hindsight_isolation_stub_9980fd3485.json) |
| Derived-memory probe | 20 of 20 without FAIL (16 PASS, 4 DEMONSTRATED): [`hindsight_derived_stub_9980fd3485.json`](hindsight_derived_stub_9980fd3485.json) |
| Asynchronous probe | 22 of 22 without FAIL (21 PASS, 1 DEMONSTRATED): [`hindsight_async_stub_9980fd3485.json`](hindsight_async_stub_9980fd3485.json) |

The probes' `usd` figures are the stub server's own token accounting; no model was called.

## Tests changed

C19.6 changes what four earlier tests expected:

- **Case 27** (an unsupported change a later message overtook): now overtaken by the later message's own terms. It still writes no version, but the later message is replayed (B1). With a message that only kept the promise, the terms now change; that is C19.6 case 4.
- **Case 36** (a late update): the new date shows at once under the later keeping, which still stands, instead of only after the replay.
- **A late update a later one overtook:** writes no version, where it wrote two.
- **Case 21** (stale): the commitment is moved by a real second outcome, not by a version written directly, which no longer decides state.

The upgrade test no longer names `restores`.

## Readings for review

1. **A repeat asserts nothing.** C19.6a's effects are make, change, keep and take back, and a repeat does none of them. If the promise it repeated is retracted, its replay finds the promise unclaimed and records it anew.
2. **A retraction names the message that no longer makes the promise** as its source, since no standing assertion supports it (C19.6d).
3. **Standing changes with the outcome, not before it.** A message found to be the counterparty's keeps its assertions until its own outcome is written, so that the state can always be recomputed from the outcomes alone (case 5). Until then, the later messages to those people wait.
4. **A commitment recorded directly, without the writer,** has no assertions. The writer neither shows nor changes it. No production path records one.

## Remaining obligations

As in the earlier record, less the C19.1 limit, which C19.6 closes:

- **Scheduled run:** call `olo.promises.settle_owed` after discovery's decisions.
- **Clock:** fire due signals from `due_commitments`, once for each commitment and due time (cases 17 and 41, W8).
- **X3:** preparation contexts must withhold unsettled commitments.
- **Quality and live check:** extraction and matching on labelled material with a real model, and the two requests against the real provider, when authorised.
- **Product owner:** whether a late or backfilled promise whose due time has passed may open work, and how a wait for content that never arrives ends (C18); both belong to the open backfill decision.
