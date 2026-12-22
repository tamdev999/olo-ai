# X2 A37–A43: verification of ef14aad96e

**Result:** A37–A43 are built, the host-restart route (A42) included. Which restart settles a cancelled operation is decided by the order of Olo's own records and by the process the operating system shows to be answering, never by a time. Technical Neon's B1 and Fable's restart during a run were reproduced on the previous candidate and no longer occur. Process and port attribution is established on the supported host, with nothing weaker put in its place. Cases 195–216 are demonstrated. The three stub probes pass on the exact commit. The full Linux suite ran twice on it: the first run had one failure, in a Gmail test this change does not touch, and its cause is shown below; the second had none.

- **Candidate:** `ef14aad96e51fbc6d8a7aaebf25d055e1784342b` on X2, local, two commits on the evidence head `cb7b7f9282`. It replaces `fa7d6ce72b`.
  - `73490cf462` is A37–A43: the code, its tests, the probes and the specification.
  - `ef14aad96e` corrects one test of the installed supervisor, which read a start as a single row, and gives the two new rows a readable text.
- **Date:** 2026-12-22.
- **Limits kept:** no production access, no host restart, no paid or live model call, no real mailbox. Nothing was pushed or tagged.
- **Status:** not yet reviewed by Neon.

## What changed

| Part | Where |
|---|---|
| The lifecycle record, the stamp, the upgrade and what settles an operation | `olo/hindsight/lifecycle.py` (new) |
| A start's three records, who answers on the port, adoptions; the comparison of times removed | `olo/hindsight_service.py` |
| Waiting operations and the route health names for each | `olo/hindsight_unsettled.py` |
| The stamp, in the transaction that records a cancellation or failure; kept when a swept refresh changes hands | `olo/projection.py`, `olo/hindsight/refresh.py` |
| The reconciliation after a restart uses the same order | `olo/hindsight_reconcile.py` |
| A37–A43; A28 extended; as-built notes; the one-way upgrade and what waits after it | `docs/olo/SPECIFICATION.md`, sections 5, 6 and 11; `docs/olo/README.md` |

## The two failures, reproduced

The same three tests on both commits, through the projection stage and the supervisor.

| Situation | `fa7d6ce72b` | This candidate |
|---|---|---|
| B1: the clock steps back 0.5 s after a restart, then a retain is cancelled on the new process | The changed rendering was sent (2 submissions) beside the cancelled retain | Waits (1 submission) |
| B1 with a step of 30 s | The same | Waits |
| Fable: a restart during a run, no clock step | The same | Waits |

## Attribution on the supported host

WSL 3.0.5 with Consomme networking, kernel 6.18.58.1.

- **An ordinary connection does not show who answered.** WSL carries TCP for 127.0.0.1 out to Windows and back, so the server's end names the relay's port. At most about one connection in five could be attributed.
- **A connection held to the loopback device does.** It stays in the Linux kernel, whose socket table then names both ends. Olo asks over such a connection. It must find both that the identified process listens on the port and that it holds the server's end of the connection answered.
- **Listening alone is not enough.** Two processes can listen on one port; the connection named the right one every time.
- **Windows and WSL could not both hold the port.** Whichever came second was refused.

| Shown with | Result |
|---|---|
| The real Hindsight 1.2.1, started by Olo's supervisor, on ::1 and on 127.0.0.1 (probe check 8) | 40 of 40 answers attributed on each; another process named in its place refused on each |
| Test servers on 127.0.0.1, two on one port, and a foreign server beside Olo's living process | `TestWhoAnswers`, on Linux |
| The installed supervisor run by systemd, on 127.0.0.1 | `test_trusted_runtime.py`: each start begun, started and confirmed |

## For Fable

Each is built as described and is in section 11 of the specification.

1. **A third outcome.** An answer can be neither the identified process's nor shown to be another's: the connection is already closed, or the socket table may not be read. It is recorded as nothing. It confirms no start and is no adoption.
2. **Any HTTP answer from a server Olo did not identify is an adoption,** also a wrong key, no key asked for, or an error. A40 defines it by who answers. If the identified process dies between answering and being looked up, that too is recorded as an adoption: it errs towards waiting.
3. **A start that fails to create a process stays an adoption,** by A40's own words. The configuration, the program and the key file are checked before the start is begun, so those errors do not leave one.
4. **An adopted server is recorded again under a new boot.** Otherwise a host restart under one would never be on record, and A42 could not release its operations.
5. **What supervision cannot see.** A server that came and went between two passes is in no record.
6. **The reconciliation after a restart** now uses the position, as you suggested. The first run after the upgrade reconciles each bank once more.
7. **Earlier tests changed, by the ruling:** in `test_hindsight_service.py`, `test_x11_supervision.py`, `test_x2_async_operations.py` and `test_trusted_runtime.py`. Stand-in servers now say who answers, the tests of restart evidence state it by order, and lists of events allow for a start's other two records.

## For the product owner

After the upgrade every operation cancelled earlier waits again, including those the earlier rule had released. One restart by Olo's supervisor releases them where no adoption is on record; otherwise only a host restart does. `hermes olo status` says which for each. When to do it in production is your decision, and nothing makes it automatic.

## Cases

In `tests/olo/test_x2_a37.py`, 81 tests. Boot identities are set by the tests: no host was restarted.

