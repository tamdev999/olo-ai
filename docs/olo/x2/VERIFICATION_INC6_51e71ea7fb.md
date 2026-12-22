# X2 Stage 2, increment 6: verification of 51e71ea7fb

**Result:** the clock fires, and the worker runs the whole of discovery on schedule. Cases 17, 41, 74–79, 90, 111 and 178 are shown by firing, and the pass is shown through the worker's own entry point. The three Hindsight stub probes pass on the exact commit. The full Linux suite ran twice on it: the first run had no failure, the second had one, in an executor test this change does not touch. I could not reproduce it, and its cause is not known.

Two parts of X2 are not built, because no ruling says what they are: due signals for unanswered threads, and the dispatcher's claim and queue. Both are set out below for Fable.

- **Candidate:** `51e71ea7fbfd9881febe4208c96a6ca682c752b8` on X2, local, three commits on the published `1dec123e32`.
  - `00371e300f` is the increment: the code, its tests, the specification and the guide.
  - `1086cc508f` and `51e71ea7fb` each correct one test, for a failure of the suite described below; the second also adds two notes to the specification. The code under `olo/` is the same in all three.
- **Date:** 2026-12-22.
- **Limits kept:** no production access, no paid or live model call, no key file of the owner's read, no real mailbox, no external write. No Hermes core or executor change. Nothing pushed or tagged.
- **Status:** not yet reviewed by Fable or Neon.

## What was built

| Part | Where |
|---|---|
| The clock and its firing record | `olo/clock.py` (new) |
| The scheduled pass, its settings and what it reports | `olo/work/` (new) |
| The worker: collection, then the pass, whatever the collection did; failed identity settlements tried again | `olo/runner.py` |
| Health and status | `olo/health.py`, `olo/hermes_plugin/cli.py` |
| The operator's single view | `olo/hermes_plugin/cli_operator.py` |
| The owner's commands: `boundary`, `retry-policy`, `source` | `olo/hermes_plugin/cli_source.py` (new) |
| Restating what a purge withheld | `olo/discovery/passes.py`, `olo/discovery/items.py`, `olo/purges/effects.py` |
| Asking a mailbox again for a message's content, from its own scheduled adapter | `olo/adapters/` |
| As-built section, open decisions, carry-forwards; the guide | `docs/olo/SPECIFICATION.md`, `docs/olo/README.md` |

## What each requirement of the mandate is shown by

Tests of the pass run `olo.runner.main` over a synthetic mailbox. Models are loopback endpoints named in a `config.yaml`, and each request is recorded.

| Requirement | Shown by |
|---|---|
| Fires once for each commitment and due time | `test_x2_clock.py`: 74, 77, two due together, scans at once, a crash at any write, a clock that steps back |
| Eligibility | 75, 76, 79, a source not activated, a change between the scan and its transaction |
| Late attribution; a timely firing supersedes the flag | 78, 111, `test_a_timely_firing_supersedes_the_late_flag` |
| Replay, retraction, purge | 41, 78, 178, a promise found again after a retraction |
| `tend` before discovery, with retrievers | `test_x2_work.py`: missing content asked for, then decided once it is read |
| `settle_by_rule` and the clock without a model, a budget or discovery | `test_rules_and_the_clock_need_no_model`, with the model down and with none configured |
| Undecided and refused decisions retried | Down, over budget, a writer that fails, a run killed at four places |
| Chronological replay | A promise that arrives after the message that kept it |
| Changes while a model answers | A new message, and a purge, during a request |
| Restatement (E3, A31) | A withheld statement, an expanded item, an item with nothing readable, a restatement that fails |
| Configuration; Jev pinned, not dismissing, reported when unavailable | Each kind of wrong section refused by name; Jev down; a certain "no work" from Jev |
| Two passes at once; a lease taken | Each thing done once; the pass that lost its lease stops and reports no success |
| Participant isolation | No request in a whole run holds another counterparty's address, words or commitments |
| Operator and health | `test_x2_operator.py`: K3's single view, merged handoff reasons, decisions owed with the oldest, failed identities, a stalled pass |
| Owner's commands | Refused with no owner bound; wrong values refused with nothing written; the next run decides once a source is activated |

**Mutation.** Twenty-two guards of the clock and the pass were broken one at a time, on the working tree before its last tidying. Nineteen were caught at once. Tests were added for two, now caught. The last, the pass's own check that a source is activated, changes nothing when removed: discovery refuses such a source itself.

**Time.** With 500 messages of history, the first pass took 4.4 s and one with nothing to do 0.2 s. With 2,000 it took 37.7 s and 0.7 s. The growth is in gathering candidates, which was not changed.

