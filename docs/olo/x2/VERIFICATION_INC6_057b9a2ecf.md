# X2 Stage 2, increment 6: verification of 057b9a2ecf

**Result:** A44.3, A57.6.6, A57.7.1–A57.7.4 and A57.8 are built, and cases 293–305 are each shown by a test. On the exact commit two full Linux suites have no failure, and the recorded verdicts of the three Hindsight stub probes hold no FAIL.

- **Candidate:** `057b9a2ecf1e172406f66e50ec1848b2f606f0d3` on X2, local: one commit on `eb7b3d26fb`, with the code, its tests, the specification and the guide. It follows `e0cba85e96`, which Fable did not accept.
- **Rulings built:** A44.3, A57.6.6, A57.7.1–A57.7.4 and A57.8.
- **Date:** 2026-12-23.
- **Limits kept:** no production access, no paid or live model call, no key file of the owner's read, no real mailbox, no external write. No Hermes core or executor change. No X3 work. `olo/projection.py` is unchanged. Jev dismisses nothing. Nothing pushed or tagged.
- **Status:** not yet reviewed by Fable or Neon.

## What was built

| Ruling | What it does now | Where |
|---|---|---|
| A44.3 | What the business wrote from an unactivated source holds back no later commitment. The later message's writer is told of the gap. On activation the message is a late arrival, and what it changes is replayed for that counterparty alone | `olo/promises/order.py` |
| A57.6.6 | Decisions, commitments and statements each have their own witnesses and their own run of three. A kind that fails three times in a row is not asked for again in the pass; the others go on. What failed the job is said by kind, with what came back | `olo/attempts.py`, `olo/work/run.py`, `olo/work/turns.py` |
| A57.7.1–A57.7.4 | Past the day's ceiling a retry waits for the next day. Work whose failure is no one's is asked for once of a kind in each pass, and in full once that kind has a usable answer. Each request is still admitted against the day's budget | `olo/work/turns.py`, `olo/work/run.py`, `olo/work/report.py` |
| A57.8 | Work that failed before takes one turn after every three attempts at other work, counted across passes, least recently attempted first. Once its kind has a usable answer in the pass, what is unattributed goes by message time again | `olo/work/turns.py`, `olo/attempts.py` |

`olo.db` gains one column, `work_attempts.repeat`: whether an attempt took the turn of work that had failed before. An upgrade adds it. Retries recorded earlier still count as such turns.

## Cases 293–305

All run through the worker's entry point, `olo.runner.main`, with loopback models.

| Case | Shown by |
|---|---|
| 293–295 | `tests/olo/test_x2_unread.py`, tests of those numbers |
| 296–305 | `tests/olo/test_x2_turns.py` (new), tests of those numbers |
| Neither T5 nor the queue (A50) waits for an unactivated source's message | `test_x2_unread.py::test_no_other_hold_reads_an_unactivated_source_as_owed` |

Case 304 has two readings, and both are shown. Where the unanswerable message has already failed once, the answerable one is decided in the first pass. Where neither was ever asked and the unanswerable one is the earlier, nothing yet tells them apart: it is asked first, and the other is decided in the next pass.

**Mutation.** Seventy-four guards were broken one at a time on the committed code, and all are caught. In a first round four had no test that isolated them, though their code was right: a piece's own earlier answer in the same pass, the end of a run of failures, an exception in Olo's code on a first attempt, and retries recorded before the new column. Tests were added for them.

**Figures.** An outage of decisions (HTTP 500), six short messages, the guide's example prices, one pass a minute:

| Daily budget | Passes to the ceiling | Passes to the whole day's budget | When the service returns |
|---|---|---|---|
| $1 | 24 | Not reached in the 34 passes run | Ten passes after the ceiling: all six decided in the first pass. At `e0cba85e96` none was decided until the next day. That none becomes a retry is shown by case 299 |
| $0.25 | 8 | 51 | Not run. By rule nothing more is asked that day |

## Choices made in building it, to confirm