| Case | What it shows |
|---|---|
| 195 | Clock back 0.5 s and 30 s: the retain stays unsettled and its document is named; nothing deleted, sent or consolidated. A second test shows no refresh requested |
| 196 | A restart during the run that cancels: unsettled |
| 197 | A confirmed restart after the cancellation: settled, the changed rendering replaced, the open retirement final. Once more with real processes and ports |
| 198 | The new process answers a cancellation before its start is recorded: that start does not settle it, the next does |
| 199 | Begun and identified settles nothing, nor does an earlier healthy time that reads later, nor an answer nobody attributed. Confirmed settles |
| 200 | An answer while the identified process does not hold the port is an adoption. Also with a real foreign server and the supervisor's own probe |
| 201 | 197 to 200 with the clock 30 minutes back and forward: the same answers |
| 202 | A child's cancellation repeated after a restart moves the stamp forward |
| 203 | A worker-failed retain behaves as 195 and as 197; a refused one is settled at once |
| 204 | A new Olo process sees the same at each stage |
| 205, 206, 208, 211 | An adoption since, a start never identified, a stop in force, a legacy operation with an adoption: unsettled however often the supervisor restarts it |
| 207 | An adoption and a lost start after the settlement leave it settled |
| 209, 210, 212 | A database as the earlier build leaves it: waits after the upgrade, listed by health, released by one confirmed restart. A second migration moves no stamp. One timed at or before the first start, or unreadable, is not released. Interrupted, the upgrade leaves nothing |
| 213, 214 | Those four settle after a record under a new boot identity and not under the same one, nor where the identity is missing at the stamp, since, or always |
| 215 | The route named for each operation; never a supervisor restart for 205, 206, 208 or 211 |
| 216 | In 195, 196, 205 and 209: nothing changed is deleted or sent, the retirement stays open, the invalidation stays owed, only the identical rendering is sent again, only the timed-out retain was cancelled, and no process or record of the supervisor changes. An unhealthy server is restarted no sooner |

**A real upgrade.** `fa7d6ce72b` wrote a database with a cancelled retain and a later restart, and counted it as settled. This candidate opened it: the retain waits, with one route named, a second migration changes nothing, a start not yet confirmed releases nothing, and the confirmation does.

**Mutation.** Sixty guards were broken one at a time. Fifty-two were caught at once. Tests were added for the other eight, and all sixty are now caught. These ran on the working tree that became `73490cf462`.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off: first run | 177 files, 3,659 passed, **1 failed**, 2 skipped, 406.3 s; log SHA-256 `7bd46bfd43fe06dca13be09632d4ed3531aad25bedb19e2b2e336d6012eeffda` |
| The same, second run | 177 files, 3,660 passed, 0 failed, 2 skipped, 397.1 s; log SHA-256 `588ca2337679099a8dfe9e04022d6d93575e09c1e50930b5b292d102cb03637f` |
| Earlier Increment 5 tests, their files unchanged | `test_x2_a22.py` 12, `test_x2_a23_a24.py` 50, `test_x2_purge_order.py` 9, `test_x2_a25.py` 59, `test_x2_a26.py` 40, `test_x2_a29.py` 98, `test_x2_a36.py` 49, all passed |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| `scripts/check` | Exit 1 with the same seven failing checks and 242 blocking findings as `fa7d6ce72b` |
| Hermes core diff | OK: no core changes since `f65af53f28` |
| A database written by the published build, upgraded, killed on the way and restarted (A25) | As before: 5 purged copies removed and audited, the 2 new ones kept, and a separate reader given only those two |
| **Hindsight asynchronous stub probe** | **23 of 23 without FAIL** (`hindsight_async_stub_ef14aad96e.json`); check 8 is new. The cancelled operation was unsettled before the restart and settled after it. Log SHA-256 `6de6d565c6db51056aea1cc3016dd1cb424f594785cf33aa4beeb1b62a6ba94a` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_ef14aad96e.json`); log SHA-256 `273c0768283b5e92c46f79e2ba04f5806e4974864c00a871ef12f4b0808eb33e` |
| Hindsight isolation stub probe | 15 of 15 PASS (`hindsight_isolation_stub_ef14aad96e.json`); log SHA-256 `739faebff290656a7acd525b873694a4bc25a8ac48a0ce231776286ae0382f00` |
| Probe evidence | 0 key-like strings; the only address is the synthetic `owner@biz.example` |
| Changed files | ruff clean; code health 0 blocking, 0 advisory |

## The suite's failures

- **On the candidate, first run:** `test_gmail_backfill_paging.py::test_a_page_token_google_refuses_fails_the_run_visibly_and_keeps_the_cursor`. The run failed visibly, as it should; the test then looked up "the latest run" by its start time and got the earlier one. This machine's clock steps back about every 31 s, by 1.0 to 2.3 s during the probes. With a step of 5 s forced between the two runs the same assertion fails every time, on `fa7d6ce72b` as on this candidate; without a step it passes on both. That a step fell there in the suite was not recorded, only that they occurred throughout. The test was left as it is, being outside this mandate; it should order by record.
- **On `73490cf462`,** the first of the two commits: `test_trusted_runtime.py::test_the_hindsight_service_outlives_scheduler_ticks_and_stops_cleanly` failed because a start now has three records. Caused by this change, and corrected in `ef14aad96e`. The rest of that suite passed: 3,659 passed, 1 failed, 2 skipped (log `2eb2e798b952eb6453a0f52d165cc4ed8d97d6266fd35ef98f59a3ea8cfe452e`).
- **Not seen in these runs, causes still not known:** the earlier failures of `test_s5_cron_e2e.py` and `test_draft_conflicts.py`, and derived check 6 (`66fac185a5`).

## Not built, and owed

- **For Fable, unchanged and still by the clock,** as the ruling has it: the count of consolidations since the last clear, and the report of whether an unconfirmed copy is the latest submission.
- **Neon's non-blocking remark** on a refresh folded into an operation older than the hundred listed was not part of the mandate and was not built.
- As at `fa7d6ce72b`: the clock's firing in case 178 and the scheduled restatements (Increment 6), the owner's restoration, the product owner's decision on learned memory after a purge, and G1–G10 before X3.