## Known defects

| Defect | Reproduced | Corrected |
|---|---|---|
| The Gmail paging test took the wrong run as the latest | With the clock stepped back between two runs, every time; never with it stepped forward | The test and `hermes olo status` order runs by record |
| `conditions()` failed on a partly initialised database | Yes | It reports nothing for it |
| A refresh folded into an operation older than the hundred listed was taken for a new one | Yes, with a server double | An operation not on a full list is new only if it stands above the oldest one noted |
| **Found here:** the installed supervisor's test (`test_trusted_runtime.py`) can stop the unit after the server answers and before a pass has recorded it | With that pass delayed by 12 s, the old test fails with the same assertion; the corrected one passes | The test waits for the record. The supervisor was right: such a start is unconfirmed |

Assessed and left as recorded: a model reply that reports no tokens; a token count beyond 2^63; the lifecycle lock's permissions; two clock comparisons that settle nothing.

## For Fable

### Needs a ruling before X2 can be accepted

1. **When an unanswered thread is due.** X2's acceptance asks for exactly one due signal, timed from a default the owner states. Nothing says what form and scope that default has, which threads qualify, what counts as answered, what the time is measured from, or what a boundary, a later message, an open item, a purge or an unsettled audience does.
   - **A, recommended:** an owner-approved, versioned record for each source, as for A19. Measured from a counterparty's last message; one signal for that message and that time; none before the boundary.
   - **B:** one default for the business.
   - **C:** only from a wait the preparation agent requests, in X3, moving the acceptance line there.
2. **The dispatcher's claim and queue.** What may be queued, the order, one turn for each item, budgets and the item version are ruled. Not ruled: who records `preparing`, since claims are in the agent's own database and only the worker writes olo.db; what a failed turn on the same version means, while today's claim is once for ever; and what X2 delivers with nothing to start.
   - **A, recommended:** in X2, a claim by item and version and a queue read from olo.db, starting nothing and changing no status.
   - **B:** all of it with X3's preparation, moving the acceptance line.
3. **A provider record past its stated time** (an invoice, an event). Recommended: decided with the record types, in X3.

### Choices made in building it, to confirm

