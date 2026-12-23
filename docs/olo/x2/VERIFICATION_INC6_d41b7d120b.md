# X2 Stage 2, increment 6: verification of d41b7d120b

**Result:** A44–A59 are built, and cases 217–268 are each shown by a test. On the exact commit, two full Linux suites had no failure and the three Hindsight stub probes pass. The draft writer's single failure on `51e71ea7fb` was not seen again, and its cause is still not known.

One point needs Fable's reading: how a share left unused passes to the others (below, Choices).

- **Candidate:** `d41b7d120b06f3ccc4bd242a7e1aca47a0539c0d` on X2, local. It follows `51e71ea7fb`, which Fable did not accept, and that commit's evidence, `f9aa8f518c`.
  - `b6711ab1cc827937f4a1e2f0b9406efe6d78b96b` is the change: the code, its tests, the specification and the guide.
  - `d41b7d120b` makes two tests of the dispatcher use processes of their own, and corrects a line of the specification and a test's note to match. The code under `olo/` is the same in both.
- **Rulings built:** A44–A59, with A44.1, A51.1–A51.3, A54.1 and A57.1–A57.4.
- **Date:** 2026-12-22.
- **Limits kept:** no production access, no paid or live model call, no key file of the owner's read, no real mailbox, no external write. No Hermes core or executor change. No launcher, no preparation turn, no labelled evaluation, no G1–G10, no restoration of a purge. Jev dismisses nothing. Nothing pushed or tagged.
- **Status:** not yet reviewed by Fable or Neon.

## What was built

| Part | Rulings | Where |
|---|---|---|
| What Olo has not finished reading, which holds the clock | A44, A44.1 | `olo/clock/unread.py` |
| One firing record for every kind; the scan | A48 | `olo/clock/firings.py`, `scan.py`, `commitments.py` (from `olo/clock.py`) |
| Unanswered threads, and the owner's timing policy | A45–A49 | `olo/clock/threads.py`, `policy.py`; `hermes olo thread-timing` |
| The queue, the claims and their budgets | A50–A54.1 | `olo/dispatch/` (new); `olo/agent_trigger.py` keeps the bounds and the launch of one turn; `hermes olo dispatch` |
| A record of each attempt | A57.1–A57.4 | `olo/attempts.py` (new) |
| Shares, turns, and what a job's result says | A56, A57 | `olo/work/run.py`, `turns.py`, `owed.py`, `settings.py`, `report.py` |
| The neutral wording by rule | A59 | `olo/discovery/passes.py`, `items.py` |
| Amended rulings, decisions, limitations, carry-forwards; the guide | all | `docs/olo/SPECIFICATION.md`, `docs/olo/README.md` |

## Cases 217–268

Each has at least one test named after its number. Cases 243, 244, 249 and 250 are the amended ones.

| Cases | File | How |
|---|---|---|
| 217–223, 254–258 | `tests/olo/test_x2_unread.py` | 217–219, 221, 223, 256 and 257 through the worker's entry point, `olo.runner.main`; the rest through discovery and the commitment writer |
| 224–237 | `tests/olo/test_x2_threads.py` | Messages through the worker and discovery, then the clock; 224 also through the entry point |
| 238–244, 264–268 | `tests/olo/test_x2_dispatch.py` | A stand-in launcher that starts no turn; four processes at once for 267; a process that ends in the middle of its launch for 266; a store opened again for 241; the command itself for 268 |
| 245–252, 259–263 | `tests/olo/test_x2_schedule.py` | The entry point, with loopback models and a time the test controls |
| 253 | `tests/olo/test_x2_work.py` | The entry point |

What the mandate asked for by name:

