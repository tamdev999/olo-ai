# X2 Stage 2, increment 6: acceptance record

**The product owner accepted X2 Stage 2, increment 6 (the clock, the scheduled pass, unanswered threads and the dispatcher's queue and claims: A44–A59 with their amendments, and A56.1) on 2026-12-23. This acceptance is final.**

- **Accepted implementation, frozen:** `dca3b346c2d038f5f6fc6cb6fb32536fb81e5e58`. Any later change to it is a new candidate. No tag was made.
- **Evidence head:** `73a3142b289b0c258d0649cf0cec5bae535d4302`, which adds one file under `docs/olo/x2/` to the accepted implementation and nothing else.
- **This record:** documentation only, on `73a3142b28`. It also amends the specification (section 11).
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

**Their texts were not supplied to the implementer, so none is reproduced here.** This differs from increment 5's record. The verdicts are recorded on the product owner's statement, in the mandate for this record, and the two original ones also on Fable's ("Both Neon passes stand for everything it does not touch"). What is known of their content is what Fable's disposition says of it:

- **NB1 (technical):** a pass that left retries at their share of its time was recorded as `succeeded`. Corrected by A56.1.
- **NB2 (technical):** past the ceiling with a turn due, a failed piece is asked before never-failed work, unlike the description. The behaviour stands and the description was corrected.
- **A note (architectural):** `olo/canonical.py` passing `source` is functionally identical and needs no change.

What the reviewers ran themselves, and where, is not recorded here, for the same reason.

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

**A correction.** `VERIFICATION_INC6_dca3b346c2.md` says that nothing the probes exercise changed. That is too broad: the asynchronous probe loads a changed file, though it does not reach the changed line. That record is left as it was written, and this statement replaces it.

## Implementation choices accepted

Fable confirmed four with `057b9a2ecf`, the third with its wording corrected. The specification states them (section 11, The clock and the scheduled pass):

1. One count of turns for the whole pass; a turn due at its start is taken first.
2. An unattributed piece asked after its kind's usable answer counts as fresh work. Its cost is still recorded as spent on repeats.
3. Any attempt of the kind tests the service past the ceiling. Where a turn is due at the start of the pass, the least recently attempted failed piece is the test; where none is, never-failed work is.
4. Attempts recorded by an earlier build are read by the present rules.

The choices declared with the earlier candidates were confirmed or corrected in the dispositions on them, as the specification says.

**Three readings of A56.1 were declared with the closing commit** (`VERIFICATION_INC6_dca3b346c2.md`): every limit that holds work back at that point is named; past the day's ceiling for repeats, that is named and not the retries' share of the time; once the day's budget is spent, likewise. Whether the closing verdict speaks of them is not known here.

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
- **The verdicts' texts were not seen by the implementer** (above).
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
