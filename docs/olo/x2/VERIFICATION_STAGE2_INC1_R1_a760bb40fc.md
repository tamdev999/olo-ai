# X2 Stage 2, increment 1 remediation, R1: verification of a760bb40fc

**Result: the architectural review's R1 finding against `cfdde9a04d` is reproduced and corrected.** Canonical re-settlement now commits a disposition-only change to a two-record message, in the message's one transaction. A message on which nothing moved is still rolled back unwritten. The full Linux suite and the build checks pass.

- **Candidate:** `a760bb40fcdbf90b22e23e95dcb536c893be919e` on X2, local. It is one commit on baseline `f9ea1310fe` (code `cfdde9a04d`).
- **Date:** 2026-12-16 (UTC).
- No model spend, no production change, nothing pushed or tagged.

## The defect and the correction

**Defect.** `settle_message` reports, per record, whether its recorded dispositions changed. `_message_outcomes` (`olo/runner.py`) discarded that, and `_restate_messages` committed a message only when a record's identity status or participants moved. A transition that changes neither was rolled back on every run:
- an address becoming the business's own (`unknown → own`) on a settled message;
- an address becoming contested (`unknown → contested`) on a message still ambiguous.

The single-record path (`_restate_rows`) already committed on `changed`.

**Correction.** One change in `olo/runner.py`:
- `_message_outcomes` returns whether any record's dispositions changed.
- `_restate_messages` commits when status, participants or dispositions moved, in the same `BEGIN IMMEDIATE` transaction as before.
- On a failure the message still rolls back whole.
- The ingest path ignores the flag, since it always records the outcome.

What does not change:
- **Settlement rules:** settled associations, roles and the initial-ambiguity trial (`settle_message`'s savepoint) are as they were.
- **Re-settlement on an ambiguous message:** it still creates no contact and records no participant.

## Reproduction on `f9ea1310fe`, correction on `a760bb40fc`

**Method.** `tests/olo/test_x2_canonical_remediation.py` was copied into an archive of `f9ea1310fe` and run there.
- **On `f9ea1310fe`:** 11 passed, 2 failed.
- **On the candidate:** 13 passed.

| Case | Test | `f9ea1310fe` | `a760bb40fc` |
|---|---|---|---|
| `unknown → own`: Alice writes to `desk@`; the business later sends from `desk@` | `test_an_alias_learned_later_becomes_own_on_both_records_and_nothing_else_moves` | `desk@` stays `unknown` on both records | `own` on both; statuses `resolved` and participants (Alice, `from`) unchanged; `received_without_business_recipient` 1 → 0 |
| `unknown → contested`: a message ambiguous on Alice; Dave, unknown, is contested since | `test_an_address_contested_since_is_recorded_on_an_ambiguous_message_by_the_run` | Dave stays `unknown` on both records | `contested` on both; both records stay `ambiguous` with no participants; one review entry asks about Alice and Dave |
| Unchanged messages | both tests | — | Another two-record message is not written: its resolution (including `updated_at`), dispositions and participants are identical before and after. Later runs rewrite nothing on either message |

## Regression checks on the candidate

| Check | Result |
|---|---|
| Full Olo Linux suite, from a git checkout, 6 workers | 2,766 passed, 0 failed, 2 skipped (the 2,764 of `cfdde9a04d` plus the two new tests) |
| Committed-tree build checks | `check_removed` 0, `check_wording` 0, `test_build_checks.py` 35 passed; nothing untracked |
| `scripts/check --commit` | Identical to `aef4b0cc34`, `75e2033069` and `cfdde9a04d`: footguns 40, shebangs 9, no-tmp 46 paths, ruff 469, health 242 blocking; blob-size and lazy-deps (pre-existing files) |
| Hermes core boundary (since `c24a7c713c`) | no file outside the allowed Olo paths |

The stub probes were not rerun: the change touches only the re-settlement commit decision in `olo/runner.py`, and neither the projection nor the Hindsight paths.
