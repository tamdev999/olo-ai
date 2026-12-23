# X2 Stage 2, increment 6: verification of e0cba85e96

**Result:** A44.2, A47.1 and A57.5–A57.7 are built, and cases 269–292 are each shown by a test. On the exact commit the three Hindsight stub probes pass. Of two full Linux suites, the first had no failure and the second had one, whose cause is known, older than this work and harmless (below, Failures).

Two points need Fable's reading (below, Questions).

- **Candidate:** `e0cba85e9650194ec35f29a549530ba93eabbc6d` on X2, local. It follows `d41b7d120b`, which Fable did not accept, and that commit's evidence, `af905482cd`.
  - `547354d76ac46a72e55c1ad65c2d6a6885ccd15c` is the change: the code, its tests, the specification and the guide.
  - `bb3c81ec636f2b9d8e9427268e7872491b2a4a01` corrects a defect the full suite found in it (below, Failures).
  - `e0cba85e96` changes only the isolation probe, to what A44.2 now requires. The code under `olo/` and the tests are those of `bb3c81ec63`.
- **Rulings built:** A44.2, A47.1, A57.5, A57.6 with A57.6.1–A57.6.5, and A57.7.
- **Date:** 2026-12-22.
- **Limits kept:** no production access, no paid or live model call, no key file of the owner's read, no real mailbox, no external write. No Hermes core or executor change. No X3 work. Jev dismisses nothing. Nothing pushed or tagged.
- **Status:** not yet reviewed by Fable or Neon.

## What was built

| Ruling | What it does now | Where |
|---|---|---|
| A44.2 | A message of an unactivated source holds no firing and no decision. It is a gap in its counterparty's record, told without content to the pass that decides, never to Jev | `olo/clock/unread.py`, `olo/waits/gaps.py`, `olo/boundary.py` |
| A47.1 | An earlier message that arrives late holds a thread's firing only until it is decided | `olo/clock/threads.py`, `olo/discovery/items.py` |
| A57.5 | Unchanged in code; the last sentence of A57.1 is replaced in the specification | `olo/work/run.py` (its text) |
| A57.6 | Each attempt records its pass, and whether the service gave a usable answer in it. Whose failure a failure was is read from that record and never written, so neither the order of the two nor a crash between them can change it | `olo/attempts.py`, `olo/work/run.py`, `turns.py`, `settings.py` |
| A57.6.5 | Health names every piece whose failure is not attributed, with its attempts and what came back | `olo/work/report.py` |
| A57.7 | Each row of the usage ledger says whether it paid for work that had failed before; past a quarter of the day's generative budget no more of it is asked | `olo/models/usage.py`, `olo/work/settings.py` |
| Condition of choice 11 (K3) | An item only a person can take on is listed as a handoff from the moment it opens | `olo/work/report.py` |

`olo.db` gains three columns: `work_attempts.run`, `work_attempt_ends.usable` and `model_usage.again`. An upgrade adds them, and an attempt recorded before it is attributed by no answer.

## Cases 269–292

Each is in a test named after its number. They run through the worker's entry point, `olo.runner.main`, with loopback models; only two of the three tests of 269 and two of the four of 272 work directly on the records.

| Cases | File |
|---|---|
| 269, 271 | `tests/olo/test_x2_unread.py` |
| 270, 272 | `tests/olo/test_x2_threads.py` |
| 273–276, 285 | `tests/olo/test_x2_schedule.py` |
| 277–284, 286–292 | `tests/olo/test_x2_attribution.py` (new) |

What the mandate asked for by name:

| Asked | Shown by |
|---|---|
| Cross-source isolation | 269 and 270: no other request of the run holds the gap, the content or the source's name; another party's record is unchanged |
| Outage recovery | 286 (nine passes down, then all decided and none a retry), 292 (an outage that begins in a pass), 284 |
| Retry-only workloads | 275, 276, 277, 283 |
| Budget exhaustion | 277, 285, 291: a new message is still decided that day, and the next day the rest is asked again |

**Mutation.** Sixty guards were broken one at a time, the last of them the correction in `bb3c81ec63`. Fifty-four were caught at once. Five had no test that isolated them, though their code was right: a gap of an address that is now a contact's, a source activated after the due time, a message put on an item after its decision, a late message decided after the due time, and a piece as its own witness. One mutation had not applied. Tests were added, and all sixty are caught.

**Figures.**

