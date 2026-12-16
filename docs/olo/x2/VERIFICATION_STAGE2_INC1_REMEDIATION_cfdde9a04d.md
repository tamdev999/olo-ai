# X2 Stage 2, increment 1 remediation: verification of cfdde9a04d

**Result: every defect both independent reviews reported against `75e2033069` is reproduced there and corrected.** The full Linux suite, the architectural build checks and the three real-server stub probes pass on the candidate. Every previously verified guarantee still holds.

- **Candidate:** `cfdde9a04de0000d30d37dad0b1e8424747c1902` on X2, local. It is two commits on `289d8bb01d`:
  - `7c0a3b695b`: the remediation;
  - `cfdde9a04d`: a correction found by the first full run (see "Found by the first full run").
- **Reviewed implementation:** `75e2033069`.
- **Date:** 2026-12-16 (UTC).
- No model spend, no production change, no discovery work, nothing pushed or tagged.

## What changed

| Finding | Where | Correction |
|---|---|---|
| B1: operator decision settled one record of a two-record message | `olo/operator.py`, `olo/participants.py` (`settle_message`, `message_records`) | A decision through either handle settles every record of the message in its one transaction. Each participant keeps the role its record gives (a content-only Bcc recipient stays `bcc`). The decided contact is added as counterparty only when no address on the message settles to it. A failure on either record rolls the whole decision back |
| B1 (N2): an address contested since the message arrived, on the other record | `settle_message` | If no record was settled before, every record is first settled in a trial (inside a savepoint, creating no contact). A contested address on any record keeps the whole message ambiguous, and the address is listed for its own question. Only if none is contested is the message settled for real. A message already settled is never made ambiguous again |
| B1: re-settlement missed a record with no unknown or contested address of its own | `olo/runner.py` (`_restate_messages`, `_orphaned_ambiguity`) | Re-settlement takes in the whole message in one write transaction, including a record whose own addresses did not move. It also repairs an ambiguous record left beside a settled one, including records left that way before this change. A failure leaves the message as it was, for the next run |
| B1: ingest | `olo/runner.py` (`_settle_participant_signal`) | Unsettled records of one message settle together through `settle_message`, the same path as decisions and re-settlement |
| B1: review and health listed orphans | follows from the above | A settled message has no ambiguous record, so review asks once per message and `identity_ambiguous` counts the message once |
| B2: a failed switch was not surfaced | `olo/health.py` (`record_run`) | The steps before the stages (`participants`, `resettlement`, `canonical`) are recorded in `pipeline_health` on every run. A failure is recorded as `failed` with its error, and the run is degraded |
| B2: projection acted on a switch that was not recorded | `olo/canonical.py` (`representation`, `projected`), `olo/projection.py`, `olo/commitments.py` | The representation is content only once the switch is durably recorded. Readable content whose switch is not yet recorded is not projected, and the commitment stage waits for that switch. If the switch fails, nothing acts on it and the next run records it. Only metadata is ever retired by a switch |
| Basis | `olo/canonical.py` (`basis`) | `Waiting` in three cases: any record's identity is pending; switched content is unreadable (the metadata never returns); readable content's switch is not yet recorded |
| Unreadable content in health | `olo/canonical.py` (`summary`, `conditions`) | Counted whenever stored content does not load and verify, before or after the switch. The condition says which basis applies in each case |
| Conflict counting | `olo/canonical.py` (`participant_conflicts`) | One per message and address |

### The waiver

`# health: allow BLE001 -- recorded, run degraded; retried next run` on the switch step in the runner is retained, because its justification is now true:
- **Recorded:** the `canonical` row in pipeline health is `failed`, with the error.
- **Run degraded:** `RunResult.degraded` names it.
- **Retried next run:** the next run records the switch.

`test_a_failed_switch_degrades_the_run_and_nothing_acts_on_it` demonstrates all three.

### Found by the first full run (`7c0a3b695b` → `cfdde9a04d`)

1. **Scheduler test.** The end-to-end scheduler test (`test_s5_cron_e2e.py`) pinned the exact set of health rows. It now lists the three recorded steps, like `test_health.py`.
2. **Probe 8.** The stub isolation probe's upgrade rehearsal (probe 8) recalls from the database before migrating it. Content now consults the switch table, which does not exist yet at that point. A database not yet migrated has recorded no switch, so `_switched` now reads it that way, which fails closed. The probe then passed: nothing recalled before the upgrade.

## Reproduction on `75e2033069`, correction on `cfdde9a04d`

**Method.** `tests/olo/test_x2_canonical_remediation.py` and the updated `tests/olo/test_x2_canonical.py` were copied into an archive of `75e2033069` and run there.
- **On `75e2033069`:** 31 passed, 11 failed.
- **On the candidate:** all pass.

