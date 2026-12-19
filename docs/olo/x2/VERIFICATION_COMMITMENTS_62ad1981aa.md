# X2 commitment writing, C20 and the F1 remediation: verification of 62ad1981aa

**Result:** Fable's C20.1–C20.7 are built, and Neon's finding F1 on `9980fd3485` is corrected in all three windows. Each window was reproduced on that commit first. Cases 56–67 are demonstrated, with recall asked of a server that still holds what is withheld, including a real Hindsight. The full Linux suite, the architectural checks and the three Hindsight stub probes pass.

- **Candidate:** `62ad1981aad80d5850d7fe686a89ca2e1d0696ad` on X2, local, one commit on the baseline `feeb61b880`.
- **Date:** 2026-12-19 (UTC).
- **Spend and publication:** no live or paid model call and no production change. Messages are synthetic; model answers came from a typed double, a loopback endpoint or the probes' stub. Nothing was pushed or tagged.
- **Scope:** unchanged. No scheduled discovery, clock execution, preparation, executor change or real mailbox. Nothing schedules the writer or the invalidation.

The earlier records, for [`5155abecda`](VERIFICATION_COMMITMENTS_5155abecda.md) and [`9980fd3485`](VERIFICATION_COMMITMENTS_9980fd3485.md), are kept as they were. Their case maps still hold, with the changes listed under "Tests changed".

## What changed

| Part | Where |
|---|---|
| `supports`: the message is the business's and addressed to this counterparty, by the records as they now stand (C20.1) | `olo/memory/business_commitments.py`, `addressees` in `olo/discovery/audience.py` |
| A counterparty with an unsupported standing assertion is unsettled: no due signal, discovery context or projected document (C20.2) | `unsettled_counterparties`, read by the clock's rule, `olo/discovery/candidates.py`, `olo/memory/documents.py` |
| Nothing learned about an unsettled counterparty is recalled (C20.2) | `olo/memory/recall.py` |
| The invalidation, owed before anything else the signal owes, keyed to its latest decision and the facts (C20.3, C20.5) | `olo/promises/order.py`, `passes.py` |
| `settle_by_rule`, which takes no writer and opens every pass of `settle_owed` (C20.4) | `olo/promises/stage.py` |
| Derived state leaves out what is unsupported; the store refuses such a version or assertion (C20.6) | `olo/promises/chronology.py`, `olo/memory/business_commitments.py` |
| Health counts the messages that no longer support what they asserted | `olo/promises/health.py` |
| Specification amendments | Sections 5, 6 and 11, and the amendments register |

No table changed. The earlier runs by rule (a by-rule decision outcome, and the `audience:` cause) are replaced by the invalidation.

## F1

Tests are in `tests/olo/test_x2_promise_authority.py`, named without their `test_` prefix. Run on `9980fd3485`, with a stand-in for the entry point it lacks, 25 of its 26 tests fail.

| Window | On `9980fd3485` | Now | Test |
|---|---|---|---|
| A, the record stored, nothing else run | The commitment was due, in discovery's context, projected and recalled; health reported nobody unsettled | Withheld from all four; health counts one | `a_stored_disagreement_alone_withholds_the_commitment_everywhere` |
| A, the retraction | Not owed until discovery decided again | Runs at once, with no writer | `it_waits_for_no_decision_and_no_earlier_message` |
| B, after the decision | As A | Withheld | `it_stays_withheld_after_discovery_decides_and_before_anything_else` |
| C, an earlier message judged again | Wrote a "fulfilled" version naming the counterparty's message | Writes the state without it; the store refuses such a version | `an_earlier_message_judged_again_rests_on_nothing_unsupported` |

## Cases 56–67

| Case | Test |
|---|---|
| 56. The record alone makes the counterparty unsettled | `a_stored_disagreement_alone_withholds_the_commitment_everywhere`, `the_judge_is_told_only_that_jev_may_not_dismiss` (M7) |
| 57. No model, no budget | `without_a_model_or_budget_the_commitment_is_retracted` |
| 58. Its own decision and an earlier signal still owed | `it_waits_for_no_decision_and_no_earlier_message`; before any writer: `every_invalidation_runs_before_any_writer` |
| 59. The same facts, one outcome | `the_same_facts_write_one_outcome`; changed facts: `changed_facts_are_another_outcome` |
| 60. The invalidation and its replays commit together | `the_invalidation_and_its_replays_commit_together` (stopped at every write) |
| 61. An earlier signal re-derived; the version refused | `an_earlier_message_judged_again_rests_on_nothing_unsupported`, `the_store_refuses_a_version_whose_message_does_not_support_it` |
| 62. An update undone by code alone | `a_change_the_counterparty_wrote_is_undone_by_code_alone` |
| 63. A replay owed by a downgraded signal | `a_replay_owed_by_a_message_found_to_be_the_counterpartys_asks_nothing` (with and without an assertion of its own) |
| 64. Withheld continuously to the last replay | `withheld_from_the_record_to_the_last_replay`: every reader and recall looked at after each step, with the projection running in between |
| 65. Alice leaves a signal to Alice and Bob | `a_party_who_leaves_is_invalidated_alone`: every stored row of Bob's versions and assertions compared |
| 66. A repeat | `a_repeat_records_the_promise_itself_once_the_original_is_gone` |
| 67. A restatement with another due time | `a_restatement_with_another_due_time_stands_on_its_own` |