| Asked | Shown by |
|---|---|
| The actual scheduled entry point | The table above; `test_trusted_runtime.py` runs the installed job under the scheduler |
| Crash recovery | 224 (a crash at any write), 241, 266, `test_an_attempt_whose_process_died_is_tried_after_the_rest`, and the killed runs of `test_x2_work.py` |
| Concurrent claims | 267, four dispatchers at the last unit of budget; 241, the store's own refusal |
| Starvation | 249, 250, 259, 260, and `test_messages_no_service_ever_answers_are_told_from_an_outage` |
| Authority | A timing policy only from the bound owner; every refusal before a claim (264); nothing written to olo.db by a queue, a claim or a run (240, 268) |
| Participant isolation | 234 and 235 for threads; the whole-run check of `test_x2_work.py` |
| Withholding does not wait for projection | 252: a commitment retracted by the pass is returned by no reader while the bank still holds its confirmed copy |

**Mutation.** Forty-two guards of the new code were broken one at a time, on the working tree before the commit. Thirty-seven were caught at once. The other five had no test that isolated them, though their code was right: a commitment outcome owed (A44), another party's unread message in the thread, a matter already handed off, a boundary moved later, and a policy changed between a scan and its write (A47). Tests were added for each, and all forty-two are now caught.

**Time.** With 500 messages of history the first pass took 6.2 s, and one with nothing to do 0.5 s; `51e71ea7fb` took 4.4 s and 0.2 s. When 160 threads of 320 messages fell due together, the pass fired and decided them in 21 s under a profiler, about 0.1 s each. The cost of each grows with its counterparty's record.

## Choices made in building it, to confirm

The specification lists these too (section 11, The clock and the scheduled pass).

**For Fable first: how an unused share passes on (A57.1).** A57.1 says a share left unused passes to the others; case 250 says failing work takes no more than the retry share in any pass. When fresh work leaves time, both cannot hold for retries. As built, retrieval and retries never pass a quarter of a pass each; what they leave goes to fresh work, and what fresh work leaves goes unused. **The alternative** lets retries use the time once no fresh work is left, which clears a backlog of failures sooner and needs case 250 read as "while fresh work waits".

