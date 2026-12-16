# X2 Stage 1: verification of `f3ad8e925b` after the WSL networking repair

**Result: PASS.**
- Full Olo suite: 2,679 passed, 0 failed, 2 skipped.
- Isolation probe with the stub model: 12 of 12 PASS.
- Windows ports: no accumulation.

The one intermittent test failure is a fixture defect in the test, corrected in this commit. No implementation defect was found.

**Run identity:**

- **Candidate:** `f3ad8e925b79def3af1576dbcfb592c2dce382b8`.
- **Date:** 2026-12-15 (UTC−5 times below).
- **Host:** WSL 3.0.5.0 in Consomme networking mode. WSL falls back to it because mirrored networking is not available on this Windows build. IPv4 and IPv6 loopback inside WSL: 20/20 each.

## Why it was rerun

Inside WSL 2.7.10 (VirtioProxy), IPv4 loopback connections were refused unless the listener already had an `accept()` pending (microsoft/WSL#41139, fixed in WSL 3.0.x). Its Windows relay also kept the Windows port of every server-closed connection.

On that host, nine loopback-dependent test files failed identically on this candidate and on 508262803f, and the isolation probe's fake Google server (127.0.0.1) could not be reached. WSL was updated to 3.0.5 by the owner. No product code changed.

## Services after the restart

- **Running:** the production Hindsight (`127.0.0.1:18800`, health HTTP 200), its supervisor loop, embedded PostgreSQL (5433), system PostgreSQL (5432) and cron.
- **Failing:** the `olo-exec-accept` Gmail and Calendar token-renewal units, at boot. Their own logs say the executor's Google grant is 10 days old and Google ends a Testing-mode grant after 7 days, so the owner must run `gmail-consent` / `calendar-consent` again. This is not networking and not this candidate.

## Full Olo suite

A clean `git clone` of the repository, checked out at the candidate (detached, no local changes), on the distro's native filesystem.

Command: `scripts/run_tests.sh -j 6 tests/olo`, with 6 workers because WSL 3.0.5 is slow at concurrent `bind()` (microsoft/WSL#42372).

Result: **150 files, 2,679 passed, 0 failed, 2 skipped**, in 297 s. Every previously loopback-dependent file passed, as did `test_core_guard` (it clones the repository, so it needs a real checkout).

## Isolation probe

Command: `OLO_CANDIDATE=f3ad8e925b79def3af1576dbcfb592c2dce382b8 bash scripts/olo/x2/hindsight_isolation_run.sh stub OUT.json`, from the same checkout. It runs the legacy phase with f3fa3b9e8e, then the candidate.

Result: **overall PASS, 12 of 12 checks**:

1. retention and retrieval;
2. isolation (0 findings in two scans);
3. participant growth;
4. replacement, with every original fact and every observation naming the old spelling gone;
4b. multi-source observations (exercised: 2 removed);
4c. unlinked to linked;
5. retirement;
5b. interrupted replacement on the leased path;
6. historical provider record;
7. business bank;
7b. business fact correction, with the settled models' whole text kept;
8. upgrade rehearsal.

The stub model's notional spend was $0.000139.

Evidence: [`hindsight_isolation_stub_f3ad8e925b.json`](hindsight_isolation_stub_f3ad8e925b.json). Synthetic addresses are masked; no paths, keys or tokens.

## Windows ports

Sampled every minute through the suite and the probe:

| Time | Phase | Bound | TimeWait |
|---|---|---|---|
| 22:28:49 | before the suite | 38 | 28 |
| 22:30:53 | peak, during the suite | 1,379 | 2,959 |
| 22:34:02 | suite finished | 141 | 1,227 |
| 22:35:17 | after the suite | 39 | 132 |
| 22:37:17 | during the probe | 38 | 28 |
| 22:38:28 | probe finished | 37 | 15 |

The WSL relay (`dllhost`) held the Bound ports while the tests' listeners existed and released every one: no leak, unlike WSL 2.7.10.

## The intermittent lease-loss test

**Test:** `tests/olo/test_x2_replacement.py::TestBusinessBank::test_a_lease_lost_after_the_deletion_keeps_the_refresh_owed_and_resumes`. It failed 7 of 12 isolated runs on the Windows-mounted tree, and once in the earlier full run.

**Cause, established:**

- The business bank dates `config:enforced` by the executor configuration file's modification time, to whole seconds (`olo/memory/documents.py`, `_enforced`; "an unchanged file is not resubmitted").
- The test built its configuration with `both_cfg(...)` for every run, which rewrites that file (`tests/olo/memory/test_vault.py`, `executor_config`).
- When a rewrite landed in a later second, `config:enforced` was re-dated and replaced in the same run as `fact:hours`. Sorted first, it took the test's injected lease loss, the run stopped, and `fact:hours` was never deleted.
- The test's assertion assumes only `fact:hours` changed, so it failed.
- The product behaved as specified throughout. A changed configuration is replaced. The interrupted run fails closed. `fact:hours` keeps its earlier rendering, which recall does not admit.

**Correction (this commit):** the test builds the configuration once and uses it for all three runs and the recall. Its five assertions are unchanged.

**Verification:**

| Run | Old fixture (`f3ad8e925b`) | Corrected |
|---|---|---|
| Every write of the configuration file forced into a strictly later second (a scratch pytest plugin wrapping the helper; not committed) | 5 of 5 FAIL, at the same assertion (`fact:hours` still held) | 5 of 5 pass (one write) |
| The test alone, repeated, on the Windows-mounted tree where it was intermittent | 7 of 12 FAIL (before) | 30 of 30 pass |
| Its file through `scripts/run_tests.sh`, file retries off | — | 3 of 3 runs, 28 of 28 tests |

## Outstanding, unchanged

- **Finding D:** a deletion while a consolidation over the deleted facts is in flight can leave an observation stating the deleted wording, citing only surviving facts, which Olo's recall admits. It is pending Fable's decision (`HINDSIGHT_ASYNC_REAL.md`).
- **The Google re-consent above:** the owner's action.
