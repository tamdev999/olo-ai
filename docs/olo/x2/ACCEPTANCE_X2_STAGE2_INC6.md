# X2 Stage 2, increment 6: acceptance record

**The product owner accepted X2 Stage 2, increment 6 (the clock, the scheduled pass, unanswered threads and the dispatcher's queue and claims: A44–A59 with their amendments, and A56.1) on 2026-12-23. This acceptance is final.**

- **Accepted implementation, frozen:** `dca3b346c2d038f5f6fc6cb6fb32536fb81e5e58`. Any later change to it is a new candidate. No tag was made.
- **Evidence head:** `73a3142b289b0c258d0649cf0cec5bae535d4302`, which adds one file under `docs/olo/x2/` to the accepted implementation and nothing else.
- **This record:** documentation only, on `73a3142b28`. It also amends the specification (section 11). The three Neon verdicts' texts were added afterwards, in a second documentation-only commit on `278d1e636f`.
- **Independent verification:** both original Neon verdicts, the architectural and the technical, on `057b9a2ecf`: **PASS**. The closing Technical Neon verdict, on the change from it to `dca3b346c2`: **PASS**.
- **Fable's disposition:** accepted at `057b9a2ecf`, subject to one closing commit confined to A56.1, its cases and the wording it names. Neon's confirmation of that change alone, which was the condition, is given.
- **Full Linux suite on the accepted commit, run twice:** 3,924 passed, 0 failed, 2 skipped, each time.
- **The Hindsight probes did not run on the accepted commit.** Their evidence is inherited from `057b9a2ecf` (below).
- **The model's judgement is not measured.** Every model in this evidence is a stand-in.
- **Not cleared for unattended production use.** See What is not authorised.

## Commits

| Commit | What it is |
|---|---|
| `dca3b346c2d038f5f6fc6cb6fb32536fb81e5e58` | **The accepted implementation** |
| `73a3142b289b0c258d0649cf0cec5bae535d4302` | Its evidence |
| `057b9a2ecf1e172406f66e50ec1848b2f606f0d3` | The candidate both Neon reviews and Fable read in full |
| `be406b51cc48e4175a7f5ae4dbbe3801360df193` | Its evidence, the probes' records included |

## Review history

| Candidate | Evidence | What it added | Outcome | Record |
|---|---|---|---|---|
| `51e71ea7fb` | `f9aa8f518c` | The clock and the scheduled pass | Fable: not accepted. A44–A59 | `VERIFICATION_INC6_51e71ea7fb.md` |
| `d41b7d120b` | `af905482cd` | A44–A59 | Fable: not accepted. A44.2, A47.1, A57.5–A57.7 | `VERIFICATION_INC6_d41b7d120b.md` |
| `e0cba85e96` | `eb7b3d26fb` | A44.2, A47.1, A57.5–A57.7 | Fable: not accepted. A44.3, A57.6.6, A57.7.1–A57.7.4, A57.8 | `VERIFICATION_INC6_e0cba85e96.md` |
| `057b9a2ecf` | `be406b51cc` | A44.3, A57.6.6, A57.7.1–A57.7.4, A57.8 | **PASS**, both Neon reviews. Fable: accepted, subject to one closing commit | `VERIFICATION_INC6_057b9a2ecf.md` |
| `dca3b346c2` | `73a3142b28` | A56.1; the wording of case 304, choice 3 and A57.7.3 | **PASS**, Technical Neon, on the change alone. The condition is met | `VERIFICATION_INC6_dca3b346c2.md`; this record |

## The verdicts, and how they are known

| Verdict | On | Result |
|---|---|---|
| Architectural Neon | `057b9a2ecf` | **PASS** |
| Technical Neon | `057b9a2ecf` | **PASS** |
| Technical Neon, closing | the change from `057b9a2ecf` to `dca3b346c2` | **PASS** |

**All three texts are reproduced in full at the end of this record.** The product owner supplied them on 2026-12-23, after the acceptance was first recorded, with their results the same as recorded then. What each covered, and by what means, in its own terms:

| Verdict | Scope | What the reviewer ran | What the reviewer read instead of running |
|---|---|---|---|
| Architectural | `1dec123e32..057b9a2ecf`, against A44–A59 and their clarifications | The two committed-tree build checks. It reports no test run | The code, the specification and the verification record |
| Technical | `057b9a2ecf` against `1dec123e32`: A44–A59, cases 217–305, and clock cases 90, 111 and 178 | On Windows, with stand-in models: 17 suites, 553 passed, 0 failed, 19 skipped (Linux only); its own adversarial script | The Linux-only runtime tests and the Hindsight probes: code, scripts and the committed Linux records |
| Technical, closing | `dca3b346c2` relative to `057b9a2ecf` | On Windows: 6 suites, 175 passed, 0 failed; the closing tests, 9 passed; its own script, 3 of 3 | The Hindsight probes: it found by the diff that the evidence from `057b9a2ecf` still applies |

**No blocking finding in any of them.** The findings that did not block, and what became of each:

- **NB1 (technical):** a pass that left retries at their share of its time was recorded as `succeeded`. Corrected by A56.1.
- **NB2 (technical):** past the ceiling with a turn due, a failed piece is asked before never-failed work, unlike the description. The behaviour stands and the description was corrected.
- **A note (architectural):** `olo/canonical.py` passing `source` is functionally identical and needs no change.
- **The closing verdict** reports no defect of either kind.

The reviewers' runs are their own and were not repeated by the implementer. The two scripts the technical verdicts name are not in this repository.

## Evidence

The two groups below are not of equal standing. The first ran on the accepted commit. The second ran on `057b9a2ecf`, and holds for the accepted commit only by the argument given with it.

### Run on the accepted commit, `dca3b346c2`

| Evidence | Result |
|---|---|
| Full Linux suite from a checkout of the commit, 8 workers, retries disabled, first run | 186 files: 3,924 passed, 0 failed, 2 skipped (425.8 s); log SHA-256 `ec9261293d9fbb20736917bcebb01710a051d809fb1d28b48211cbb8ef118716` |
| The same, second run | 186 files: 3,924 passed, 0 failed, 2 skipped (430.0 s); log SHA-256 `6e5ff67346068e0a28b5c5e8b975e86011c55f2f283471e2754c59487e4eefb4` |
| Cases 217–305, 307 and 308 | In those runs; the test that shows each is named in the verification records. Case 306 is carried forward |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed |
| `scripts/check` | Exit 1, with the same seven failing checks and 242 blocking findings as `057b9a2ecf`; none is new |
| Hermes core boundary | No Hermes core change since `f65af53f28` |
| Guards broken one at a time | 86, all caught; run on the working tree that became this commit |

The logs are not committed.

### Inherited from `057b9a2ecf`: the Hindsight stub probes

| Probe, on Hindsight 1.2.1 with the stub model | Recorded verdicts | Record |
|---|---|---|
| Isolation | 15 of 15 PASS | `hindsight_isolation_stub_057b9a2ecf.json` |
| Derived memory | 16 PASS, 4 DEMONSTRATED, none FAIL | `hindsight_derived_stub_057b9a2ecf.json` |
| Asynchronous | 22 PASS, 1 DEMONSTRATED, none FAIL; three notes on the server's own behaviour, one of them a refuted assumption about a status `failed` that Olo does not rely on (A39, A42) | `hindsight_async_stub_057b9a2ecf.json` |

**They were not run on `dca3b346c2`.** Why they are taken to hold for it, by reading the code and not by a run:

- **What changed.** Of Olo's code the closing commit changes `olo/work/run.py`, `olo/work/turns.py` and `olo/work/report.py` alone. It changes nothing that talks to Hindsight, projects, recalls, supervises or settles operations.
- **The isolation and derived-memory probes** do not run the scheduled pass or read health.
- **The asynchronous probe reads health** (`olo.health.assess`), and so loads the changed `olo/work/report.py`. The changed line there says which limits a recorded pass met. It is reached only once a source is activated, and that probe activates none.
- **The closing Technical Neon verdict** reaches the same conclusion, also from the diff and not from a run.

**A correction.** `VERIFICATION_INC6_dca3b346c2.md` says that nothing the probes exercise changed. That is too broad: the asynchronous probe loads a changed file, though it does not reach the changed line. That record is left as it was written, and this statement replaces it.

## Implementation choices accepted

Fable confirmed four with `057b9a2ecf`, the third with its wording corrected. The specification states them (section 11, The clock and the scheduled pass):

1. One count of turns for the whole pass; a turn due at its start is taken first.
2. An unattributed piece asked after its kind's usable answer counts as fresh work. Its cost is still recorded as spent on repeats.
3. Any attempt of the kind tests the service past the ceiling. Where a turn is due at the start of the pass, the least recently attempted failed piece is the test; where none is, never-failed work is.
4. Attempts recorded by an earlier build are read by the present rules.

The choices declared with the earlier candidates were confirmed or corrected in the dispositions on them, as the specification says.

**Three readings of A56.1 were declared with the closing commit** (`VERIFICATION_INC6_dca3b346c2.md`): every limit that holds work back at that point is named; past the day's ceiling for repeats, that is named and not the retries' share of the time; once the day's budget is spent, likewise. The closing verdict finds the reporting of several limits at once coherent and tested, and describes the second and third.

## What is not authorised

- **Publication, a tag, a merge, and any production upgrade or activation** are not part of this acceptance. Each awaits the product owner's authorisation. Production has not been touched.
- **Unattended production use** waits for the obligations marked so below.
- **The deployment restrictions of increment 5 stay in force** (`ACCEPTANCE_X2_STAGE2_INC5.md`), but for one: the scheduled runs, and the owner's commands for a boundary, the retry policy and a source lost or back, are now built. The one-way upgrade, the supported host, the reading of Hindsight 1.2.1 and Jev's dismissal staying off are unchanged.
- **The dispatcher starts no turn.** With X2 it has a queue, claims, budgets and refusals, and no launcher.

## Verification limitations

- **Nothing here measures what the models decide.** Every model in the evidence is a stand-in. No paid or live model was called for this increment.
- **The pass was not run on real mail,** nor with a real Hindsight server in the same test.
- **The Hindsight probes used a stub model,** and ran on `057b9a2ecf`, not on the accepted commit.
- **Linux evidence is from one host,** WSL, whose clock steps back about 0.7 s every 31 s.
- **Mutation testing** ran on the working tree that became the accepted commit.
- **Neither technical review ran on Linux or against a Hindsight server.** Both ran on Windows. The first checked the Linux-only tests and the probes by reading the code and the committed Linux records, so the Linux and Hindsight evidence is the implementer's alone.
- **The architectural review was by inspection.** It reports no test run.
- **Case 306 is not demonstrated.** It is carried forward with the defect it concerns.
- **The time to read a mailbox's history** was measured for 400 messages at `e0cba85e96`, with no real model time, and not again.

## Limitations accepted with the increment

- **A long outage can use up the day's budget.** Each unanswered attempt is charged at its worst case. Then all model work waits for the next day (UTC), new mail included. With six short messages, the guide's example prices and one pass a minute, $0.25 a day was gone after 51 passes, and $1 a day was not after 34. Fable accepted this as the price of A57.7.2.
- **Where every pass has room for one attempt,** an unanswerable piece is never attributed. It takes every fourth pass and fails the job in each (A57.8).
- **A failing piece alone in its kind** fails the job until another of its kind is answered in the same pass (A57.6.6).
- **An outage that begins during a pass** makes up to three pieces of a kind retries, and the job fails one pass later (A57.6.3).
- **Activating a mailbox with history** holds its counterparties' clocks and later commitments until that history is read.
- **One message no model can judge** holds its counterparty's clock and their later commitments until it is judged, unresolved or purged.
- **New mail waits behind a running pass,** up to 20 minutes and one piece. **Memory lags one pass** (A58).

## Known debt

- **`olo/projection.py` compares times to tell whether an operation the server does not know is one the present run sent** (`submitted_at >= now`). It is to be decided by the order of Olo's records, with **case 306**, at the next change to that file and in any case **before unattended production**. It can only delay, by no more than the clock's step.
- **Its known intermittent failure:** `test_hindsight_recovery.py::test_a_restarted_server_loses_in_flight_work_that_is_then_resubmitted`. It failed once, on `e0cba85e96`, and did not in the four suites since. Its cause remains.
- **Five earlier single failures, still unexplained,** none seen in the runs on `057b9a2ecf` or `dca3b346c2`:
  - `test_gmail_draft_writer.py::test_killed_between_the_remote_draft_and_its_record_it_is_recovered_at_start` (`51e71ea7fb`);
  - `test_s5_cron_e2e.py`;
  - `test_draft_conflicts.py`;
  - derived probe check 6 (`66fac185a5`);
  - isolation probe phase 7 (`cecbf7d19d`).
- **`scripts/check` exits 1,** with the same seven failing checks and 242 blocking findings as at increment 5's accepted commit.
- **`olo/projection.py` keeps its size waiver.** Splitting it is unscheduled.

## What X2 still needs

| Obligation | Waits for |
|---|---|
| Miss and false-work rates for each decider; quality of extraction, matching and triage, the gap-aware prompts included | Labelled material; who supplies it is unassigned |
| Jev's calibration on `jev-1.16.0` and an approved threshold set before it may dismiss; audit sampling of dismissals | Labelled material; the product owner's approval |
| Thread periods for each source: which, how long, and from when | The product owner |
| How long new mail may wait behind a running pass; the daily budget and the interval between passes | The product owner, before unattended production |
| The clock comparison in `olo/projection.py`, with case 306 | Before unattended production |
| The X2 exit checkpoint | The independent auditor |
| Acceptance of X2 | The product owner |

**This acceptance is of increment 6. X2 is not accepted by it.**

**Before production use, from increment 5:** the owner's restoration of a purged message, which reopens the replays the purge closed (A23, A10). Not built.

**Not X2's, and not started:**

- **Before X3:** G1–G10, with their product choices open, no mandate to implement, and their text not supplied to the implementer.
- **X3:** the launch of turns and the ceiling on attempts; provider records' due times (A55); the preparation obligations of A31–A33.
- **X4:** the executor's work.

The obligations carried from earlier acceptances that this increment did not build stand as increment 5's record lists them. The specification's Outstanding decisions, Carry-forwards and Explicitly deferred lists stand beside this record, and this acceptance closes no open decision in them.

## Fable's disposition (as supplied)

It came with the mandate for the closing commit, on 2026-12-23, and is reproduced in full. It was written on `057b9a2ecf`, before the closing commit and its verdict.

> ## Final disposition on Increment 6, candidate `057b9a2ecf`
>
> **Increment 6 is accepted, subject to one closing commit.** That commit corrects NB1 and reconciles NB2's wording, and touches nothing else. Both Neon passes stand for everything it does not touch. Acceptance attaches to the closing commit once Neon has confirmed the change alone.
>
> I read the verification record and the code behind NB1 and NB2 (olo/work/turns.py, olo/work/run.py). I ran no tests and changed nothing.
>
> ### 1. NB1: correct before acceptance
>
> Technical Neon is right, and I agree with your recommendation. In olo/work/run.py:339 a pass is marked as cut short only when the day's repeat ceiling stopped it. When the retries' quarter of the pass's time stops them instead, the status stays `succeeded` with retries left unasked.
>
> **A56.1. A pass that left work unasked because one of its own limits stopped it is partial.**
>
> - **The limits are** the pass's time, retrieval's share, the retries' share of the pass's time, the repeat ceiling, and the day's budget.
> - **Health says which limit** and that work is left for the next pass.
> - **The exit status stays 0.** Nothing failed.
> - **Why it is required now:** A56 makes the job's result the thing the scheduler and the operator read, and `succeeded` here says nothing was left.
>
> ### 2. NB2: the behaviour stands; the wording is corrected
>
> The order Neon reproduced is the right one. If never-failed work were always the test, an unanswerable message would never be asked in passes with room for one attempt whenever new mail kept arriving. Choice 1's precedence prevents that.
>
> Two sentences need correcting, and one of them is mine.
>
> - **Choice 3, second sentence** (verification record and `SPECIFICATION.md:1814`). It should say: where a turn of failed work is due when the pass begins, the least recently attempted failed piece is asked first and is the test, and never-failed work of the kind is asked after it. Where no turn is due, never-failed work is the test. Either way the kind's other unattributed pieces wait for a usable answer.
> - **A57.7.3, first sentence** (`SPECIFICATION.md:788`). I wrote that work getting no usable answer costs at most one attempt of each kind in a pass. That bound holds only for work that failed before. Work never asked about is asked as always, limited by the run of three (A57.6.6) and the day's budget.
>
> So during an outage past the ceiling, a pass costs one attempt of each kind when no new mail is waiting, and up to three of each kind when it is.
>
> ### 3. The four choices and case 304
>
> | # | Choice                                                                          | Disposition                                                                                                       |
> | - | ------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------- |
> | 1 | One count of turns for the whole pass; a turn due at the start is taken first   | Confirmed. Failed work of every kind shares one queue, least recently attempted first, so no kind starves another |
> | 2 | An unattributed piece asked after its kind's usable answer counts as fresh work | Confirmed. Its cost is still recorded as repeat spend                                                             |
> | 3 | Any attempt of the kind tests the service past the ceiling                      | Confirmed, with the wording corrected as above                                                                    |
> | 4 | Attempts recorded by an earlier build are read by the present rules             | Confirmed. A piece attributed only through another kind is unattributed again until its own kind witnesses it     |
>
> **Case 304: both readings are confirmed.** The case is amended to state both:
>
> - **The unanswerable message has failed before:** the answerable one is decided in the first pass.
> - **Neither was ever asked and the unanswerable one is earlier:** it is asked first, and the answerable one is decided in the second pass. Code cannot know in advance which message a model will fail on.
>
> ### 4. Budget depletion during a long outage
>
> **Accepted for X2.** It is the price of A57.7.2, which I chose over stopping at the ceiling.
>
> - **What happens:** each unanswered attempt is charged at its worst case, because Olo cannot know what the provider billed. Opus measured a $0.25 budget gone after 51 one-minute passes, and a $1 budget not gone after 34.
> - **What it costs:** once the budget is gone, all model work waits for the next UTC day, new mail included. No money beyond the budget is spent, and no mail is dropped.
> - **What was gained:** at `e0cba85e96` mail asked about during an outage always waited for the next day. Now it is decided in the first pass after the service returns, unless the budget ran out first.
> - **How the operator learns of it:** the job fails from the first pass of the outage. Once the budget is gone the job reports partial, as A56 says, and health gives the budget as the reason.
> - **Owner's part:** set the daily budget and the pass interval with these figures in view, before unattended production. No new architectural decision arises.
>
> ### 5. Verification cases
>
> 307. Eight retries with time for two: the pass is partial, exits 0, and health says retries were left at their share of the pass's time. Where every retry was asked within the share, the pass is not partial on that ground.
> 308. Past the ceiling with the service down, a turn of failed work due at the start and never-failed work of the kind waiting: one failed piece is asked, then the never-failed piece, and no other failed piece of that kind.
>
> ### 6. Limitations accepted with this increment
>
> - **One-attempt passes:** an unanswerable piece is never attributed. It takes every fourth pass and fails the job in each (A57.8).
> - **A failing piece alone in its kind** fails the job until another of its kind is answered in the same pass (A57.6.6).
> - **An outage beginning mid-pass** makes up to three pieces of a kind retries, and the job fails one pass later (A57.6.3).
> - **Activating a mailbox with history** holds its counterparties' clocks and later commitments until the history is read.
> - **One message no model can judge** holds its counterparty's clock until it is judged, unresolved or purged.
> - **New mail waits behind a running pass,** up to 20 minutes and one piece. Memory lags one pass (A58).
> - **Every model in the evidence is a stand-in.** Nothing here measures what the models decide.
>
> ### 7. Carried forward
>
> - **olo/projection.py clock comparison and case 306:** at the next change to that file, and before unattended production. Its test stays a known intermittent until then.
> - **Earlier single failures, still unexplained:** the five named in the record. None recurred, and Neon found no ground to reopen them.
> - **`scripts/check`:** exits 1 with the same 242 findings as before. None is new.
> - **`canonical.py` passing `source`:** Architectural Neon's note. It is functionally identical and needs no change.
> - **Not X2's:** the owner's restoration of a purged message, G1–G10 before X3, the X3 launch and attempts ceiling, provider-record due times (A55), and the X4 executor work.
>
> ### 8. What X2 still needs after Increment 6
>
> | Obligation                                                                                            | Waits for                                   |
> | ----------------------------------------------------------------------------------------------------- | ------------------------------------------- |
> | Miss and false-work rates for each decider; quality of extraction, matching and the gap-aware prompts | Labelled material                           |
> | Jev's calibration and an approved threshold set before it may dismiss; audit sampling of dismissals   | Labelled material and the owner's approval  |
> | Thread periods for each source: which, how long, from when                                            | Product owner                               |
> | How long new mail may wait behind a running pass; the daily budget and pass interval                  | Product owner, before unattended production |
> | The independent auditor's X2 exit checkpoint                                                          | Auditor                                     |
> | Acceptance of X2                                                                                      | Product owner                               |
>
> ### 9. The closing commit
>
> **Opus**
>
> - Build A56.1 and add cases 307 and 308.
> - Amend case 304, choice 3 and A57.7.3 in the specification, and record this disposition.
> - Run the full Linux suite twice on the exact commit.
>
> **Neon**
>
> - Confirm the change is confined to the pass's status and report, its tests and the documents.
> - Confirm cases 307 and 308. No other approval is reopened.

## The Neon verdicts: source and layout

The product owner supplied the three texts below on 2026-12-23, labelled technical or architectural. The two technical ones are told apart by the commit each names. **The wording is unchanged and nothing is left out or redacted.** Only the layout is adapted: each text is quoted, its lines are set apart, tabulated text is set as tables, and one `<` is escaped so that the word after it shows. File and line references are to the commit each verdict reviewed.

## Technical Neon, on `057b9a2ecf` (as supplied)

> Verdict
>
> PASS on Increment 6 candidate 057b9a2ecf1e172406f66e50ec1848b2f606f0d3 (evidence commit be406b51cc48e4175a7f5ae4dbbe3801360df193) against published baseline 1dec123e32688cc21259f8d132af71331678e8aa, Fable's A44–A59 (including A44.1–A44.3, A47.1, A51.1–A51.3, A54.1, A57.1–A57.8), cases 217–305, and carried-forward clock cases (90, 111, 178).
>
> Blocking findings: None (0).
>
> Non-blocking findings: Two minor issues (NB1, NB2), both reproduced independently below.
>
> 1. Audit by Priority Area
>
> A. Scheduled Execution, Clock Eligibility, Deduplication & Crash Recovery
>
> Entry point & lease isolation (runner.py, work/run.py): main() runs _collect and then _work under a separate business-wide lease (work:\<business>), so collection failure never blocks owed work, LeaseLost aborts cleanly without reporting success, and finish_run fences lease ownership before recording health.
>
> Append-only firing & deduplication (clock/firings.py, clock/scan.py): clock_firings enforces PRIMARY KEY (kind, thing, due_at), UNIQUE (source, canonical_id), partial unique index uk_clock_firings_thread, and BEFORE UPDATE/DELETE append-only triggers. fire() re-checks still() inside write_transaction, writing signals, signal_resolution, signal_participants, and clock_firings atomically so crashes leave all or nothing.
>
> Carried-forward clock cases (executed directly):
>
> Case 111 / offset dedup: Verified instant() normalizes offsets to canonical UTC; inserting a duplicate firing with opposite late flag raises sqlite3.IntegrityError.
>
> Case 178 (A10 replay closure → actual firing): Purging a later follow-up message closes replay for Bob and fire() emits Bob's due commitment signal.
>
> Case 90 / A45 authority: Verified approve_timing enforces bound owner authority and refuses effective_from earlier than the source's activation boundary.
>
> B. Fair Scheduling, Failure Attribution, Outage Recovery & Hard Budgets
>
> Per-kind attribution & isolation (attempts.py, work/turns.py, work/run.py): Decisions, commitments, and statements maintain independent witnesses and independent consecutive-3 silence cutoffs (A57.6.6). Independently verified a commitments-only HTTP 500 outage stops commitments after 3 attempts while decisions continue normally.
>
> Repeat budget ceiling & outage recovery (models/usage.py, work/settings.py): Past 25% repeat spend (on_repeats >= 0.25 * budget_usd_per_day), confirmed retries stop until next UTC day (A57.7.1); unattributed pieces slow to 1 probe per kind per pass (A57.7.2) and recover completely in the first pass once a single usable answer of that kind returns.
>
> Hard daily budget: Every model request (including probes past the repeat ceiling) still passes through atomic Ledger.admit() (INSERT ... SELECT ... WHERE SUM(cost_usd) + worst <= cap); independently verified exhausting the daily budget stops requests with 0 HTTP calls sent.
>
> C. Dispatcher Claim Exclusivity & Accounting Under Concurrency and Crashes
>
> Store & triggers (dispatch/claims.py, dispatch/run.py): dispatcher.db uses 0o600, PRAGMA foreign_keys = ON, PRAGMA synchronous = FULL, BEGIN IMMEDIATE, append-only triggers, and claim_records_in_order enforcing (started | not_started) exclusivity and settled only after started.
>
> Executed adversarial checks:
>
> 4-process barrier race at the last 1 unit of runs_per_day: Strictly 1 claimed, 3 refused.
>
> NotStarted vs. unknown crash accounting: NotStarted consumes attempt #1 while counting 0 toward spent and attempts (next claim is attempt #2); an unknown claim (no started/not_started) counts 1 toward both spent and attempts, blocks further attempts ("may be running"), and rejects settle() with IntegrityError.
>
> Read-only ledger: SHA-256 of olo.db remained byte-identical across all queue, claim, and dispatch calls.
>
> D. Cross-Source Gaps, Activation Replay, Purge Withholding & Participant Isolation
>
> No hold reads an unactivated source as owed: Verified across clock/unread.py, promises/order.py, dispatch/queue.py, and work/owed.py.
>
> Strict before scoping & activation replay (executed): With 3 unread messages (u1 day 2, u2 day 4, u3 day 10) on unactivated gmail_other for Alice:
>
> u1 did not block m_mid (day 6) on activated gmail_biz (blocked_by is None, commitment written).
>
> gaps_of(contact:alice, before=pos(m_mid)) returned strictly 1 gap at u2 (more=1, excluding u3); before=pos(m_late) returned u3 (more=2); gaps_of(contact:bob) returned ().
>
> Activating gmail_other read u1..u3, wrote u1's commitment, cleared Alice's gaps, and left Bob's outcomes untouched.
>
> Participant / Bcc isolation on fired thread due signals (executed): For a sent message To: Alice, Bcc: Carol, the fired due:thread:m_bcc signal's shared gathering did not mention Carol, carried no private counterparty facts (counterparty is None), and clock.due was excluded from Hindsight projection (_signal_documents).
>
> Purge withholding & A59 neutralisation (executed): Purging a source prevented its thread's last message from firing (_readable checks not purged), and run_pass on a purged-statement item with no readable messages exited 0 without calling a model or looping (neutralise returns False once unblocked) while keeping statement_owed == True.
>
> E. Isolation Probe Change & Evidence Provenance (PASS vs. DEMONSTRATED)
>
> Isolation probe change (hindsight_isolation_probe.py): probe11_gap preserves every original guarantee and tightens assertions for A44.2: Gina's commitment stays recalled (1, 1, 1, 1) and settled throughout; Gina's missing-content mail gap appears only in metadata only / content stored and clears in decided and written; the unactivated Calendar gap appears consistently for Gina and Alice and never for Bob ([]).
>
> Evidence provenance (057b9a2ecf..be406b51cc): Strictly 4 files under docs/olo/x2/, 0 credential hits, all 3 JSONs stamped with exact candidate SHA 057b9a2ecf1e172406f66e50ec1848b2f606f0d3:
>
> hindsight_isolation_stub_057b9a2ecf.json: 15 PASS, 0 FAIL (overall: PASS).
>
> hindsight_derived_stub_057b9a2ecf.json: 16 PASS, 4 DEMONSTRATED (1a-pre, 1b-pre, 1c-pre replacement/retirement cross-citation preconditions), 0 FAIL.
>
> hindsight_async_stub_057b9a2ecf.json: 22 PASS, 1 DEMONSTRATED (check D live-consolidation deletion precondition), 0 FAIL.
>
> VERIFICATION_INC6_057b9a2ecf.md accurately distinguishes PASS from DEMONSTRATED.
>
> F. Intermittent Failures & Diagnosed Projection Defect
>
> Diagnosed olo/projection.py:1145 (submitted_at >= now): Confirmed wall-clock comparison only causes a 1-run delay (fails safe) when the host clock steps backward between two closely spaced runs, explaining intermittent failures of test_hindsight_recovery.py::test_a_restarted_server_loses_in_flight_work_that_is_then_resubmitted. Appropriately carried forward with Case 306 outside Increment 6.
>
> Unexplained earlier singletons (test_gmail_draft_writer.py::test_killed_between_the_remote_draft_and_its_record_it_is_recovered_at_start on 51e71ea7fb, etc.): olo/executor/ has 0 lines modified since 1dec123e32; the failure took the fail-closed operator-reconciliation path and did not recur on 057b9a2ecf. No grounds to reopen accepted work.
>
> 2. Non-Blocking Findings
>
> NB1 — run_status reports "succeeded" when confirmed retries stop at their 25% pass-time ceiling (work/run.py, L500-L503):
>
> When retries exhaust their 25% pass-time ceiling (may_retry == False) while the daily repeat budget ceiling is still available (covered == True), self.out.repeats_cut = not covered and turns.repeats evaluates to False. With no stopped entry or retrieval_cut, Worked.status remains "succeeded" instead of "partial" even though retries were deferred to the next pass.
>
> Reproduced: 8 confirmed retries with BOUND=400s, cost=50s/retry → stopped after 2 retries (attempts={'retry': 2}, 6 deferred), health["run_status"] == "succeeded". Exit code (0) and detail()["error"] / health failing/undecided counts are unaffected.
>
> NB2 — Choice #3 wording vs. Choice #1 precedence when a repeat turn is already due past the repeat ceiling (work/turns.py, VERIFICATION_INC6_057b9a2ecf.md):
>
> Choice #3 states "Where never-failed work of the kind is waiting, that is the test, and unattributed pieces are asked only after it has a usable answer." However, when fresh_since_repeat >= 3 at the start of a pass (which occurs immediately after 3 fresh pieces fail in an outage) and the repeat ceiling is spent while never-failed work (d3) is also waiting, Choice #1 takes the repeat turn first: the pass asks 1 unattributed piece (d0) AND then asks d3 (delta=2), rather than using d3 alone as the test.
>
> Impact: Non-blocking — strictly obeys A57.7.2/A57.7.3 (at most 1 unattributed attempt per kind past the ceiling), A57.8, and the hard daily budget, but worth noting for Fable's disposition of Choices #1 and #3.
>
> 3. Executed Evidence & Verification Limitations
>
> | Check (detached scratch clone of 057b9a2ecf) | Result |
> |---|---|
> | Committed-tree checks (check_removed.py, check_wording.py, non-Olo diff, olo/executor/ diff) | 0, 0, 0, 0 |
> | Targeted pytest across 17 suites (test_x2_clock, test_x2_unread, test_x2_threads, test_x2_dispatch, test_x2_schedule, test_x2_attribution, test_x2_turns, test_x2_work, test_x2_operator, test_agent_trigger, test_x2_a20_a21, test_x2_a29, test_x2_a36, test_x2_boundary, test_x2_promise_authority, test_x2_discovery, test_build_checks) | 553 passed, 0 failed, 19 skipped (Linux-only marks on Windows) in 165.79 s |
> | Independent adversarial script (repro_inc6_057b9a2ecf_audit.py: clock dedup/C178/Bcc thread isolation, cross-source before-scoped gaps & Alice-only replay, 4-process dispatcher race/triggers/read-only olo.db, per-kind outage/ceiling/hard budget + NB1/NB2 repros, purge thread withholding & neutralise) | All core guarantees PASS; NB1 and NB2 reproduced |
>
> Limitations: Local runs executed in an isolated Windows Python 3.12 virtualenv using loopback model doubles; Linux-only runtime/systemd tests (test_trusted_runtime.py) and live Hindsight 1.2.1 stub probes were verified by inspecting the committed code, probe scripts, and be406b51cc Linux evidence JSONs rather than re-running a Linux Hindsight server locally. No paid model calls, production access, or source-repository modifications were performed.

## Architectural Neon, on `057b9a2ecf` (as supplied)

> Verdict: PASS
>
> * Candidate: `057b9a2ecf1e172406f66e50ec1848b2f606f0d3`
> * Evidence commit: `be406b51cc48e4175a7f5ae4dbbe3801360df193`
> * Published baseline: `1dec123e32688cc21259f8d132af71331678e8aa`
> * Governing authority: SPECIFICATION.md (A44–A59 and clarifications A44.1–A44.3, A47.1, A51.1–A51.3, A54.1, A57.1–A57.8)
>
> Independent inspection of the cumulative diff (`1dec123e32..057b9a2ecf`) finds no architectural violations or blocking defects. All four declared implementation choices and both readings of case 304 are consistent with the governing specification and ready for Fable's confirmation.
>
> 1. Model/Code Decision Boundaries & Provider Neutrality (I1–I3, I10, I11, Decision B)
>
> * Clean separation of structure vs. judgement: Code establishes only structural facts — elapsed time since last message, direction, thread membership, unreadable/purged status, participant sets, and due instants (threads.py, commitments.py). Due signals contain no message prose and no commitment wording; whether silence or a due commitment requires work remains exclusively model-led through standard discovery passes (A46, A48).
> * Provider neutrality: Zero provider names (`deepseek`, `openai`, `anthropic`, `claude`, `gemini`) appear across `olo/clock/`, `olo/work/`, `olo/dispatch/`, `olo/attempts.py`, `olo/models/`, `cli_source.py`, or `cli_dispatch.py`. Requiring explicit `request_options.thinking` or `max_output_tokens` in generative.py enforces generic output-budget safety without provider coupling.
> * Repository & build boundaries: Zero changes outside `olo/`, `tests/olo/`, `scripts/olo/`, and `docs/olo/` since `X1.1-FINAL`; zero changes to `olo/executor/`. Committed-tree build checks (`scripts/olo/check_removed.py`, `scripts/olo/check_wording.py`) both exit `0` with `0` findings (`wording_allowlist.txt` adds one legitimate `PRAGMA table_info` migration entry for `model_usage.again`).
>
> 2. Clock & Chronological Blocking Across Activated and Unactivated Sources (A1–A6, A20, A44–A49, C14, C18, C20, W8)
>
> * Structural uniqueness & atomic firing: firings.py enforces append-only `clock_firings` (`PRIMARY KEY (kind, thing, due_at)`, `UNIQUE (source, canonical_id)`, partial unique index `uk_clock_firings_thread` on `thing WHERE kind = 'thread'`, and `UPDATE`/`DELETE` abort triggers). scan.py re-verifies eligibility via `kind.still()` inside each firing's `write_transaction`.
> * A44 / A44.1 (observed signals only):
>    * Due signals (`kind='clock.due'`) never hold any clock (unread.py), write no commitment outcomes and never block C18 (order.py, stage.py), and are excluded from counterparty timelines (timeline.py), Hindsight projection (projection.py), and interaction timestamps (candidates.py).
>    * Held due signals wait without recording failed attempts or burning budget (passes.py, run.py).
> * A44.2 / A44.3 (unactivated sources):
>    * Unactivated sources hold no clock (unread.py) and never block C18 (order.py).
>    * Once any source is activated (`in_business`, boundary.py), unread signals on unactivated sources surface as one counterparty-scoped gap per unactivated source (gaps.py), routed only to participant triage/commitment-matching passes (never to Jev, preserving A17 and A21).
> * A45–A49 & A20:
>    * Owner-approved, versioned, append-only `thread_timings` (policy.py); A47.1 late-earlier-message handling via `moved_since(..., earlier)` (threads.py, items.py).
>    * Firing record supersedes `DueCommitment.late` (business_commitments.py); health reports `late_at_most` as an upper bound (firings.py).
> * Minor non-blocking note: canonical.py passes `source` rather than `of[0]` to `participants_of(...)`. This is functionally identical because thread firings always share their message's `source` (threads.py), though `of[0] if of else source` would make the intent explicit.
>
> 3. Scheduling Fairness, Retry Attribution & Budget Authority (A56–A59, A57.1–A57.8)
>
> * Model-independent execution: `settle_by_rule`, `tend`, and `fire` run in every pass regardless of model configuration, budget exhaustion, or time limits (run.py). `olo/runner.py` runs `_work()` after `_collect()` regardless of collection outcome (runner.py).
> * Time shares & one-way overflow (A57.1, A57.5): Retrieval and attributed retries each have a fixed 25% ceiling (`RETRIEVAL_SHARE = RETRY_SHARE = 0.25`, run.py, run.py, run.py). Unused time flows strictly one way to fresh work; retries never expand into unused fresh time.
> * Per-kind attribution & circuit breaker (A57.4, A57.6–A57.6.6):
>    * attempts.py derives attribution at read time strictly within the same `task` (`decision`, `commitments`, `statement`) and `run`, never mutating append-only attempt records.
>    * turns.py tracks consecutive unusable failures per kind (`CONSECUTIVE = 3`), stopping only the failing kind.
>    * run.py faithfully distinguishes retry `SERVICE` faults (count toward run-of-3 and job failure) from retry `OWN` faults (neither count toward run-of-3 nor fail the job).
> * Daily repeat budget ceiling & hard budget authority (A57.7–A57.7.4):
>    * `model_usage.again` (usage.py) records spend on any piece with `piece.seen.attempts > 0` (run.py), matching A57.7 ("every attempt after the first on one basis, attributed or not").
>    * Past `REPEAT_BUDGET = 0.25`, attributed retries stop (`may_retry and covered` in turns.py), while unattributed work is slowed to at most one probe of its kind per pass until a usable answer occurs (turns.py). Every individual request remains hard-gated by the daily budget in `Ledger.admit()`.
> * Job status & Jev fallback (A56): Time/budget stops yield `partial` (exit `0`), Jev unavailability falls back to triage with a one-time stdout alert via `jev_silent_since` (run.py, runner.py), and unattributed service failures / refused configs / raised steps yield `failed` (exit `1`).
> * A59 neutral wording: Expanded items with no readable messages take `CHECK` by rule (`cause='neutral wording by rule'`) without calling a model (passes.py, items.py), lifting `blocked` while keeping `statement_owed()` true (effects.py) so the item remains unqueued until readable evidence exists.
>
> 4. Dispatcher Isolation, Queue Eligibility & X2/X3 Division (A50–A54.1, I4, I5, I12, I13)
>
> * Read-only queue (A50): queue.py executes only reads on `olo.db`, enforces all eligibility filters (`open`, activated source, non-`HANDOFF_ONLY`, not `unstated`, no `decision_owed` on any answered signal across the merge tree), and sorts unscored items before scored ones (`q.urgency is not None, -(q.urgency or 0.0), q.opened_at, q.item`).
> * Single-writer & claim store isolation (A51–A51.3, A53, I4): claims.py isolates claims in `dispatcher.db` (`0600`, `PRAGMA synchronous = FULL`, append-only triggers, and `claim_records_in_order` enforcing `claimed → started|not_started → settled`). All refusal checks — including live `olo.db` version/eligibility verification, profile/executor/tool restrictions, attempt ceiling, and 24-hour budget — run before writing any claim (A51.2). Unknown claims (neither `started` nor `not_started`) count toward both `spent()` and `attempts()` and block further attempts (A51.3).
> * X2/X3 division (A52, A54, A54.1): cli_dispatch.py opens `olo.db` read-only via `open_ledger()` and calls `dispatch(ledger, None, settings, utc_now)` with `launcher=None`, writing zero claims, launching zero turns, and never setting `preparing`. `launch_turn` in `olo/agent_trigger.py` has zero production callers.
>
> 5. Preservation of Privacy, Purge, Settlement & Single-Writer Invariants
>
> * A16 / W5 due-signal basis: `_restriction()` in candidates.py includes rendered `_signal_view()` (`clock.says()`), ensuring saved A16 answers are invalidated if a thread receives a later message or a commitment's visible state changes, while `g.clock` is included in `Gathering.scope` (candidates.py) for W5 stale-decision rejection.
> * A23–A35 purges & C20 invalidation: Purge withholding remains immediate on read (A58); `statement_owed()` integrates A31 and A59 without losing purge debt; C20 model-independent invalidation executes first in every pass (`settle_by_rule`).
> * A36–A43 Hindsight settlement: Preserved intact; refresh.py additionally closes the folded-refresh pagination gap beyond 100 operations.
>
> 6. Opus's Four Outstanding Implementation Choices & Case 304 (For Fable's Disposition)
>
> All four choices in VERIFICATION_INC6_057b9a2ecf.md are architecturally sound and preserve all invariants:
>
> 1. Single pass-wide 1-in-4 repeat counter; repeat runs first if due at pass start (attempts.py, turns.py): Consistent with A57.8 and structurally necessary so 1-in-4 functions when a pass fits only one attempt. It governs scheduling cadence only and does not weaken A57.6.6 per-kind attribution. Recommend confirming.
> 2. Unattributed piece asked after its kind's usable answer counts toward the 3 fresh turns (turns.py, run.py): Consistent with A57.8 ("its unattributed pieces are fresh work again, by message time"). Notably, `service.asking(piece.seen.attempts > 0)` still attributes its dollar cost to `again=1`, preserving A57.7 budget accounting. Recommend confirming.
> 3. Any model attempt of a kind tests the service past the repeat budget ceiling (turns.py, run.py): Faithful to A57.7.2. Rule-settled (`by_rule`) pieces do not mark the kind asked. Recommend confirming.
> 4. Historical attempts from earlier builds evaluated under A57.6.6 per-kind rules at read time (attempts.py): Faithful to append-only storage; any piece previously attributed only via another kind safely re-enters unattributed status until witnessed by its own kind. Recommend confirming.
>
> Case 304's two readings (test_x2_turns.py): Both readings are consistent with A57.2 and A57.8. When the unanswerable message has already failed once, the answerable message wins the first pass. When neither has ever been asked and the unanswerable message is earlier, deterministic message-time order must attempt it first (code cannot predict semantic unanswerability), and once it fails, the answerable message wins the next pass.
>
> 7. Accepted Limitations & Remaining X2 Engineering Obligations
>
> As accurately documented in SPECIFICATION.md and VERIFICATION_INC6_057b9a2ecf.md:
>
> * Accepted limitations: One-pass memory projection lag while withholding stays immediate (A58); single-attempt-per-pass unattributed failure attribution limit; long-outage worst-case billing up to the daily budget; lone failing piece per kind remaining unattributed until another of its kind succeeds; unread unanswerable message holding its counterparty's clock/C18 while named in health.
> * Remaining X2 exit obligations (beyond Increment 6):
>    * Labelled evaluation of per-decider miss/false-work rates, commitment extraction/matching quality, and gap-aware prompts (`olo-promise-match/2`, `olo-triage-participant-gap/1`);
>    * Audit sampling of dismissals (I3);
>    * Calibration of `jev-1.16.0` and an approved threshold set before Jev may dismiss (U3, A5);
>    * Independent auditor's X2 exit checkpoint.
> * Carried-forward engineering debt (before unattended production / next touch):
>    * Replace wall-clock `submitted_at >= now` lost-operation check in `olo/projection.py` with record-order marking + case 306;
>    * Owner restoration of purged messages reopening purge-closed replays (A23, A10);
>    * G1–G10 product-choice scoping before X3;
>    * X3/X4 deferred scope (dispatcher launcher, turn binding, unknown-claim termination proof, `preparing` collection, preparation tools/playbooks, provider-record due times under A55, registry-driven executor).

