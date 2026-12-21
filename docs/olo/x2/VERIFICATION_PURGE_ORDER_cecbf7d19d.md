# X2: the intermittent purge failure, investigated and corrected at cecbf7d19d

**Result:** The intermittent failure of `test_content_the_owner_purged_is_never_fetched_back` on the frozen candidate `6ee0e57430` comes from production logic, not the test fixture. Olo decided whether the owner's purge followed a stored copy by comparing two wall-clock instants: the purge's audit `at` and the record's `ingested_at`. The wall clock can step back. When it did, purged copies were taken for lost and asked for again.

The same comparison had two more defects, and neither needs a clock fault:

- A purge that committed after a run read its clock, but before the run's transaction, counted against a copy stored after it. Once that copy was lost, it was never recovered.
- A purge recorded while the source was being asked for a lost copy did not stop the answer from being stored. The content was back after the owner's purge.

The correction orders the purge by the audit log itself. It also removes what an in-flight retrieval stored when a purge was recorded meanwhile. All three defects, and the failure's own pattern, are reproduced deterministically on `6ee0e57430` and pass on the candidate. Nothing waits on a delay or a rerun.

- **Candidate:** `cecbf7d19da71a8e5dac200755f83b465d7cef8a` on X2, local, one commit on `8574d725b2`, which records the evidence for `6ee0e57430`.
- **Date:** 2026-12-21 (UTC).
- **Spend and publication:** no model call, paid or otherwise. Synthetic fixtures only. No production change, and no real mailbox. Nothing was pushed or tagged.

## The failure, as observed

Seen once, in the full suite run of record for `6ee0e57430`, which was under load. The file took 66.7 s against a typical 29 s:

```
assert box.asked == [] and wait(b, "m1").ended_by == "purged by the owner"
AssertionError: assert (['own0', 'm1'... 'own0', 'm1'] == []
  Left contains 6 more items, first extra item: 'own0'
```

On each of the three ticks the source was asked for `own0` and `m1`, but never for `m2`. In the test, `own0` (the fixture), `m1` and `m2` are stored in that order, then the owner purges. Under the old rule a copy was purged if `purge.at >= ingested_at`. The observed pattern therefore requires:

`ingested_at(m2) <= purge.at < ingested_at(own0), ingested_at(m1)`

`m2` was stored after `own0` and `m1`, yet it carries an earlier instant. The purge itself was read after `own0` and `m1` were stored, yet it carries an earlier instant than theirs. Both instants are `utc_now()` and have microsecond resolution, so this is not a precision tie: an equal instant counts as purged. Under the old rule nothing explains the pattern except a wall clock that stepped back, after `m1` was stored and before `m2` was. The step itself was not observed. Time correction on a WSL2 guest under load is a plausible source, but that is unverified. Twenty isolated reruns earlier had shown no repeat, which fits a cause in the clock rather than in the code path.

## Where it originates

| Question | Finding |
|---|---|
| The test fixture? | No. The fixture stores through the real worker (`run_source`, default clock `utc_now`) and purges through `purge_content` (default clock `utc_now`). It assumes only that the clock moves forward, which is also what production assumed. The test is unchanged and now passes whatever the clock does |
| Timestamp precision | Not the cause. Both instants are written by `format_utc` with six fractional digits, and an equal instant already counted as purged |
| Audit-event ordering | The cause, together with the clock. `audit_events` is append-only (triggers refuse UPDATE and DELETE), and its `id` is assigned under the write lock. Every batch writes `batch.committed` in the transaction that stores its signals and blobs; it has done so, naming its `run_id`, since M1 (`a318be0fb9`). Every purge writes `content.purged` in the transaction that deletes. Their `id`s are the commit order. Only their `at`s, read from the wall clock, were compared |
| Ingestion/retrieval interleaving | Two defects, independent of the clock. (1) `ingest_batch` reads its clock before `BEGIN IMMEDIATE`. A purge committing in that gap has the later instant, though it deleted nothing of the batch, so the batch's copy was later taken for purged. (2) A retrieval asks its source outside any transaction. A purge recorded during the ask was followed by storing the answer, so the content was back after the purge |

## The correction

| Part | Where |
|---|---|
| `purge_follows`: a purge of the source whose audit position follows the `batch.committed` that stored the message's content record. The record is matched to its batch by run and by its instant, which is the same value written in the same transaction. If two batches of one run share an instant, the earlier is taken, so such a purge is never missed. `purged` uses it in place of the instant comparison | `olo/waits/missing.py` |
| `store` returns the id of the retrieval's run | `olo/waits/retrieval.py` |
| `_withdraw_if_purged`: after a retrieval run commits, one write transaction checks `purge_follows`. If a purge was recorded, it deletes exactly the blobs that run stored (`content_blobs.run_id`). A purge recorded after that transaction deletes them itself | `olo/waits/tend.py` |
| Specification: the rule's "after" is the audit log's order and not the wall clock; the purge-during-ask clause; the verification row and the amendments register (section 11) | `docs/olo/SPECIFICATION.md` |

Unchanged:

- `olo/store.py`: ingestion, `purge_content`, and the audit and blob schemas.
- The owner's `purge-content` command.
- No migration is needed, because the order is read from records that already exist.