1. **One count of turns for the whole pass (A57.8),** not one for each kind. If a turn is due when a pass begins, it is taken first, before anything in that pass has been answered. Case 305 therefore holds where no turn is due.
2. **An unattributed piece asked after its kind's usable answer is fresh work in every respect:** its attempt counts toward the three before the next turn.
3. **What tests the service past the ceiling (A57.7.2)** is any attempt of the kind, whatever came of it. Where never-failed work of the kind is waiting, that is the test, and unattributed pieces are asked only after it has a usable answer.
4. **Attempts recorded by an earlier build are read by the present rules.** A piece that counted as a retry only through another kind's answer is unattributed again.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off: first run | 186 files, 3,915 passed, 0 failed, 2 skipped, 422.3 s; log SHA-256 `cbc222ef0dda71adcae0a6111e01c88931f5533c00e6639ad3921efd413c78ad` |
| The same, second run | 186 files, 3,915 passed, 0 failed, 2 skipped, 419.0 s; log SHA-256 `947929e420e23fdcf52d0d739f021ebe53d94da4b0a360370c5e42864640517b` |
| Hindsight isolation stub probe, verdicts read from its record (its script exits 0 even on a failure) | 15 of 15 PASS (`hindsight_isolation_stub_057b9a2ecf.json`); log SHA-256 `c47e94af7927797fce62890de34967a6f32b4be1074649fea1fc1338444d14b2` |
| Hindsight derived-memory stub probe, the same | 20 verdicts: 16 PASS, 4 DEMONSTRATED, none FAIL (`hindsight_derived_stub_057b9a2ecf.json`); log SHA-256 `b3039625475d64fb55acf897feef0a5bc8cabbff4b4db62f17c4090e5fe59a54` |
| Hindsight asynchronous stub probe, the same | 23 checks: 22 PASS, 1 DEMONSTRATED, none FAIL (`hindsight_async_stub_057b9a2ecf.json`). Its three notes on the server's own behaviour read as before; one is a refuted assumption about a status `failed`, which Olo does not rely on (A39, A42); log SHA-256 `243da7661112632f7aaaabcc016244bf5671d97497742b24d57625713d8f650f` |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| Hermes core diff | OK: no core changes since `f65af53f28` |
| `scripts/check` | Exit 1, with the same failing checks and 242 blocking findings as `e0cba85e96`; no finding is new |
| Changed files | Code health 0 blocking, 0 advisory |
| Secret and personal-data scan of the unpublished commits, by pattern | Nothing found; the only addresses are synthetic, and the attribution line's |

**Existing tests changed,** each because a ruling replaced what it stated:

- `test_x2_unread.py`: the test that C18 still waited for an unactivated source is replaced by cases 293–295 (A44.3).
- `test_x2_attribution.py`: case 291, in which unattributed work stopped at the ceiling, is replaced by 301 (A57.7.2); in case 281 what never failed is asked first (A57.8); the test of an older database also holds a retry.
- `test_x2_work.py`: two jobs that did not fail now do, since a failing writer and a failing restatement were each alone in their kind (A57.6.6).
- `test_x2_schedule.py`: one function's new name.

## Failures

- **None on the candidate,** in either suite or in any probe.
- **Before the commit,** five existing tests failed on the changed code, each stating what a ruling had replaced (above).
- **Known intermittent:** the `test_hindsight_recovery.py` test named below did not fail here. Its cause remains.
- **Earlier single failures, still not explained:** `test_gmail_draft_writer.py::test_killed_between_the_remote_draft_and_its_record_it_is_recovered_at_start` (`51e71ea7fb`), `test_s5_cron_e2e.py`, `test_draft_conflicts.py`, derived check 6 (`66fac185a5`) and isolation phase 7 (`cecbf7d19d`). None was seen here.

## Carried forward, before unattended production

- **The clock comparison in `olo/projection.py`** (`submitted_at >= now`) is to be decided by the order of Olo's records at the next change to that file, and in any case before unattended production. It can only delay, by no more than the clock's step. The specification's carry-forwards record it.
- **Case 306,** with it: with the clock set back between two runs, the second run settles as lost an operation of the first that the server does not know.
- Until then `test_hindsight_recovery.py::test_a_restarted_server_loses_in_flight_work_that_is_then_resubmitted` is a known intermittent failure with this cause.

## Limitations

- **A long outage can use up the day's budget** (A57.7.3, figures above). Past the ceiling each pass still costs one attempt of each kind, charged at its worst case. Once the budget is gone, all work that needs a model waits for the next day, new mail included. At `e0cba85e96` work asked about before stopped at a quarter of it.
- **Where every pass has room for one attempt,** a piece no one can answer is never attributed. It takes every fourth pass and fails the job in each of those; health names it (A57.8).
- **A failing piece alone in its kind** fails the job until another of its kind is answered in the same pass (A57.6.6).
- **When an outage begins during a pass,** up to three pieces of a kind become retries and the job fails one pass later (A57.6.3).
- **Activating a mailbox with history** holds its counterparties' clocks, and now their later commitments too, until that history is read. For 400 messages that was one pass at `e0cba85e96`, before real model time; it was not measured again.
- New mail waits behind a running pass, up to 20 minutes and one piece. Memory lags one pass (A58). One message no model can judge holds its counterparty's clock until it is judged, unresolved or purged; health names it.
- What the models decide was not measured: every model here is a double. The pass was not run on real mail, nor with a real Hindsight server in the same test.

## What X2 still needs

| Obligation | Waits for |
|---|---|
| The four choices above; disposition | Fable |
| Verification of cases 217–305; that no other hold reads an unactivated source as owed; that a gap stated as of a message covers only the unread messages before it; the isolation probe's recorded verdicts | Neon |
| Miss and false-work rates for each decider; quality of extraction, matching and triage | Labelled material |
| Jev's calibration and an approved threshold set; audit sampling of dismissals | Labelled material; the owner's approval |
| For each source: which thread periods, how long, and from when | The product owner |
| How long new mail may wait behind a running pass | The product owner, before unattended production |
| Acceptance | The product owner |

Not X2's, and not started: X3's launch of turns and ceiling on attempts; provider records' due times (A55); the owner's restoration of a purged message; G1–G10; the preparation and executor obligations of A31–A33.