| Measured | Result |
|---|---|
| Reading one counterparty's gaps with 100 and 400 unread messages in an unactivated mailbox | 0.06 s and 0.25 s |
| How long activating that mailbox then holds the counterparty's clock (for Neon) | One pass in both cases: 8 s and 88 s of Olo's own time, with 50 and 200 generative requests. Loopback models answer at once, so a real model's time comes on top, and a history too long for a pass or a day's budget takes several |
| An outage at a budget of $1 a day, with the guide's example prices, six short messages and HTTP 500 from the service | 24 passes reached the ceiling. The service returned the same day and none of the six was decided; all six were the next day |

## Questions

**1. Does an unactivated source still hold back commitments (C18)?** A44.2 lets it hold no clock, but C18 is unchanged. What the business wrote to someone from an unactivated mailbox is undecided, so it holds back the commitments of later messages to them. Such a later message is itself owed its outcome, and holds the clock (A44). So the indirect hold remains until the owner activates the mailbox. `test_the_order_of_commitments_still_waits_for_what_an_unactivated_source_holds` shows it.

- **A:** keep C18 as it is.
- **B, which I recommend:** leave such messages out of C18's order. The matching pass is already told of the gap, and activation replays what they change (C19).

**2. Do attempts the service never answered count against the ceiling (A57.7)?** As ruled and built they do, at their worst case, since a provider may bill them. After a long outage the ceiling is spent, and mail already asked about waits for the next day. Case 286 has it decided in the first pass after the service returns; both hold only while the ceiling lasts.

- **A:** as built. It bounds what an outage can cost.
- **B:** leave them out of the ceiling. The whole day's budget still bounds them, but an outage could then spend what new mail needs.

I have no firm recommendation: it trades cost against delay. Both questions are in the specification's Outstanding decisions.

## Choices made in building it, to confirm