The copy-lost rule is also unchanged: a copy gone with no purge after it is asked for again, and escalated if it never arrives.

## Demonstrated deterministically

`tests/olo/test_x2_purge_order.py` fixes every instant: each stored copy's `ingested_at` and each purge's `at`. The wall clock is never read, nothing sleeps, and nothing is retried. Test names below omit their `test_` prefix.

| Test | Shows | `6ee0e57430` | `cecbf7d19d` |
|---|---|---|---|
| `the_observed_failure_a_clock_step_back_before_the_purge` | own0 and m1 at W; the clock steps back 400 µs for m2; the purge at W−200 µs. Nothing is asked for, and every wait ends as the owner's doing | fails: `['own0', 'm1', …]` ×3, the observed pattern | passes |
| `a_purge_stamped_before_the_copies_it_deleted_still_purges_them[1 µs, 1 day]` | A purge recorded after the copies, with an earlier instant, purges them | fails | passes |
| `the_owners_command_is_ordered_the_same_way` | The same, through `hermes olo purge-content` | fails | passes |
| `a_copy_fetched_back_before_the_purge_is_purged_with_the_rest` | A copy a retry put back (its run stamped T0, in 2024) and then purged is never fetched again | fails: own0 asked ×3 | passes |
| `a_purge_recorded_while_the_source_is_asked_is_not_undone_by_its_answer` | The owner purges while the source is asked for a lost copy. The answer is not kept: content is still missing and the wait ends as the owner's doing | fails: the content was back | passes |
| `a_copy_stored_after_the_purge_with_an_earlier_stamp_is_recoverable` | Purge at W; the clock steps back; m1 is stored at W−1 µs and then lost. It is asked for and recovered | fails: never asked | passes |
| `a_purge_that_commits_while_a_run_is_storing_does_not_count_for_its_copy` | With a clock that only moves forward: the purge (W+1 µs) commits after the run reads W and before its transaction. The copy is stored after the purge, and once lost it is asked for and recovered | fails: never asked | passes |
| `a_copy_lost_with_no_purge_at_all_is_recoverable` | The control: lost with no purge, asked for and recovered | passes | passes |

The run on `6ee0e57430` was its code with this test file added: 8 failed, 1 passed. Run log SHA-256 `976e83fb270c5bb5fbe6abc2dea198cc0434ca2efa0546a1752826628fdabbad`; test file SHA-256 `cb66af5bd4437bf93f97b6983256e2b276ef978ca76cb67093b759d94c8a24f2`. Each failure is the intended one: a purged copy asked for, a recoverable copy never asked for, or content back after a purge.

The existing purge and loss tests pass unchanged: `test_x2_waits.py` (including the intermittent test), `test_x2_neon_remediation.py`'s purge-provenance tests, `test_store_blobs.py` and `test_gcal_full.py`'s purge command.

## Verification of the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the candidate, retries off | 171 files, 3,282 passed, 0 failed, 2 skipped, 450.0 s, no file flaky. `test_x2_purge_order.py` 9/9 and `test_x2_waits.py` 39/39. Log SHA-256 `34bcb426c533940c1218bb02d0dabb05f571df18b4377704da38ecf5d3d4de95` |
| Committed-tree checks | Untracked files in the checkout: 0. `check_removed` 0, `check_wording` 0, build checks 35 passed |
| Changed files | ruff passed; code health 0 blocking, 0 advisory |
| `scripts/check` | Exit 1, as at `6ee0e57430`: the same 7 checks fail (footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff, health) and the same 242 blocking findings. None of them comes from this change |
| Hindsight isolation probe, stub mode | 15/15 PASS, including `11_gap`, the probe that runs `tend`. Key scan 0; the only address is the synthetic `owner@biz.example` (`docs/olo/x2/hindsight_isolation_stub_cecbf7d19d.json`). Log SHA-256 `34cfeee6a2354c750bca28cc9a20e9071f036f5ebb3010fb8f534cce861ca66b` |
| Hermes core diff | OK: no core changes |

**One probe run did not complete.** The first probe run started right after the full suite. It passed phases 1–6 and then stopped: "business bank not settled after 90 runs (phase 7)". That is the stub Hindsight's business-bank consolidation not settling within 90 polls 6 s apart. Phase 7 drives the projection stage only. None of the changed functions (`purge_follows`, `purged`, `store`'s run id, `_withdraw_if_purged`) is called outside `olo/waits/`, and the projection stage never calls `tend`. The standalone rerun passed 15/15. The incomplete run's log SHA-256 is `f68b3470f93737e026d174c80dc3bdc9fed97793c341a4ce438e2073d6e15450`. It is recorded here, not investigated.

## Residual observations (not changed)

- **A sync run that ingests an already stored message again re-inserts its blob** (`INSERT OR IGNORE`), even after a purge. That is the ingestion path, not a retrieval, and its behaviour is unchanged here. If such a copy is later lost, it counts as purged, because a purge follows the record's first storing. This errs towards the owner's purge.
- **Two batches of one run at the same instant** cannot be told apart. The earlier is taken, which also errs towards the purge. It needs a clock that returns one value twice within a run: a fixed test clock, or a clock stepped back by exactly the batch's duration.
- **The two intermittent results recorded at `66fac185a5`** are unrelated to this one and were not investigated here.