1. **The clock does not wait for messages no model has judged.** A6 asks only whether the counterparty is settled. With the model down, a promise can fire although an undecided message kept it; when the due signal is decided, it says so.
2. **A due signal belongs to the source whose message states the due time,** and waits while its counterparty is unsettled. It is no interaction, timeline entry or memory document.
3. **Its words are made by code when it is read,** with whatever has been recorded since.
4. **Every incomplete pass is a failed job.** Anything left undecided, a refused model section, or Jev unavailable gives exit code 1.
5. **The pass comes after memory projection,** so what it writes is projected by the next run. It starts nothing new after 20 minutes.
6. **With no model configured** only history, which needs none, is decided. The rest is reported as owed.
7. **After a purge that leaves nothing readable,** the neutral wording stands and the statement stays owed. An expanded item is asked for all the same, since it has no wording and others wait on it.
8. **Jev cannot dismiss because no approved threshold set is in force** and no command can put one there. There is no separate switch.
9. **An undetermined item is shown under its identity question** and not counted as a handoff.
10. **A model section must say how the model reasons or give an output limit.** `jev-1.16.0` is fixed in code.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off: first run | 180 files, 3,757 passed, 0 failed, 2 skipped, 505.5 s; log SHA-256 `5c39bc52922cc12f677e79ca22a81d5bbd9c52759ce28127b372a2c849b93155` |
| The same, second run | 180 files, 3,756 passed, **1 failed**, 2 skipped, 426.7 s; log SHA-256 `6d83b1f0dc67d9d2c41d23272e7228cb01463884d435890ff0a55626051af1c8` |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| `scripts/check` | Exit 1, with the same seven failing checks and 242 blocking findings as the accepted `ef14aad96e` |
| Changed files | Code health 0 blocking, 0 advisory |
| Hermes core diff | OK: no core changes since `f65af53f28` |
| Hindsight isolation stub probe | 15 of 15 PASS (`hindsight_isolation_stub_51e71ea7fb.json`); log SHA-256 `e01788fc5d8fa08bd87115d860c79a45611db7e4ae4bb51c178b75e48686fa9b` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_51e71ea7fb.json`); log SHA-256 `6348daca8f45b5a4b604f20645bc53f399b30eefb8573bf611c3c563bf8acbd6` |
| Hindsight asynchronous stub probe | 23 of 23 without FAIL (`hindsight_async_stub_51e71ea7fb.json`); log SHA-256 `248ca7c8a452d73f58e05ebd175025def48bb9ab6632f1b9e9a17d30a3655916` |
| Secret and personal-data scan of the commit, by pattern | Nothing found; the only addresses are synthetic, and the attribution line's |

**Runs before the commit.** A run of the working tree had 3,745 passed, 12 failed and 2 skipped. Eleven failures were of that copy: it had no Git history and held uncommitted scratch files. The twelfth was the supervisor's test above.

**Existing tests changed,** besides those corrections: `test_cron_e2e.py` names the source whose failed run it looks for, since the pass now records a run too. Three tests that list what waits on a person have three new entries, all zero. The loopback model servers shut down faster. Five files had notes saying the clock was not built.

## The suite's failures

The first two were explained and reproduced, then corrected. The third is not explained. Retries were off throughout.

- **On `00371e300f`:** 3,756 passed, 1 failed, 2 skipped (log SHA-256 `8fc9a232834669b61c076aaa2bab0a1cb8b5c1f6436571d24231ebd850ec4604`). `test_x2_discovery.py::test_bcc_recipients_restrict_context_and_appear_in_no_other_request` found the letters `bcc` in the request it records.
  - They were in a SHA-256 value: Olo's own digest of what was judged, which is sent to no model. **Nothing had leaked.**
  - The test's unknown recipient gets a new random contact ID in each run, so the digest is new too, and spells `bcc` in about 1.5% of runs.
  - With a digest that spells it, the old test failed 12 times of 12 and the corrected one passed 12 of 12. The check has been there since increment 2.
- **On `1086cc508f`:** 3,756 passed, 1 failed, 2 skipped (log SHA-256 `fa388202996848262d0601891826a604e9b860c129f43094aa0d34b20f6291b0`). `test_trusted_runtime.py::test_the_unattended_scheduler_runs_the_jobs_inside_the_boundary_across_a_restart` waited 120 s for a job that did not run.
  - **This increment brought it out.** The job now runs the pass after its collection. The test made the job due again once the collection was recorded. The job then finished, and the scheduler computed its next run again, as it always does.
  - With the pass 8 s longer, the old test fails the same way and the corrected one passes.
  - In use this loses nothing: the scheduler alone sets that time, and the job runs at its next one.
- **On this candidate, second run:** `test_gmail_draft_writer.py::test_killed_between_the_remote_draft_and_its_record_it_is_recovered_at_start`. **Not explained.**
  - After a kill, the executor's start reads the mailbox to find the draft it had made. It asked for an operator's reconciliation instead of recording the draft as recovered. That is what it does whenever such a read is unclear, and it is the safe outcome: the draft is never made again.
  - The test does not say why the read was unclear. Changed to say so, it passed 181 times of 181, eight at a time.
  - `olo/executor/` is unchanged since the published commit, and the test passed in the other three full runs of these commits.

## Limitations

- The scheduled job is the source's own, so a source is not collected again until its pass has ended: at most about 20 minutes, against the scheduler's own limit of an hour.
- What the models decide was not measured: every model here is a double. Quality belongs to the labelled evaluation.
- The pass was not run on real mail, nor with a real Hindsight server in the same test. The probes run projection and recall against a real server.
- An execution whose outcome is uncertain is in the executor's own ledger. The worker cannot read it, so status does not show it.
- A provider that keeps failing on many old messages could use the 20 minutes before newer ones are reached.
- Causes still not known: the draft-writer failure above, and, not seen here, earlier single failures of `test_s5_cron_e2e.py` and `test_draft_conflicts.py`, derived check 6 (`66fac185a5`) and isolation phase 7 (`cecbf7d19d`).

## What X2 still needs, beyond this increment

| Obligation | Waits for |
|---|---|
| Due signals for unanswered threads | A ruling (1 above) |
| The dispatcher's claim and queue | A ruling (2 above) |
| Miss and false-work rates for each decider, on labelled material with cold signals | Labelled material |
| Quality of extraction, matching and triage, with the two requests A12 and A13 changed | Labelled material |
| Jev's calibration on `jev-1.16.0`, and an approved threshold set, before it may dismiss | Labelled material; the owner's approval |
| Audit sampling of dismissals | Dismissal being allowed |
| Verification by the auditor, and the owner's acceptance | Neon, Fable, the product owner |

Not X2's, and not started: the owner's restoration of a purged message, before production; G1–G10, before X3; and the preparation and executor obligations of A31–A33.