## Technical Neon, closing, on `dca3b346c2` (as supplied)

> Verdict
>
> PASS on closing candidate dca3b346c2d038f5f6fc6cb6fb32536fb81e5e58 (evidence commit 73a3142b289b0c258d0649cf0cec5bae535d4302) relative to approved candidate 057b9a2ecf1e172406f66e50ec1848b2f606f0d3.
>
> No blocking or non-blocking defects found.
>
> 1. Scope Confinement & Unchanged Guarantees
>
> Production diff (be406b51cc..dca3b346c2): Strictly 3 production files — run.py, turns.py, and report.py — plus 2 test files (test_x2_schedule.py, test_x2_turns.py) and 2 documentation files (SPECIFICATION.md, README.md).
>
> Evidence commit (dca3b346c2..73a3142b28): Strictly 1 file, VERIFICATION_INC6_dca3b346c2.md. The historical 057b9a2ecf verification record is untouched.
>
> Scheduling behaviour unchanged: Turns.next, Turns._repeats, shares, ceilings, and attempt recording are untouched. Turns.retries and the tightened Turns.repeats are purely read-only reporting properties.
>
> Hindsight probe evidence remains applicable: Zero changes to olo/projection.py, olo/hindsight*, olo/memory/, olo/clock/, olo/dispatch/, olo/promises/, olo/purges/, olo/waits/, olo/discovery/, olo/models/, olo/executor/, or any probe script. The 057b9a2ecf probe evidence in be406b51cc stands unchanged.
>
> Frozen refs & boundaries: check_removed.py 0, check_wording.py 0, 0 non-Olo files touched, origin/X2 (1dec123e32) and all frozen tags unchanged.
>
> 2. Verification of A56.1, Cases 307 & 308, and Reporting
>
> A56.1 (run.py, L346-L355, L515-L518; report.py):
>
> All five pass limits (its time ran out, retrieval_cut, retries_cut, repeats_cut, the day's budget is spent) produce status == "partial", exit code 0, and accurate messages in job stderr, health detail, and hermes olo status (conditions()).
>
> Multi-limit reporting is coherent and tested: retries_cut and repeats_cut are updated on every turn so they survive a subsequent _TimeUp; when repeats_cut or SPENT applies, retries_cut is suppressed (may_ask and covered) because additional pass time would not run those retries that day; retrieval_cut now emits an explicit health condition.
>
> Case 307 (independently executed + pytest):
>
> 8 retries with time for 2 (BOUND=400s, 50s/retry): status == "partial", exit == 0, retries_cut == True, and "retries were left at their share of the pass's time" appears in job output, health error, and assess() conditions.
>
> 2 retries with time for 2: status == "succeeded", exit == 0, retries_cut == False, no limit message emitted.
>
> Case 308 (independently executed + pytest):
>
> Past repeat ceiling (covered=False), service down, repeat turn due (since=3) with never-failed work (n0) waiting: asks strictly [u0, n0] (oldest failed piece, then never-failed piece; no other failed piece asked; repeats_cut=True, retries_cut=False).
>
> Next pass with no turn due (since=1) and never-failed n1 waiting: asks strictly [n1].
>
> Documentation corrections (SPECIFICATION.md, L789, L797, L1816, L2008):
>
> Verified A56.1, amended A57.7.3, amended Case 304 (both readings), corrected Choice 3, Fable's conditional acceptance, accepted limitations, carry-forwards (including olo/projection.py + Case 306, the 5 earlier unexplained singletons, 242 scripts/check findings, and olo/canonical.py note), and README.md operator guide match Fable's closing disposition. Leaving VERIFICATION_INC6_057b9a2ecf.md immutable and recording the two sentence corrections in VERIFICATION_INC6_dca3b346c2.md is appropriate evidence hygiene.
>
> 3. Executed Evidence
>
> | Check (detached scratch clone of dca3b346c2) | Result |
> |---|---|
> | Committed-tree checks (check_removed.py, check_wording.py, non-Olo diff) | 0, 0, 0 |
> | Targeted pytest across 6 suites (test_x2_schedule, test_x2_turns, test_x2_attribution, test_x2_work, test_x2_operator, test_build_checks) | 175 passed, 0 failed (74.70 s) |
> | Closing tests directly (test_249, test_307[8-partial], test_307[2-succeeded], test_every_limit..., test_308, multi-limit & what_a_limit_holds tests) | 9 passed, 0 failed |
> | Independent verification script (repro_closing_dca3b346c2.py: Case 307 [8]/[2] + Case 308 turn-due & no-turn-due) | 3/3 PASS |
>
> Limitations: Executed locally in an isolated Windows Python 3.12 virtualenv; read-only review with no paid calls, production access, or repository mutations. Unaffected prior approvals stand unchanged.