## Recall itself

- **In the suite,** recall is asked of a server double that returns every document and observation it holds. Once the record is stored it still holds the commitment's document, and recall gives neither that nor either observation: one that cites the commitment, and one that cites only another message.
- **On a real Hindsight 1.2.1 with the stub model** (isolation probe, new check 10), through the real ingest, discovery, writer, projection and recall paths:

| Step | Server returns: commitment, learned | Olo recalls: commitment, learned |
|---|---|---|
| Promised and projected | 1, 2 | 1, 2 |
| Disagreeing record stored | 1, 2 | 0, 0 |
| Invalidated by code | 1, 2 | 0, 0 |
| Projected, its replay still owed | 0, 2 | 0, 0 |
| Replay settled and projected | 1, 2 | 1, 2 |

## Beyond the cases

- **A further record whose identity is not settled.** While a message's second record waits for identity, or failed it, there is no audience to judge on. Taking that as "addressed to no one" would retract sound commitments, so support is read from the addresses already recorded. The same reading corrects two faults, each confirmed on `9980fd3485`. A later message in that state was not owed the replay a late change causes, and nothing owed it afterwards. And a writer still owed, when its second record had failed identity, could be noted as not called for. Tests: `an_agreeing_record_not_yet_settled_changes_nothing`, `a_run_owed_while_identity_is_not_settled_stays_owed`.
- **Random conversations.** As for `9980fd3485`, with disagreeing records that discovery decides only at the end. After every step, each commitment either equals its recomputed state or is withheld. 1,200 passed on the working tree and 400 more on the candidate. The same check on `9980fd3485` failed 38 of 80. The script is not committed.
- **Mutation.** 72 guards were broken in turn. 70 were caught by the tests as first written; tests were added for the other two (C19.4, several blind-copied recipients), and each is now caught.

## Checks

| Check | Result |
|---|---|
| Full Linux suite on the candidate, fresh checkout, 6 workers | 164 files: 3,147 passed, 0 failed, 2 skipped, in 392.2 s; log SHA-256 `48def3d562de6ccb6599f03915a6e4dad12414f797be2a6bd09ba184edd88cf5` (not committed) |
| Committed-tree checks | Untracked files 0; `check_removed` 0 findings; `check_wording` 0 findings; `tests/olo/test_build_checks.py` 35 passed |
| Core boundary | No file outside the permitted Olo paths; `olo/executor/` unchanged |
| Changed files | Ruff clean; code health 0 blocking and 0 advisory against the baseline |
| `scripts/check --commit` | Exit 1, as for `9980fd3485`: the same seven failing checks (footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff, health 242 blocking and 7 advisory against `main`) |
| Isolation probe, real disposable Hindsight, stub model | 14 of 14 PASS, the new check 10 included: [`hindsight_isolation_stub_62ad1981aa.json`](hindsight_isolation_stub_62ad1981aa.json) |
| Derived-memory probe | 20 of 20 without FAIL (16 PASS, 4 DEMONSTRATED): [`hindsight_derived_stub_62ad1981aa.json`](hindsight_derived_stub_62ad1981aa.json) |
| Asynchronous probe | 22 of 22 without FAIL (21 PASS, 1 DEMONSTRATED): [`hindsight_async_stub_62ad1981aa.json`](hindsight_async_stub_62ad1981aa.json) |

The probes' `usd` figures are the stub server's own token accounting; no model was called.

## Tests changed

- **A message found to be the counterparty's while an earlier one is written** (`test_x2_promise_support.py`): the earlier one's version now leaves the later keeping out at once, where it was applied until the corrective outcome (C20.6; it was reading 3 of the earlier record).
- **B2:** the later message now also makes a promise of its own. With the departed party's commitment no longer counted, nothing else called for its writer.
- **`Business.recomputed`,** which runs after every writer test, works out support from the stored records for itself and requires withholding wherever support is lost.

## Readings for review

1. **A retraction may name an unsupported message.** C20.6 refuses a version whose source is unsupported, but a retraction has no supported source to name. It names the message whose promise it takes back, and is the one exemption.
2. **The invalidation also settles the replays its signal owes the same counterparties,** in the same outcome. A replay owed where nothing was asserted is settled by code alone under its own cause.
3. **Everything learned about an unsettled counterparty is withheld,** not only what cites a commitment. Hindsight's citations are not proof of what a text drew on.
4. **A record whose identity is not settled takes no one off a message** (above).
5. **A commitment recorded directly, without the writer,** has no assertions, so C20 does not reach it. No production path records one.

## Remaining obligations

- **Scheduled run:** call `settle_owed` after discovery's decisions, and call `settle_by_rule` on every worker run, whether or not discovery, a model or a budget is available (C20.4). Withholding does not depend on either.
- **Clock:** fire due signals from `due_commitments`, once for each commitment and due time.
- **X3:** preparation contexts must withhold unsettled commitments, including from the counterparty timeline, whose exact reads state every recorded version.
- **Quality and live check:** extraction and matching with a real model, when authorised.
- **Product owner:** whether a late or backfilled promise already past due may open work, and how a wait for content that never arrives ends.