1. **One gap for each unactivated source** in a counterparty's record, at the latest unread message, with how many came before it. One for each message would fill a request with a mailbox's history.
2. **No such gap before the first activation.** Until the owner activates some source nothing is decided, so records read as they did.
3. **A message whose content is missing** keeps its own gap (A10), and is not counted again.
4. **Late (A20).** An unactivated source counts as having held the clock only from its activation.
5. **A late earlier message that joins M's item** is no decision on that item. If it merges the item with another, that counts.
6. **A piece** is one signal's decision, one signal's commitments or one item's statement. So a message's decision can be the witness for its own commitments.
7. **No witness and no failure:** a result discarded because its basis changed, and one made wholly from answers kept earlier.
8. **Did not reply** covers a service that is unavailable (HTTP 5xx) and one that refuses Olo whatever is asked, such as a bad key (401, 403). Either counts toward the three, on a retry too.
9. **A retry that got no reply** fails the job only if the pass had no usable answer, as for a first attempt.
10. **An exception in Olo's own code** is the piece's own failure at once and does not count toward the three. The job fails, as confirmed (choice 8 of `d41b7d120b`).
11. **The ceiling** is a quarter of the generative budget in dollars, checked before each piece, so one piece may pass it. Jev's budget is not divided.
12. **Past the ceiling with nothing else to do,** a pass is `partial` and its job does not fail. Health says so and still names each piece.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries off: first run | 185 files, 3,892 passed, 0 failed, 2 skipped, 413.3 s; log SHA-256 `9a028a38e294c71d0494e969d1e74b57ffdedd547889cbefa2b929af73eca9bf` |
| The same, second run | 185 files, 3,891 passed, **1 failed**, 2 skipped, 416.8 s; log SHA-256 `c97f2eeadcc04268dc7bf75374dd00ed1503d67d9dfaeb297e0e4068fa2c45df` |
| Two full runs on `bb3c81ec63`, whose `olo/` and tests are the same | 3,892 passed, 0 failed, 2 skipped in each; logs `3f8c575cacd0c3f1e91ec646d4f1b94aa1b4e58ee819e6622c26b235a948159e` and `f323316c0a6be3a9c7022fae70559306cf978c96ee4da5ffde7fc56ee254a209` |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0, with one line added to its allowlist (a column's presence, in a migration); build checks 35 passed |
| `scripts/check` | Exit 1, with the same seven failing checks and 242 blocking findings as `d41b7d120b` and the accepted `ef14aad96e` |
| Changed files | Code health 0 blocking, 0 advisory |
| Hermes core diff | OK: no core changes since `f65af53f28` |
| Hindsight isolation stub probe | 15 of 15 PASS (`hindsight_isolation_stub_e0cba85e96.json`); log SHA-256 `64ee71df66bf0f3f19fbc38153ecb6ad3dbb742a4da115fde9b35cf8416a268c` |
| Hindsight derived-memory stub probe | 20 of 20 without FAIL (`hindsight_derived_stub_e0cba85e96.json`); log SHA-256 `1d11f53b8f4392106321f25b4de496f1dd12765ca50251cba46bf47539abd02c` |
| Hindsight asynchronous stub probe | 23 of 23 without FAIL (`hindsight_async_stub_e0cba85e96.json`); log SHA-256 `9c100e0690488a100a8c0ebc0b1c267a4a0360414519106f44c6c358139ce0c4` |
| Secret and personal-data scan of the unpublished commits, by pattern | Nothing found; the only addresses are synthetic, and the attribution line's |

**Existing tests changed,** each because a ruling replaced what it stated:

- `test_x2_unread.py`: an unactivated source's message held the clock. Cases 269 and 271 replace the test (A44.2).
- `test_x2_schedule.py`: failed work is now made with a witness in the same pass (A57.6). A request larger than any day's budget fails the job and makes no retry (285). The wording of two messages changed.
- `test_x2_work.py`: a budget too small for any request fails the job. Where one answer of a pass was usable and the next failed, the job fails one pass later (A57.6.3).

## Failures

- **On `547354d76a`, the first form of this change:** one full run had 3,884 passed and 7 failed, all in `test_x2_participants.py`. With no source activated at all, every counterparty's record gained a gap. The cause was the change itself. My run of the affected tests had left that file out. `bb3c81ec63` corrects the code; the seven tests are unchanged. The second run on that commit was stopped.
- **On `bb3c81ec63`:** isolation probe 11 failed. Its calendar is a source no one activated, so its events are now gaps in Gina's and Alice's records, as A44.2 says, and the probe allowed no gap but its own message's. It now requires exactly those two markers, unchanged throughout, none for Bob, and the message's own marker for Gina alone, coming and going as before. The probe's script exits 0 whatever its verdict; the verdicts were read from its record.
- **On `e0cba85e96`, second suite:** `test_hindsight_recovery.py::test_a_restarted_server_loses_in_flight_work_that_is_then_resubmitted`. `olo/projection.py` leaves an operation the server does not know to the next run if `submitted_at >= now`, taking it for one this run sent. This machine's clock steps back about 0.7 s every 31 s, and the test makes two runs closer together than that. With the clock set back by hand it happens every time, and also on the published `1dec123e32`. The effect is a delay of one run: the operation is then settled as lost and every document is confirmed. The line is not part of this work and was left alone. It decides by a time where the later rulings on operations (A36, A37) decide by the order of records.
- **Earlier single failures, still not explained:** `test_gmail_draft_writer.py::test_killed_between_the_remote_draft_and_its_record_it_is_recovered_at_start` (`51e71ea7fb`), `test_s5_cron_e2e.py`, `test_draft_conflicts.py`, derived check 6 (`66fac185a5`) and isolation phase 7 (`cecbf7d19d`). None was seen here.

## Limitations

- **An unactivated mailbox the business writes from** still holds back later commitments and, through them, the clock (question 1).
- **After a long outage** mail already asked about can wait for the next day (question 2).
- **A pass with time for one attempt** gives it to the earliest fresh message. If that one can never be answered, newer mail waits until its part of the day's budget is spent.
- **When an outage begins during a pass,** up to three pieces become retries and the job fails one pass later (accepted, A57.6.3).
- New mail waits behind a running pass, up to 20 minutes and one piece. Memory lags one pass (A58). One message no model can judge holds its counterparty's clock until it is judged, unresolved or purged; health names it.
- What the models decide was not measured: every model here is a double. The pass was not run on real mail, nor with a real Hindsight server in the same test.

## What X2 still needs

| Obligation | Waits for |
|---|---|
| The two questions above; whether `olo/projection.py` should tell its own run's operations by the order of records | Fable |
| Verification of cases 217–292, of the K3 handoff and of choice 10's check (I11) | Neon |
| Miss and false-work rates for each decider; quality of extraction, matching and triage | Labelled material |
| Jev's calibration and an approved threshold set; audit sampling of dismissals | Labelled material; the owner's approval |
| For each source: which thread periods, how long, and from when | The product owner |
| How long new mail may wait behind a running pass | The product owner, before unattended production |
| Disposition, and acceptance | Fable; the product owner |

Not X2's, and not started: X3's launch of turns and ceiling on attempts; provider records' due times (A55); the owner's restoration of a purged message; G1–G10; the preparation and executor obligations of A31–A33.