1. **What holds the clock (A44).** Every observed signal of whatever source, so an undecided message of a source not yet activated holds it too. A44 also holds a thread's firing, and its due signal's decision, for the parties of its last message.
2. **"Recorded since M's decision" (A47).** An earlier message of the thread that arrives late counts, so nothing fires for M. An item's own rewording does not count. A decision made before this build has no recorded place, and no thread fires on it.
3. **A thread's words name the author** by the address on the message.
4. **Turns (A57.3).** One retry after every three attempts at fresh work, counted across passes.
5. **A failing service (A57.4).** Three pieces unanswered in a row end the asking. If the service then answers something, the earlier ones failed on their own and become retries. A refusal of the request itself (HTTP 400, 413, 422) is the work's own failure; any other is the service's. An attempt whose process died is a retry.
6. **The basis of an attempt** is what is owed and the message's own basis, not all that a request would show.
7. **A request larger than a whole day's budget** is the work's own failure: no later day covers it.
8. **An exception in Olo's code on one piece** counts as a step that raised (A56): the job fails, and the rest goes on.
9. **No generative section** fails the job only once a source is activated.
10. **Jev over its budget** counts as Jev not answering.
11. **The queue (A50).** An item's urgency is the highest of its signals' latest decisions. A hidden audience is kept out as an undetermined one is, since both may only be handed off (K3).
12. **With no ceiling of attempts configured** no turn may start.
13. **A launch that fails without saying that no process exists** leaves its claim unknown.
14. **A share may run over** by the one request already begun.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off: first run | 184 files, 3,855 passed, 0 failed, 2 skipped, 401.4 s; log SHA-256 `f8a026771e179f4c933424c12133212990d4ba57881b3b983a1b2c85a41e451f` |
| The same, second run | 184 files, 3,855 passed, 0 failed, 2 skipped, 389.5 s; log SHA-256 `2a7eadc52b7672c90e3b4e0e86ea6760085d279e8bac992b8a6e5a40d7c3fefa` |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| `scripts/check` | Exit 1, with the same seven failing checks and 242 blocking findings as the accepted `ef14aad96e` |
| Changed files | Code health 0 blocking, 0 advisory |
| Hermes core diff | OK: no core changes since `f65af53f28` |
| Hindsight isolation stub probe | 15 of 15 PASS (`hindsight_isolation_stub_d41b7d120b.json`); log SHA-256 `ac76dbeae25134f0ef593db6c58748f9a6c95b3751666c454d2c57e36405db7e` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_d41b7d120b.json`); log SHA-256 `ebf231bc760a43a17466478195f98bcd45cd781ca043ecfabb5bad92ea88fc7b` |
| Hindsight asynchronous stub probe | 23 of 23 without FAIL (`hindsight_async_stub_d41b7d120b.json`); log SHA-256 `b0e2f0016c1c183fdb0ccdf4a59cd65475fcc3bccdb7951c39653db4351e30ad` |
| Secret and personal-data scan of the unpublished commits, by pattern | Nothing found; the only addresses are synthetic, and the attribution line's |

**Before the commit.** One full run of the working tree had 3,839 passed, 11 failed and 2 skipped. All eleven were of that copy: it had no Git history, which nine tests of the core guard need, and it held uncommitted scratch files, which two build checks refuse. On the commit they pass.

**Existing tests changed.**

- `test_agent_trigger.py` lost the tests of the old claim, which `olo/dispatch/` replaces.
- `test_x2_work.py`: a pass stopped by its budget now exits 0, and Jev's silence no longer fails a job (A56). An expanded item with nothing readable is no longer asked for (A59).
- `test_x2_operator.py`: Jev's silence is reported since when, and does not degrade the work stage.
- `test_x2_clock.py`, `test_x2_a29.py` and `test_x2_promise_authority.py`: messages are read to the end before a due signal is expected (A44).

## Failures

- **On this candidate:** none, in two full runs with retries off. `b6711ab1cc` was not run in full: its verification was stopped to correct the two dispatcher tests.
- **Still not explained:** `test_gmail_draft_writer.py::test_killed_between_the_remote_draft_and_its_record_it_is_recovered_at_start`, which failed once on `51e71ea7fb` (`VERIFICATION_INC6_51e71ea7fb.md`). The executor asked for an operator's reconciliation instead of recording the draft as recovered: the safe outcome. The test passed in both runs here, which does not explain the failure. `olo/executor/` is unchanged.
- **Earlier single failures, also not explained and not seen here:** `test_s5_cron_e2e.py`, `test_draft_conflicts.py`, derived check 6 (`66fac185a5`) and isolation phase 7 (`cecbf7d19d`).

## Limitations

- **New mail waits behind a running pass:** up to 20 minutes and one request. Accepted for X2 (A57).
- **Memory lags one pass** (A58).
- **One message no model can judge holds its counterparty's clock and later commitments,** until it is judged, unresolved or purged. Health names it.
- **An unknown claim stops every further attempt** at that version until X3 can prove the turn ended.
- **An item past its ceiling of attempts** is refused with that reason, but no one is shown it until X3.
- What the models decide was not measured: every model here is a double.
- The pass was not run on real mail, nor with a real Hindsight server in the same test. The probes run projection and recall against a real server.
- An execution whose outcome is uncertain is in the executor's own ledger, which the worker cannot read.

## What X2 still needs

| Obligation | Waits for |
|---|---|
| Miss and false-work rates for each decider, on labelled material with cold signals | Labelled material |
| Quality of extraction, matching and triage, with the two requests A12 and A13 changed | Labelled material |
| Jev's calibration on `jev-1.16.0`, and an approved threshold set, before it may dismiss | Labelled material; the owner's approval |
| Audit sampling of dismissals | Dismissal being allowed |
| For each source: which thread periods, how long, and from when | The product owner. Fable recommends beginning with "the business wrote last" alone |
| How long new mail may wait behind a running pass | The product owner, before unattended production |
| Verification of cases 217–268 and of choice 10's check (I11) | Neon |
| Disposition, and acceptance | Fable; the product owner |

Not X2's, and not started: the turn's launch, the worker's collection of claims, `preparing` and the ceiling on attempts (X3); provider records' due times (A55, X3); the owner's restoration of a purged message, before production; G1–G10, before X3; and the preparation and executor obligations of A31–A33.