| Defect | Test | `75e2033069` | `cfdde9a04d` |
|---|---|---|---|
| B1 repro_1b: decision on `m1` | `test_a_decision_through_either_handle…[m1]` | `c:m1` left ambiguous, so Carol's own Bcc is hidden | both records resolved at once; Carol is a `bcc` participant and sees her own entry; Alice's view does not name her |
| B1 repro_1a: decision on `c:m1` | `…[c:m1]` | `m1` left ambiguous | both resolved; review is empty; `identity_ambiguous` is 0, and stays so over two more runs |
| B1 repro_1c (N2 across records) | `test_an_address_contested_since_on_the_other_record…` | `m1` resolved while Dave was contested | both records stay ambiguous; one review entry asks about Dave |
| Transactional rollback | `test_a_failure_while_settling_the_other_record…` | did not raise (the other record was never settled) | the decision raises; nothing is decided or settled; the decision then succeeds |
| Orphan left by `75e2033069` | `test_ambiguity_orphaned_beside_a_settled_record_is_settled` | `m1` stays ambiguous | re-settled on the next run |
| B2: a failed switch | `test_a_failed_switch_degrades_the_run…[False]` | run not degraded | run degraded and `canonical` `failed`; nothing projected for the message while the switch is unrecorded; the next run records it, projects the content and retires nothing else |
| B2: content then unreadable | `…[True]` | run not degraded | never switched: the metadata is projected and is the basis; unreadable content counted 1 |
| B2: contract of the earlier test | `test_x2_canonical.py::test_a_failed_switch_is_recorded_and_made_next_run` | content projected despite the failure | not projected until the switch is recorded |
| Basis: switched then unreadable | `test_the_basis_is_withheld_while_switched_content_is_unreadable` | basis returned | `Waiting`; metadata not restored; counted unreadable |
| Basis: a record's identity pending | `test_the_basis_is_withheld_while_a_records_identity_is_pending` | basis returned | `Waiting`; after settlement, the basis carries both participants |
| Conflict counting | `test_historical_conflicts_are_counted_per_message_and_address` | 1 conflict counted for 3 messages | 3 |
| CRM resolution | `test_a_resolved_dispute_settles_both_records_on_the_next_run` | passes | passes |

**CRM resolution passes on both.** This is recorded rather than turned into a contrived failure.
- A CRM sync records a second claim on an address as an unresolved dispute, and a later snapshot does not end it. Traced on `75e2033069`: the address stays contested after the second claimant's identifier is revoked.
- The dispute ends only through the operator's `resolve_identifier`. On both trees that command returns the message's records to `pending`, so the next run settles them together.
- The re-settlement gap Neon 2 described is reached through a decision on `c:m1` (repro_1a). That case is red on `75e2033069`, and `_restate_messages` / `_orphaned_ambiguity` correct it.

**Immediate scoped access.** Right after the decision, before any run, Carol's scoped read of `c:m1` shows her own Bcc entry.

## Regression checks on the candidate

| Check | Result |
|---|---|
| Full Olo Linux suite, from a git checkout, 6 workers | 2,764 passed, 0 failed, 2 skipped |
| Committed-tree build checks | `check_removed` 0, `check_wording` 0, `test_build_checks.py` 35 passed; nothing untracked |
| `scripts/check --commit` | The same seven checks fail as on `aef4b0cc34` and `75e2033069`, with identical counts: footguns 40, shebangs 9, no-tmp 46 paths, ruff 469, health 242 blocking; blob-size and lazy-deps (pre-existing files). The `75e2033069` record gave no-tmp as 36: a transcription error, since its own log and the baseline's both say 46 |
| Hermes core boundary | OK |
| File-size ceiling | `olo/projection.py` 2,047 lines, at its ceiling |
| Derived probe (stub model, real Hindsight) | 20/20 without FAIL (16 PASS, 4 DEMONSTRATED): [`hindsight_derived_stub_cfdde9a04d.json`](hindsight_derived_stub_cfdde9a04d.json) |
| Asynchronous probe | 22/22 without FAIL (21 PASS, 1 DEMONSTRATED): [`hindsight_async_stub_cfdde9a04d.json`](hindsight_async_stub_cfdde9a04d.json) |
| Isolation probe | 12 of 12 PASS, overall PASS, including the probe 8 upgrade rehearsal: [`hindsight_isolation_stub_cfdde9a04d.json`](hindsight_isolation_stub_cfdde9a04d.json) |

**Evidence.**
- Each file is stamped with the candidate.
- No credentials; the only address is the synthetic `owner@biz.example`.
- The isolation file's `usd` figures are the stub server's own token accounting. No model was called.

## Not in scope

No discovery work, no change to Stage 1's acceptance record or benchmark data, no paid model calls, and no production change. Nothing was pushed or tagged.
