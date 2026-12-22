# X2 Stage 2, increment 5: acceptance record

**The product owner accepted X2 Stage 2, increment 5 (the activation boundary, missing information, purges and settlement by record order: A1–A43) on 2026-12-22, on Fable's final disposition.**

- **Accepted implementation, frozen:** `ef14aad96e51fbc6d8a7aaebf25d055e1784342b`. Any later change to it is a new candidate. No tag was made.
- **Evidence head:** `e96a08c95963d6a087850690b59f52a04e4b7e2b`, which adds four files under `docs/olo/x2/` to the accepted implementation and nothing else.
- **This record:** documentation only, on `e96a08c959`. It also amends the specification (section 11).
- **Independent verification:** both final Neon verdicts on the accepted commit, the architectural and the technical, are **PASS**.
- **Fable's disposition:** architecturally accepted, with no code change required.
- **Full Linux suite on the accepted commit, run twice:** 3,659 passed, 1 failed, 2 skipped; then 3,660 passed, 0 failed, 2 skipped. The failure is explained below.
- **Not ready for unattended production use.** See Deployment restrictions.
- **The model's judgement is not measured.** Only guaranteed properties were checked live.
- **Decision register corrected** by the product owner's six clarifications (below).
- **Publication and any production upgrade:** not part of this acceptance. Each awaits the product owner's authorisation.

## Review history

| Candidate | What it added | Outcome | Record |
|---|---|---|---|
| `57da28c2b0` | A1–A19 | **FAIL**, both Neon reviews. B1: a kept answer and the stale check missed earlier thread content and owner-stated facts. Also M1/NB3 (the late flag), N1 (invalid instants), purge provenance, NB1, NB2, NB4 | `VERIFICATION_ACTIVATION_GAPS_57da28c2b0.md` |
| `66fac185a5` | Remediation of every finding | Fable's disposition: A20 needs no code; A21 needs one narrow change (Jev is never shown a gap) | `VERIFICATION_NEON_REMEDIATION_66fac185a5.md` |
| `dd9ca4a8d4` | A20, A21 | **PASS**, both Neon reviews (see the note below). Live verification then found L2 | `VERIFICATION_A20_A21_dd9ca4a8d4.md`, `LIVE_GAP_MATCHING_dd9ca4a8d4.md` |
| `6ee0e57430` | A22, which resolves L2 | Not reviewed on its own. An intermittent purge failure was investigated at the product owner's direction | `VERIFICATION_A22_6ee0e57430.md` |
| `cecbf7d19d` | A purge ordered by the audit log, not the clock | Fable: not to be accepted as it stood, since a normal sync still restored purged content (A23, A24) | `VERIFICATION_PURGE_ORDER_cecbf7d19d.md` |
| `776d086e53` | A23, A24 | Fable: three choices confirmed, one addition required (A25) | `VERIFICATION_A23_A24_776d086e53.md` |
| `3fbac2a5d2` | A25 | Fable: three corrections required (A26–A28) | `VERIFICATION_A25_3fbac2a5d2.md` |
| `7fe8c1f8ac` | A26–A28 | Fable: what was written from a purged message must be withheld too (A29–A35) | `VERIFICATION_A26_A28_7fe8c1f8ac.md` |
| `e6e7858122` | A29–A35 | Fable: refresh settlement must stop using the clock (A36). The asynchronous probe had failed on it | `VERIFICATION_A29_A35_e6e7858122.md` |
| `fa7d6ce72b` | A36 | Architectural **PASS**. Technical **FAIL** on B1 alone, a defect from X2 Stage 1 in how a restart settles a cancelled operation; the same review passed A22–A36. Fable: B1 confirmed, blocks acceptance, and is wider than a clock step (A37–A43) | `VERIFICATION_A36_fa7d6ce72b.md` |
| `ef14aad96e` (evidence head `e96a08c959`) | A37–A43 | **PASS**, both Neon reviews. Fable accepts | `VERIFICATION_A37_A43_ef14aad96e.md`; this record |

**Two notes on the disposition's basis.**

- **`dd9ca4a8d4`:** the product owner reports that both Neon reviews passed it, and Fable relies on that. One verdict text was supplied to the implementer. It is reproduced below, unattributed, because it was not labelled.
- **`fa7d6ce72b`:** Fable writes that both reviewers cleared it. Precisely, both passed A22–A36; the technical verdict on the candidate was FAIL, on B1.

## Evidence for acceptance

| Evidence | Result | Where |
|---|---|---|
| Full Linux suite on `ef14aad96e`, 8 workers, retries off, first run | 177 files: 3,659 passed, **1 failed**, 2 skipped (406.3 s); log SHA-256 `7bd46bfd43fe06dca13be09632d4ed3531aad25bedb19e2b2e336d6012eeffda` | `VERIFICATION_A37_A43_ef14aad96e.md`; logs not committed |
| The same, second run | 177 files: 3,660 passed, 0 failed, 2 skipped (397.1 s); log SHA-256 `588ca2337679099a8dfe9e04022d6d93575e09c1e50930b5b292d102cb03637f` | Same record |
| Hindsight 1.2.1 with the stub model, on the exact commit | Asynchronous 23 of 23, derived memory 20 of 20, isolation 15 of 15 | `hindsight_{async,derived,isolation}_stub_ef14aad96e.json` |
| Technical Neon's B1 and Fable's restart during a run | Reproduced on `fa7d6ce72b`; neither occurs on `ef14aad96e`. Technical Neon reproduced both independently | Same record; technical verdict below |
| Process and port attribution on the supported host | 40 of 40 answers attributed on ::1 and on 127.0.0.1; another process named in its place refused | Same record |
| Fable's cases 68–216 | Each demonstrated, except the clock's own firing (cases 74–79 and 111, and parts of 90 and 178), which is Increment 6's | The verification records above |
| Mutation of the A37–A43 guards | 60 of 60 caught, eight only after tests were added. Run on the working tree that became `73490cf462` | Same record |
| Live verification on `dd9ca4a8d4`, synthetic data, one authorised run | 97 of 97 guaranteed-property checks; about $0.005. Found L2, resolved by A22 | `LIVE_GAP_MATCHING_dd9ca4a8d4.md` |
| Technical Neon's own runs on `ef14aad96e`, on Windows, no paid call | 310 passed, 0 failed, 17 skipped (Linux only); adversarial script 4 of 4 | Technical verdict below |
| Committed-tree checks | Untracked files 0; `check_removed` 0; `check_wording` 0; build checks 35 passed | Same record |
| `scripts/check` | Exit 1, with the same seven failing checks and 242 blocking findings as before this increment | Same record |
| Hermes core boundary | No Hermes core change; `olo/executor/` unchanged | Same record; both verdicts |

**The one failure** is `test_gmail_backfill_paging.py::test_a_page_token_google_refuses_fails_the_run_visibly_and_keeps_the_cursor`. The test reads "the latest run" by start time, and this machine's clock steps back. Forcing a step fails it the same way on `fa7d6ce72b` and on `ef14aad96e`. Technical Neon confirmed the mechanism and that this increment's last change does not touch it. That a step fell there in the suite was not recorded.

## Corrections to the disposition

Fable's disposition lists the first five subjects below, and learned memory, as product decisions still open. The product owner clarified all six on 2026-12-22, for this record. Parts of the first three were already decided on 2026-12-20, in the mandate for A1–A19. The disposition is reproduced below as supplied; the specification's register (section 11) states the decisions.

| Subject | Decided | What remains open |
|---|---|---|
| **1. Activation boundary** | Per source, approved by the owner | Nothing |
| **2. Historical reconstruction** | The configured backfill scope, with budgeted pause-and-resume | The model budget in production |
| **3. Unreadable information after activation** | Escalated as an unresolved-information handoff, never as invented business work | Nothing |
| **4. Moving a boundary earlier** | Only by the owner's explicit approval of a new boundary record. No production change is authorised | Nothing |
| **5. Reach of A13** | Gap-aware triage is kept, whatever the gap's age | Nothing |
| **6. Learned memory after a purge** | The direction: authorised selective insight retention, followed by reconstruction | The detailed product decisions, with G1–G10. Nothing is built |

How the accepted code stands to them:

- **1, 4 and 5** are as built (A1, A13).
- **2:** a message whose budget is refused stays owed and is retried, never skipped (C14). The scheduled run that resumes it is Increment 6's.
- **3:** status and the operator's review list the message as lacking information, and no work item is made of it.
- **6:** learned memory is left alone (option A), except that retiring a purged message's own document clears what was learned in its scope.

## Implementation choices accepted

Fable confirms all seven declared at `ef14aad96e`, as built:

1. **An answer nobody can attribute records nothing.** It confirms no start and is no adoption, so it releases nothing.
2. **Any HTTP answer from a server Olo did not identify is an adoption,** an error included, also when the identified process dies before it is looked up.
3. **A start that fails to create a process stays an adoption** (A40). Earlier waiting operations then need a host restart.
4. **An adopted server is recorded again under a new boot,** so that a host restart under one is on record.
5. **What supervision cannot see is a limitation,** listed below.
6. **The reconciliation after a restart uses the position.** The first run after the upgrade reconciles each bank once more.
7. **Earlier tests changed by the ruling,** in four test files. Technical Neon verified that their guarantees are preserved.

The choices at the earlier candidates were confirmed or corrected in Fable's rulings A20–A36, and stand in the specification as amended (section 11, as built).

## Deployment restrictions

- **The upgrade is one-way.** No build from before A23, or from before A37, may run on an upgraded database (A28, extended). An older build does not refuse one, so this is an operating rule.
- **Every earlier cancelled operation waits again after the upgrade.** One supervisor restart releases those with no adoption on record. For the rest only a host restart does. Neither is automatic, and `hermes olo status` names the route for each.
- **Olo restarts neither Hindsight nor the host to settle an operation** (A43).
- **The supported host is Linux.** Boot identity exists only there. Elsewhere the host-restart route is unavailable and those operations stay waiting.
- **Process attribution is shown on one host:** WSL 3.0.5 with Consomme networking. On any other, run probe check 8 before relying on settlement.
- **Settlement rests on Hindsight 1.2.1's behaviour** (section 11) and on one Hindsight server for each database, on Olo's own host. A Hindsight upgrade requires that reading again.
- **Not ready for unattended production use.** The scheduled runs and the owner commands listed below are not built.
- **Jev dismissal stays off** until calibration and an approved threshold set (U3).
- **No source is activated** until the owner has approved its boundary and the retry policy (A1, A19).
- **Nothing is pushed or tagged,** and production has not been touched.

## Verification limitations

- **Intelligence quality is unmeasured.** It needs the labelled evaluation. The live counts are not an accuracy rate.
- **Nothing ran live after `dd9ca4a8d4`.** A22 was shown by replaying the recorded L2 exchange offline, at `6ee0e57430`.
- **A23–A43 have no real-mailbox or production evidence.**
- **No host was restarted.** A42 is shown with boot identities set by the tests.
- **A server Olo did not start is invisible in two cases:** one that came and went between two supervision passes, and one sharing the database from another port. The second is the existing deployment assumption. The architectural review names a third, narrower one: a server sharing Olo's own port that closes every connection at once is recorded as nothing.
- **Both final Neon reviews ran on Windows.** Linux-only paths were checked by reading the code and the committed Linux evidence.
- **Mutation testing ran on the working tree** that became `73490cf462`, not on the final commit.
- **Intermittent failures whose causes are still unknown,** none seen in the final runs:
  - `test_s5_cron_e2e.py`;
  - `test_draft_conflicts.py`;
  - derived probe check 6, at `66fac185a5`;
  - isolation probe phase 7, once at `cecbf7d19d` ("business bank not settled after 90 runs"). The disposition does not list this one.
- **`scripts/check` still exits 1,** as in the evidence table.

## Obligations

None is a defect in this increment.

### Increment 6

- **Clock firing:** cases 74–79 and 111, and the firing parts of cases 90 and 178. One due signal for each commitment and due time (W8), from current commitments only, never for an unsettled or retracted one.
- **The firing record** that supersedes A20's late flag.
- **Scheduling:**
  - `tend`, before discovery, with each source's retriever;
  - `settle_owed`, after discovery's decisions;
  - `settle_by_rule`, on every run, whether or not discovery, a model or a budget is available (C20.4).
- **The restatements owed after a purge** (A31), from permitted evidence.

### Owner operations, before production use

The first three are needed before any source is activated. The functions behind them exist and refuse anyone but the bound owner; the commands do not.

- Commands to record and approve a boundary (A1).
- The retry-policy record (A19).
- Source lost and source back (A15).
- Restoration of a purged message, including reopening the replays the purge closed (A23, A10). Not built.

### Before X3

- **G1–G10,** below, with the selected direction for learned memory: authorised selective insight retention, then reconstruction. Nothing of either is built.
- **Preparation rules:**
  - no reply where no readable message shows the subject (A33);
  - insufficient context never justifies speculative action;
  - withheld text is never read, and a superseded proposal is prepared again from permitted evidence or not at all (A29–A32).
- **A model-drafted reason the owner accepted is withheld,** once that surface exists (A29).

### X4

- **The proposal is checked at the moment of acting,** the executor's own journal included (A32).
- **Whether a reply may be threaded by provider identifiers** (A33).
- **No action on a basis that is missing, unsettled or unresolved.**

### Evaluation

- **The labelled evaluation,** including the two prompts A12 and A13 changed, and the extra calls caused by interaction dates in the basis.
- **Jev calibration** on `jev-1.16.0`, with no threshold inside Jev's run-to-run spread (A22).

### Small corrections, none blocking

- The Gmail paging test should order by record, not by start time.
- `conditions()` raises on a partly initialised database (technical review). Not reachable on a migrated one.
- A refresh folded into an operation older than the hundred listed (architectural review of `fa7d6ce72b`).
- Two clock comparisons remain. They settle nothing and may stay: the consolidation count and the reconciliation report.

### Carried from earlier acceptances

Fable's disposition does not repeat these. Nothing has closed them, unless marked.

**Integrated discovery and the scheduled run** (increments 1–4)

- Schedule by `decision_owed`; retry waiting, undecided and stale signals; restate blocked items.
- Run the promise check on a representation upgrade, once and with no duplicate promise.
- Recover a failed identity settlement, or count it as undecided and never as complete.
- Pass one judgement time to every caller of `apply()`.
- Leave a signal undecided and retried when the budget refuses an attempt.
- Set `thinking` explicitly in the worker's generative configuration, or give an output limit that covers reasoning.
- Report how often Jev was unavailable.
- Take due signals from current commitments only, and record no commitment without the writer.

**X3 preparation**

- No turn starts, and no result is accepted, while a signal the item answers has a decision owed.
- Withhold unsettled commitments, from the counterparty timeline too.
- State the gaps of the record each context tool reads (A12, A13, A17).
- Recipients (M6); sessions and transcripts (E5); preparation reads (E2, E7); handoff of a withheld signal that still needs a response (M5); Bcc isolation in handoffs.
- Count the combined message before restricting email context (`outside_parties`).
- Proposals keyed by item and version, and checked with `usable`.
- Provider neutrality: only Calendar has a newest-revision reader, and candidate gathering reads Calendar fields directly (I10).

**Timelines and memory**

- Follow the version read rule (E6).

**Health and operator**

- Surface owed outcomes, unsettled counterparties, promisees not recorded and the oldest blocked message.
- One view of an undetermined item and its identity question (K3), and of merged handoff reasons (I13).

**Evaluation and calibration**

- Extraction and matching: missed, invented and misassigned promises, and false fulfilments.
- Same-matter and triage quality.
- Miss rates for each decider, and audit sampling of dismissals (I3).
- An approved threshold set, before Jev may dismiss.

**Spend**

- Olo's ledger bounds only Olo's spend on a generative account it shares with Hindsight's model. The owner may want a provider-side limit before scheduled runs.

**Minor hardening** (increment 3)

- Zero-token usage on an HTTP 200 reply.
- Token counts of 2^63 or more.
- A judge double that omits a same-matter conclusion.

**Closed by this increment**

- The provider's model build is recorded in triage decisions and commitment outcomes (increment 4).
- Every wait for content can end (increment 1, obligation 5), once the owner has approved the policy and the scheduled run calls `tend`.
- What backfilled mail may open, and what becomes of a promise already past due (increments 1–4, open decision): decided on 2026-12-20.

The specification's Carry-forwards and Explicitly deferred lists stand beside this one.

## G1–G10

**Not part of this acceptance.** They are separately scoped design requirements for before X3, with no mandate to implement, and nothing of them is built. Their text has not been supplied to the implementer and is not in the repository.

These product choices are open:

- purge granularity;
- what "forget completely" reaches;
- who drafts insights;
- limits on insights;
- use in outgoing text;
- expiry;
- whether an owner-edited candidate keeps the "drafted by a model" label.

The direction for learned memory after a purge is selected (clarification 6). Its detail is open with them.

## Decisions still open

| Decision | Owner | Needed |
|---|---|---|
| The detailed product decisions behind the direction selected for learned memory: the product choices of G1–G10, above | Product owner | Before X3 |
| The model budget in production for reconstructing historical commitments | Product owner | Before a source with history is activated |
| Whether one automatic supervised restart of Hindsight is ever allowed. None is authorised now (A43) | Product owner | Before X3 relies on unattended projection |
| When to make the supervised restart in production after the upgrade | Product owner | At the upgrade |
| Whether sending counterparty content to two outside model providers is acceptable, and on what terms | Product owner | Before any non-test data is used |
| Jev's billing terms | Product owner | Before X2 relies on cost |
| Authorisation for the worker to use the generative key | Product owner | Before the worker's generative client runs |
| Where the worker's Jev key lives | Product owner | Before the worker's Jev client runs |
| Whether Olo is English-only by intent | Product owner | Before X5 evaluation material is written |
| Numeric acceptance targets marked "to set" | Product owner, from the architect's proposal | After the first measured baselines |
| Who supplies the calibration and the held-out evaluation material | Unassigned | Before X2 acceptance |
| The provider-record shape (I10) | Architect | X3 |
| Whether owner facts carry an internal-only marker | Architect | Before X3 |
| How a capability's skill is referenced | Architect | X3 |
| Whether the extensibility test also adds an adapter and a provider record type | Architect | Before X5 acceptance |

## Source of the texts below

All were supplied by the product owner. The wording is unchanged, with one privacy redaction. Otherwise only the layout is adapted: each text is quoted, and tabulated text is set as tables.

**Privacy redaction.** In the technical verdict on `fa7d6ce72b`, under its verification limitations, a personal local checkout path is replaced by "[local checkout path redacted]". This is a privacy redaction only: the technical verdict is unchanged.

- The two verdicts on `ef14aad96e`, Fable's disposition and the six clarifications came with this acceptance.
- The verdicts were not labelled when supplied. Those on `ef14aad96e` and `fa7d6ce72b` are told apart by what Fable attributes to each: `conditions()` and the reproduction of B1 to the technical, the folded refresh to the architectural.
- The two verdicts on `fa7d6ce72b` came with the A37–A43 mandate. They are included because the final reviews cover only what came after that candidate.
- The verdict on `dd9ca4a8d4` came with the live-verification mandate, and is included for the same reason.
- Both verdicts on `57da28c2b0` were FAIL. Their findings are set out in `VERIFICATION_NEON_REMEDIATION_66fac185a5.md` and are not repeated.

## Fable's final disposition (as supplied)

> Final architectural disposition: X2 Stage 2, Increment 5
>
> Accepted. Candidate `ef14aad96e51fbc6d8a7aaebf25d055e1784342b`, evidence head `e96a08c95963d6a087850690b59f52a04e4b7e2b`, is aligned with A1–A43 and the foundations before them. No code change is required for acceptance.
>
> This is architectural acceptance only. Product-owner approval, any push or tag, and any production upgrade remain your decisions.
>
> Basis
>
> I read the final evidence record and the two final Neon reports. I ran no tests and did not repeat the audits.
>
> * A1–A21: both Neons passed `dd9ca4a8d4`, as you report.
> * A22–A36: both reviewers cleared `fa7d6ce72b`. The one blocker, B1, is corrected by A37–A43.
> * A37–A43: both Neons pass `ef14aad96e`. Technical Neon reproduced B1 and my restart-during-a-run finding failing on `fa7d6ce72b` and corrected here.
> * Linux suite on the candidate, run twice: the first run had 3,659 passed, 1 failed and 2 skipped; the second had 3,660 passed, 0 failed and 2 skipped. The one failure is a Gmail paging test that reads "the latest run" by start time; this change does not touch it.
> * Hindsight stub probes on the exact commit: asynchronous 23 of 23, derived 20 of 20, isolation 15 of 15.
> * Live evidence: one authorised run on `dd9ca4a8d4`, on synthetic data, with 97 of 97 guaranteed-property checks. It found L2, which A22 resolved.
>
> Opus's seven declared choices at this candidate
>
> All seven are confirmed as built. Three deserve a note:
>
> * An answer nobody can attribute records nothing. It confirms no start and is no adoption, so it cannot release anything.
> * A start that fails to create a process stays an adoption. This follows A40's wording and errs towards waiting. Earlier waiting operations then need a host restart.
> * What supervision cannot see is accepted as a limitation. It is listed below.
>
> Deployment restrictions
>
> * The upgrade is one-way. No build from before A23 or before A37 may run on an upgraded database (A28, extended).
> * After the upgrade, every earlier cancelled operation waits again. One supervisor restart releases those with no adoption on record; otherwise only a host restart does. Nothing makes either automatic, and `hermes olo status` names the route for each.
> * Olo never restarts Hindsight or the host to settle an operation.
> * The supported host is Linux. Boot identity exists only there; elsewhere the host-restart route is unavailable and those operations stay waiting.
> * Process attribution is shown on one host: WSL 3.0.5 with Consomme networking. Another host needs probe check 8 run on it before settlement is relied on.
> * Settlement rests on Hindsight 1.2.1's behaviour (§11) and on one Hindsight server per database, on Olo's own host. A Hindsight upgrade requires that reading again.
> * Not ready for unattended production use. The scheduled jobs and the owner commands listed below are not built.
> * Jev dismissal stays off until calibration (U3).
> * Nothing is pushed or tagged, and production has not been touched.
>
> Verification limitations
>
> * Intelligence quality is unmeasured. The live run checked guaranteed properties, not whether judgements are right. That needs the labelled evaluation.
> * Nothing ran live after `dd9ca4a8d4`. A22 was shown by replaying the recorded L2 exchange offline at `6ee0e57430`; no provider was called.
> * A23–A43 have no real-mailbox or production evidence.
> * No host was restarted. A42 is shown with boot identities set by the tests.
> * A server Olo did not start is invisible in two cases: one that came and went between two supervision passes, and one sharing the database from another port. The second is the existing deployment assumption.
> * Both final Neon runs were on Windows. Linux-only paths were checked by reading the code and the committed Linux evidence.
> * Mutation testing ran on the working tree that became `73490cf462`, not on the final commit.
> * Causes still unknown: earlier intermittent failures of `test_s5_cron_e2e.py`, `test_draft_conflicts.py` and derived probe check 6. None appeared in the final runs.
> * `scripts/check` still exits 1 with the same seven failing checks and 242 findings as before this increment.
>
> Outstanding obligations
>
> Increment 6
>
> * Clock firing: cases 74–79 and 111, and the firing parts of cases 90 and 178.
> * The firing record that supersedes A20's late flag.
> * Scheduling of `tend`, `settle_owed` and `settle_by_rule`.
> * Scheduled restatements owed under A31.
>
> Owner operations, before production use
>
> * Commands to record and approve a boundary (A1).
> * The retry-policy record (A19).
> * Source lost and source back (A15).
> * Restoration of a purged message, including reopening replays the purge closed (A23, A10).
>
> Before X3
>
> * G1–G10, listed separately below.
> * Preparation rules: the reply-subject limit (A33), and "insufficient context never justifies speculative action".
> * Withholding of a model-drafted reason the owner accepted, once that surface exists (A29).
>
> X4
>
> * The check of a proposal at the moment of acting, including the executor's journal (A32).
> * Whether a reply may be threaded by provider identifiers (A33).
>
> Evaluation
>
> * The labelled evaluation.
> * Jev calibration, with no threshold inside Jev's run-to-run spread (A22).
>
> Small corrections, none blocking
>
> * The Gmail paging test should order by record, not by start time.
> * `conditions()` raises on a partly initialised database (Technical Neon).
> * A refresh folded into an operation older than the hundred listed (Architectural Neon).
> * Two remaining clock comparisons, which settle nothing and may stay: the consolidation count and the reconciliation report.
>
> G1–G10
>
> It remains separately scoped design for before X3, with no implementation mandate. It is not part of this acceptance.
>
> Its product choices are open:
>
> * purge granularity;
> * what "forget completely" reaches;
> * who drafts insights;
> * limits on insights;
> * use in outgoing text;
> * expiry;
> * whether an owner-edited candidate keeps the "drafted by a model" label.
>
> The decision on learned memory after a purge is open with it.
>
> Other product decisions still open
>
> * From A1–A19:
>    * whether the boundary is per source or business-wide;
>    * the depth and budget of historical commitment reconstruction;
>    * whether an unreadable post-activation message becomes work for a person;
>    * who approves a boundary, and whether moving one earlier is allowed in production;
>    * the reach of A13.
> * Carried from earlier:
>    * provider-record shape (I10);
>    * Jev billing terms;
>    * worker authorisation for the generative key;
>    * who supplies calibration and held-out material.

## Architectural Neon, on `ef14aad96e` (as supplied)

> Verdict: PASS — Candidate ef14aad96e51fbc6d8a7aaebf25d055e1784342b
>
> Scope reviewed: Incremental A37–A43 correction from fa7d6ce72b to ef14aad96e51fbc6d8a7aaebf25d055e1784342b (plus docs-only verification commit e96a08c95963d6a087850690b59f52a04e4b7e2b) against Fable's A37–A43 and preserved unsettled-operation invariants. Read-only; no code modified, no paid calls, no publication, no reopening of unrelated accepted areas.
>
> A37–A43 are cleanly and faithfully implemented. Both the wall-clock step defect (B1) and the mid-run restart defect are eliminated by replacing all time-based settlement logic with append-only SQLite lifecycle ordering, OS-level socket/process attribution, and Linux kernel boot identity.
>
> 1. Core Architectural Confirmations
>
> | Area | Result | Verified Implementation Evidence |
> |---|---|---|
> | Authoritative lifecycle ordering (A37, A39) | Confirmed. | lifecycle.py orders every lifecycle transition by hindsight_service_events.id (AUTOINCREMENT), with zero time comparisons in settlement (restart_evidence() and _restart_since() removed). projection.py calls lifecycle.stamp(conn, op) inside _settle()'s BEGIN IMMEDIATE … COMMIT transaction after the server's reply, never carrying a run-start timestamp. Repeated child/parent cancellation moves the stamp forward (lifecycle.stamp() overwrites with current position(conn) and boot_identity()). refresh.py preserves the stamp when adopting swept server rows. History._supervisor_restarted() (lifecycle.py) requires an identified start in force at s.position, a later start begun after s.position that is identified and confirmed (min(proofs)), and zero adoptions in [force.position, min(proofs)]—so later adoptions after confirmation do not undo settlement. |
> | Three-step start & OS process/port attribution (A38) | Confirmed. | _start() (hindsight_service.py) checks configuration, verifies the prior process dead (_alive fails closed to True on non-NoSuchProcess psutil.Error, lines 318–323), checks executable and key file (_environment), commits BEGUN before spawn(spec), and then commits started/restarted (start=begun) with pid and birth. answering() (hindsight_service.py) binds a Linux loopback socket (SO_BINDTODEVICE b"lo", 127.0.0.2:0 for IPv4 so WSL keeps both ends in the Linux kernel), disables auto-reconnect (conn.auto_open = 0), executes the health exchange on that exact socket, and requires both CONN_LISTEN on spec.port and exact (laddr == server, raddr == caller) TCP socket ownership by the verified (pid, birth) before lifecycle.confirm() records CONFIRMED once per start. |
> | Adoption handling & boot identity (A40, A42) | Confirmed. | Any HTTP answer (result.answered) attributed to OTHER (dead/unlistening identified process, or still-open answered connection owned elsewhere) records ADOPTED via note_adoption(), once per boot (lifecycle.py). In _entries() (lifecycle.py), any BEGUN without a matching IDENTIFIED row is treated as ADOPTED at its own position. An adoption inside A39's span permanently blocks the supervisor route. boot_identity() (lifecycle.py) reads Linux's /proc/sys/kernel/random/boot_id (never boot time), returning None when unavailable; _host_restarted() (lifecycle.py) settles only on a strictly later lifecycle row carrying a different non-None boot ID. |
> | Migration safety (A41, A28 extended) | Confirmed. | lifecycle.adopt() (lifecycle.py), called inside olo.store.migrate() and hindsight_service.migrate() transactions, is idempotent, skips empty DBs, appends one _UPGRADED row, and stamps all existing cancelled/failed operations with (at, boot_identity(), legacy=1)—so no prior time-based conclusion carries over. Legacy supervisor settlement requires a start in force at upgrade, zero adoptions anywhere up to confirmation (since = 0), and when > first (time used strictly to withhold, lines 257–263). Refused retains remain excluded by _RETAINS (hindsight_unsettled.py). A28's one-way upgrade rule is updated in SPECIFICATION.md and README.md. |
> | Preservation of unsettled-operation protections (A43) | Confirmed. | Zero new restart authority in Olo; waiting operations never trigger or hasten supervisor restarts. Timeout-only retain cancellation, identical-rendering retry gating, held-open retirements, pre-deletion invalidation/refresh obligations, concurrent consolidation/refresh blocking, and A36 refresh settlement are untouched. hindsight_unsettled.conditions() (hindsight_unsettled.py) accurately names the supervisor route or host-restart-only route (or no-boot-ID state) via History.route(). Post-restart reconciliation (hindsight_reconcile.py, projection.py) cleanly uses lifecycle.started_since(). |
> | Boundary & build checks | Confirmed. | Zero changes outside olo/, tests/olo/, scripts/olo/, docs/olo/ since X1.1-FINAL; olo/executor/ untouched; check_removed.py and check_wording.py exit 0 with 0 findings (allowlist entries are strictly PRAGMA table_info migration checks). |
>
> 2. Specific Assessments
>
> A. Recording nothing (UNKNOWN) when attribution is unclear (hindsight_service.py, hindsight_service.py)
>
> Assessment: Architecturally sound and proportionate, with one bounded edge case to recognize.
>
> Why it is the right choice:
>
> Whenever Olo's identified process is dead (not _alive), not listening on spec.port (not _owns(CONN_LISTEN)), or a still-open answered connection belongs to another process, answering() returns OTHER and records ADOPTED immediately.
>
> UNKNOWN occurs only when Olo's identified process is alive and listening on spec.port, yet either (i) Olo's own process answered unhealthy (which is neither a confirmation nor an adoption), (ii) the answered socket was already closed before socket-table inspection (not _still_open(conn.sock)), or (iii) a transient psutil.Error / OSError prevented reading the socket table or direct socket.
>
> Recording nothing on UNKNOWN is strictly fail-closed for confirmation: an unconfirmed start never settles any operation under A39. Conversely, recording ADOPTED on UNKNOWN would turn any transient Connection: close or /proc read failure on Olo's own live process into an irreversible adoption blocking the supervisor route until a host reboot.
>
> Bounded edge case: If a foreign server simultaneously shares spec.port alongside Olo's still-alive listening process (requiring SO_REUSEPORT or overlapping 0.0.0.0/127.0.0.1 bind) and closes every HTTP connection immediately (Connection: close), answering() returns UNKNOWN rather than OTHER, so no ADOPTED row is written. Under the documented single-server deployment assumption, this is an acceptable boundary—and strictly better than false permanent adoptions.
>
> B. Whether the stated supervision blind spot undermines A39–A40
>
> Assessment: Does NOT undermine A39–A40 under Hindsight's verified single-process worker model.
>
> Why:
>
> Opus's stated blind spot is a foreign server F that starts on spec.port (after Olo's pid1 died) and exits before the next supervision pass.
>
> Under A39, settlement requires a later start (start_2, begun after the stamp and after pid1 is verified dead) to be identified and confirmed. If F already came and went (exited) before start_2 is confirmed, then both pid1 and F are already gone—and because Hindsight 1.2.1 runs its worker in-process (SPECIFICATION.md §11), an exited server cannot continue writing after start_2 is confirmed.
>
> If F is still alive on 127.0.0.1:spec.port when supervision or start_2 runs, either supervise_once detects F (OTHER → ADOPTED) or start_2 fails to bind the port (EADDRINUSE) and exits, leaving supervise_once to record ADOPTED on F's answers.
>
> The only case that genuinely escapes port-based supervision is a concurrent foreign Hindsight server sharing the same database on a different port or wildcard address (0.0.0.0 alongside 127.0.0.1 with SO_REUSEADDR)—which is already explicitly documented as a deployment assumption outside Olo's observability in SPECIFICATION.md §11 and hindsight_service.py.
>
> 3. Operational Note (As Documented)
>
> As A41 requires, upgrading a database with prior cancelled/worker-failed operations causes them to wait again until one confirmed supervisor restart (or a host restart where an adoption is on record), triggered at the owner's discretion; hermes olo status surfaces the exact route for each.

## Technical Neon, on `ef14aad96e` (as supplied)

> Verdict
>
> PASS on candidate ef14aad96e51fbc6d8a7aaebf25d055e1784342b (evidence commit e96a08c95963d6a087850690b59f52a04e4b7e2b) against Fable's A37–A43 and verification cases 195–216.
>
> Both original blockers (Neon's B1 clock-step defect and Fable's restart-during-a-run defect) were independently reproduced failing open on fa7d6ce72b and verified resolved on ef14aad96e. No blocking defects were found.
>
> 1. Commit Integrity & Scope
>
> Evidence commit (ef14aad96e..e96a08c959): Strictly documentation and evidence only (4 files under docs/olo/x2/: VERIFICATION_A37_A43_ef14aad96e.md and 3 stub-probe JSONs).
>
> Probe JSONs: All three (hindsight_async_stub_ef14aad96e.json 23/23, hindsight_derived_stub_ef14aad96e.json 20/20, hindsight_isolation_stub_ef14aad96e.json 15/15) are stamped with exact SHA ef14aad96e51fbc6d8a7aaebf25d055e1784342b and have 0 credential-pattern hits.
>
> Boundaries & refs: check_removed.py 0 findings, check_wording.py 0 findings, 0 files touched outside allowed Olo paths since a349503707, origin/X2 (a349503707) and all frozen tags (X0.5, X1-FINAL, X1.1-FINAL, X2-STAGE1-FINAL, main) unchanged.
>
> Modified existing tests (test_hindsight_service.py, test_x11_supervision.py, test_x2_async_operations.py, test_trusted_runtime.py, fake_hindsight_api.py): Verified all edits preserve original guarantees and only supply explicit attribution callbacks for stand-in processes, record-order restart assertions, HTTP/1.1 keep-alive on the fake server, and the three-record start sequence (begun, started, confirmed).
>
> 2. Independent Reproduction of Both Original Blockers
>
> Executed end-to-end through olo.projection and the supervisor on a detached worktree of fa7d6ce72b vs. ef14aad96e:
>
> | Blocker | fa7d6ce72b (previous candidate) | ef14aad96e (this candidate) |
> |---|---|---|
> | B1 (clock step -0.5 s / -30 s after restart) | FAILED OPEN: unsettled_retains == {}; changed rendering submitted (submissions == 2) beside live cancelled retain | FIXED: unsettled_retains keeps cancelled retain (doc:b1w, doc:b1n) and unsettled_operations keeps cancelled mental_model; changed rendering waits until confirmed next restart (even with clock stepped back -30 min) |
> | Fable (restart during stage run, no clock step) | FAILED OPEN: unsettled_retains == {}; changed rendering submitted (submissions == 2) because cancellation recorded the run's earlier start time (T=61 < T=62) | FIXED: _settle stamps latest lifecycle.position(conn) inside its transaction after the restart; op stays unsettled until a subsequent confirmed start |
>
> 3. Verification of A37–A43 (Cases 195–216)
>
> Record-order settlement & 3-step starts (A37–A39; lifecycle.py, projection.py, refresh.py):
>
> _start (hindsight_service.py) validates config, executable, key file, and that the prior identified process is gone before recording begun, then spawns and records started/restarted (start_id = begun). confirm() records confirmed once per start only after OS-attributed healthy answer.
>
> _settle stamps (position(conn), boot_identity(), 0) atomically for cancelled and failed operations; child-cancellation retries keep the operation submitted until completion and then stamp the latest position (case 202); resolve_intent preserves all three stamp columns when adopting a swept server row; refused retains (refused: HTTP ...) remain immediately settled (case 203).
>
> Post-restart reconciliation (projection.py, hindsight_reconcile.py) also uses lifecycle_position.
>
> Legacy migration (A41; lifecycle.py, store.py):
>
> Independently reproduced downgrading a DB to pre-A37 schema and upgrading via migrate(): records _UPGRADED once, stamps all cancelled/failed rows with lifecycle_legacy=1, second migrate() moves no stamp, previously clock-released ops wait again, one confirmed restart releases clean legacy ops only after confirmation, legacy ops timed <= first start or in a DB with any historical adopted row stay blocked on the supervisor route.
>
> One-way upgrade operating rule (A28 extended) is documented in SPECIFICATION.md and README.md.
>
> Boot-identity settlement (A42; lifecycle.py, L232-L234):
>
> Reads /proc/sys/kernel/random/boot_id on Linux (None elsewhere; never boot time). Verified that host-only operations (adoption since, unidentified start, stopped in force, legacy with adoption, legacy before first start) remain unsettled across repeated supervisor restarts under the same boot identity and under None, stay unsettled until a lifecycle record is actually written under the new boot identity, and settle once a post-stamp lifecycle row carries a different non-null boot identity. note_adoption re-records once per boot so host restarts under an adopted server are captured.
>
> Health routes & protections (A43; hindsight_unsettled.py):
>
> Verified conditions() names exact routes (supervisor vs. host restart vs. no boot identity), never offers a supervisor restart for host-only cases, and Olo never starts/stops/restarts Hindsight or the host for waiting operations.
>
> 4. Actual Process Attribution, Ambiguity & Changes Between Passes
>
> Actual OS process attribution (hindsight_service.py):
>
> Checks _alive(pid, birth) (worker_birth kernel start ticks), _owns(pid, CONN_LISTEN on spec.port), opens a direct loopback socket (SO_BINDTODEVICE=b"lo" + 127.0.0.2 on Linux to bypass WSL's Windows relay), runs _exchange with auto_open=0, verifies exact 4-tuple (server, caller) ownership in psutil.Process(pid).net_connections(kind="tcp"), and re-verifies _alive(pid, birth) to block PID-reuse races.
>
> Executed locally on live loopback processes: 10/10 IDENTIFIED for the answering server, OTHER for a live non-listening idle process, wrong birth, and None, and UNKNOWN when net_connections raises AccessDenied.
>
> Linux/WSL evidence (hindsight_async_stub_ef14aad96e.json, check 8): 40/40 IDENTIFIED on both ::1 and 127.0.0.1 against real Hindsight 1.2.1, OTHER when another process PID was supplied, ending at confirmed.
>
> Ambiguous attribution (UNKNOWN) cannot prematurely release protections:
>
> Verified across 3 consecutive supervise_once passes returning Probe("healthy") + attribute=UNKNOWN after a new begun/started start: zero lifecycle rows appended (position unchanged), confirmed not written, and unsettled retains remain blocked until real attribution confirms.
>
> Changes between supervision passes cannot prematurely release protections:
>
> Foreign server answering while Olo's recorded process is dead or not listening (even answering HTTP wrong_key / 401 / 503): answering() returns OTHER → ADOPTED recorded (alongside misconfigured if applicable) → blocks supervisor settlement permanently even after later confirmed restarts.
>
> Start begun whose spawn() fails before identification: treated as ADOPTED at begun → blocks earlier operations permanently on the supervisor route.
>
> Process exiting between probe() and answering(): NoSuchProcess / _alive == False returns OTHER → records ADOPTED (fails closed).
>
> Documented blind spot: A rogue server that starts and exits completely between two supervision passes without answering Olo leaves no record; once gone, it cannot continue running concurrently with Olo's next confirmed non-SO_REUSEPORT process on 127.0.0.1:port.
>
> 5. Independence of Reported Gmail Paging Failure
>
> git diff --stat fa7d6ce72b..ef14aad96e -- olo/runner.py olo/adapters/ tests/olo/test_gmail_backfill_paging.py is empty (zero lines touched).
>
> test_gmail_backfill_paging.py passes cleanly on ef14aad96e (5/5 passed in our pytest run).
>
> Confirmed the exact failure mechanism in test_gmail_backfill_paging.py: the test selects the latest run with ORDER BY started_at DESC LIMIT 1. Simulating a backward wall-clock step between run 1 (succeeded) and run 2 (failed) causes ORDER BY started_at DESC to return 'succeeded' while ORDER BY rowid DESC returns 'failed'. Fully independent of A37–A43.
>
> 6. Executed Evidence & Non-Blocking Notes
>
> | Check (detached scratch clone of ef14aad96e) | Result |
> |---|---|
> | Committed-tree checks (check_removed.py, check_wording.py, core boundary) | 0, 0, 0 non-Olo files |
> | Targeted pytest across 10 suites (test_x2_a37, test_hindsight_service, test_x11_supervision, test_x2_async_operations, test_x2_replacement, test_x2_derived_invalidation, test_x2_a36, test_x1_remediation, test_gmail_backfill_paging, test_build_checks) | 310 passed, 0 failed, 17 skipped (Linux-only marks on Windows) in 74.47 s |
> | Side-by-side blocker repro on fa7d6ce72b worktree (B1 -0.5 s & Fable restart-during-run) | Both FAILED OPEN (submissions=2, unsettled={}) |
> | Independent adversarial script (repro_ef14aad96e_audit.py: blockers fixed, real OS socket attribution + UNKNOWN + foreign/unidentified pass changes, legacy migration + boot identity + health routes, Gmail clock-step isolation) | 4/4 PASS |
>
> Non-blocking observation: In hindsight_unsettled.py, conditions() guards hindsight_operations with try/except sqlite3.OperationalError (L221) but calls open_retirements(conn, bank) outside that guard (L241), so calling conditions() on a partially initialized DB lacking hindsight_pending_retirements (created by olo.memory.schema.migrate) raises OperationalError. Not reachable on normally migrated Olo databases.
>
> Verification limitations: Local execution ran in an isolated Windows Python 3.12 virtualenv; Linux-specific paths (SO_BINDTODEVICE, /proc/sys/kernel/random/boot_id, and real Hindsight 1.2.1 check 8) were verified by code inspection plus the committed ef14aad96e Linux stub-probe evidence. No paid model calls, production access, or repository mutations were performed.

## Architectural Neon, on `fa7d6ce72b` (as supplied)

> Verdict: PASS — Candidate fa7d6ce72b1ea483466e49656068d1245413da1b
>
> Scope reviewed: Cumulative implementation from dd9ca4a8d4 to fa7d6ce72b1ea483466e49656068d1245413da1b (and docs-only verification commit cb7b7f9282b3f110e5c97d39c694d04fa79604fc on top) against Fable's A22–A36 (including the consolidated A10, A26, A34, and A35 amendments) and all previously accepted invariants (I1–I15, C1–C20.7, R1–R16, A1–A21, Decisions A & B). Read-only; no code modified, no paid calls, no publication.
>
> All A22–A36 requirements are faithfully implemented with clean separation of concerns, zero clock dependence in purge ordering and refresh settlement, intact executor/Hermes core boundaries, and passing committed-tree build checks. One pre-existing, out-of-scope cancellation clock gap surfaced by Opus (olo/hindsight_service.py:restart_evidence) is architecturally material and flagged below for Fable's ruling and remediation prior to unattended production reliance.
>
> 1. Core Architectural Confirmations
>
> | Area | Result | Verified Implementation Evidence |
> |---|---|---|
> | A22 (cannot_tell neutral wording) | Confirmed. | deciders.py and passes.py accept CHECK strictly for triage's cannot_tell with blank/whitespace statement, record statement_by: "rule", keep work without a statement refused, and reuse validated answers under A16. |
> | Source withholding, standing purge, & upgrade reconciliation (A23–A28) | Confirmed. | rule.py orders purges strictly by audit_events.id (POSITION), ties favouring purge; covers calendar revisions by event ID across calendars within one source (A27), marker equality, unmarked ambiguity, and digest/record comparison. store.py, retrieval.py, and tend.py check purges inside storing transactions so no purged blob ever commits (A24). reconcile.py runs from migrate() and blobs.py fails closed until purge_reconciliation completes (A25). reading.py strips A26 descriptive fields at all six read boundaries without rewriting stored rows (signal_content.py, timeline.py, candidates.py, projection.py, verified_reply.py). A28 one-way upgrade rule documented in SPECIFICATION.md and README.md. |
> | Derived-information withholding & transitive provenance (A29, A31–A35) | Confirmed. | derived.py, provenance.py, and effects.py record what each pass saw in the write transaction, compute transitive withholding once inside the purge's own transaction (code-only, no wording inspection, fail-closed on unrecorded legacy purges), mark affected statements for restatement (work_restatements_owed, showing CHECK), supersede preparing/awaiting_approval proposals (items.py), withhold affected decision reasons via decision_record() (evidence.py), keep owner-typed outcome reasons while withholding proposal text (reading.py), retire purged memory documents (projection.py), and refuse persisting model_answers across a concurrent purge (answers.py). |
> | Preservation of structured commitments & C20 (A30, A35, A10) | Confirmed. | Purges write zero commitment versions, retract/fulfil nothing, trigger no C7 re-derivation, keep metadata/direction/addresses syncing so C20 support & invalidation remain fully active, and leave eligible commitments firing under A6. derived.py, records.py, and chronology.py implement A35 cleanly: current wording follows the latest standing assertion that set terms (no fallback to earlier wording; restored only when a later readable assertion sets wording; repeats leave wording withheld). Under A10's clarification, _release_replays() (effects.py) closes replays owed by a purged signal with a zero-contact (contacts=()), zero-assertion code record (purge:<id>) and order.py skips purged signals for new replays—preventing permanent A6 deadlock while keeping the gap standing. |
> | Participant isolation (A17, A21, A34) | Confirmed. | Transitive fallback in provenance.py links affected counterparty commitments to participant passes and 1-party shared passes (len(served) == 1), never to multi-party shared passes (M2/A34). Private gap passes, participant_evidence, Bcc boundaries, and A21 gap-free Jev requests remain untouched and isolated. |
> | Operation-based refresh settlement (A36) | Confirmed. | refresh.py removes all wall-clock settlement comparisons (refreshed_since deleted from mental_models.py). owe_refresh() clears operations atomically; ModelRequests lists all in-flight and top-100 refreshes before requesting; folded operations count only if still status == "pending" with not retry_count; lost replies adopt only a unique post-list operation for that model (never by creation timestamp); settlement deletes hindsight_refresh_due strictly conditioned on matching operations and zero unsettled mental_model/server operations. |
> | Boundary & build checks | Confirmed. | Zero changes outside olo/, tests/olo/, scripts/olo/, docs/olo/ since X1.1-FINAL; olo/executor/ untouched; check_removed.py and check_wording.py exit 0 with 0 findings (one legitimate technical allowlist entry for PRAGMA table_info column check in olo/hindsight/refresh.py). |
>
> 2. Assessment of Remaining Implementation Choices
>
> Case 174 — running refresh past timeout not joined by a second (refresh.py): Sound. Only lost intents (no server operation found) settle as lost on timeout and trigger a new request. A refresh Hindsight still reports running is reported overdue (waiting) and not joined by a concurrent refresh, preserving Fable's A2 no-overwrite invariant.
>
> Two new operations after a lost reply (refresh.py): Sound. Taking neither and re-requesting after timeout is strictly fail-closed under A36 ("ties: requirement stays owed and is requested again").
>
> Upgrade re-requests any already-owed refresh once (refresh.py): Sound. Pre-A36 builds did not record whether a folded refresh had already started, so resetting owed operations on migration (at most 2 model calls per business) is the only fail-closed migration path.
>
> Other benign clock comparisons flagged by Opus: Consolidation per-window counts (olo/projection.py), diagnostic reporting (olo/hindsight_reconcile.py), and operation timeouts (explicitly permitted by A36) cannot settle a requirement or violate authority.
>
> Minor belt-and-suspenders observation (non-blocking): In refresh.py, if op in self._before.refreshes already covers all active pending/processing ops (unbounded pagination) plus the newest 100 ops; checking (op in self._before.refreshes or known is not None) would additionally guard against a hypothetical server returning an already-completed operation ID older than 100 entries (Hindsight 1.2.1 never folds into completed operations, so this is non-blocking).
>
> 3. Assessment of the Potential Cancellation-Related Authority Gap
>
> Opus identified a real, pre-existing (X2 Stage 1) wall-clock comparison in restart_evidence() (hindsight_service.py), consumed by _unsettled() in hindsight_unsettled.py:
>
> python
>
> before = [e for e in events if e[1] <= at]
>
> if not before or before[-1][2] not in ("started", "restarted"):
>
>     return False
>
> adopted = any(e[0] > before[-1][0] and e[2] == "adopted" for e in events)
>
> return healthy_since_start and started_at > at and not adopted
>
> Why this is a genuine authority / safety gap (unlike the old refresh bug):
>
> On a host whose wall clock steps backward (empirically observed on the development host stepping back ~0.6–1.2 s every ~31 s), if Hindsight restarts at wall clock T, answers healthy, the clock steps back by ~1 s, and a retain, consolidation, or mental-model operation is then cancelled or fails with settled_at = at < T, then started_at > at evaluates True and before matches the previous start event—causing restart_evidence() to falsely report the live process as restarted.
>
> This errs in the unsafe direction: a still-running cancelled/failed retain or cancelled consolidation/refresh can be treated as settled immediately, allowing a changed rendering to be replaced (or a held-open retirement to be finalized, or learned invalidation to be discharged, or a concurrent refresh to start) while the live cancelled operation can still write stale or purged data back into Hindsight.
>
> Line 576 (healthy_at >= started_at) also compares wall-clock strings (though that check errs safely).
>
> Disposition:
>
> Does not block PASS on fa7d6ce72b: This code predates A22–A36, was untouched in dd9ca4a8d4..fa7d6ce72b, and was surfaced transparently by Opus for Fable's ruling.
>
> Recommended action for Fable: Issue a targeted follow-up ruling (analogous to A23/A36) replacing restart_evidence()'s wall-clock comparison with monotonic SQLite ordering—recording the current hindsight_service_events.id (lifecycle generation) when an operation is cancelled/failed and treating it as settled only when a subsequent started/restarted event with strictly greater id has confirmed healthy (with no intervening adopted event). This should be resolved before unattended production operation or X3/X4 reliance on cancellation safety.
>
> 4. Carried Forward (As Documented)
>
> Product owner: Learned-memory retention policy after a purge (before X3; Opus's earlier "close to option B" note is properly marked unverified in SPECIFICATION.md).
>
> Fable: Monotonic replacement for restart_evidence() in hindsight_service.py (above).
>
> Increment 6 / X3 / X4 / Owner restoration: Clock firing in case 178, scheduled purge restatements (work_restatements_owed), A32 executor-journal verification in X4, A33 thread-reply subject handling in X3/X4, model-drafted owner-accepted reason withholding when that surface exists, and owner-authorised restoration lifting purges and re-opening closed replays.

## Technical Neon, on `fa7d6ce72b` (as supplied)

> Verdict
>
> FAIL on candidate fa7d6ce72b1ea483466e49656068d1245413da1b (evidence commit cb7b7f9282b3f110e5c97d39c694d04fa79604fc) — one confirmed, deterministically reproduced pre-existing safety blocker (B1, wall-clock settlement defect in restart_evidence).
>
> Scope split for decision-making:
>
> Cumulative A22–A36 implementation and probe edits (dd9ca4a8d4..fa7d6ce72b): PASS — zero defects found across purge authority, transitive derived withholding, A36 operation-identity refresh settlement, cases 116–180 (respecting documented Increment 6 deferrals), and both probe-script adjustments.
>
> Disclosed cancellation-after-restart clock defect (olo/hindsight_service.py): CONFIRMED REPRODUCED (BLOCKING B1) — fails open (unsafe) under real backward wall-clock steps, clearing unsettled_retains() and unsettled_operations() while a cancelled operation (or worker-failed retain) can still write on the live Hindsight process.
>
> 1. Confirmed Blocking Finding
>
> B1 (Blocking, Pre-existing from X2 Stage 1) — restart_evidence falsely declares cancelled/failed operations settled after a backward wall-clock step
>
> Locations: hindsight_service.py, hindsight_unsettled.py
>
> Root cause: restart_evidence(conn) decides whether a cancelled operation (or worker-failed retain) recorded at timestamp at was stopped by a subsequent restart by comparing wall-clock strings:
>
> python
>
> before = [e for e in events if e[1] <= at]
>
> if not before or before[-1][2] not in ("started", "restarted"):
>
>     return False
>
> adopted = any(e[0] > before[-1][0] and e[2] == "adopted" for e in events)
>
> return healthy_since_start and started_at > at and not adopted
>
> Failure mechanism & blast radius:
>
> Suppose Olo started Hindsight at T0 = 12:00:00 (started) and later restarted it at T1 = 12:05:00 (restarted, new PID 200, healthy at 12:05:01).
>
> Immediately after T1, the host wall clock steps backward by Δ (either the 0.7–1.2 s WSL drift already observed on this machine or a larger NTP step such as 30 s) so an operation submitted and cancelled on live PID 200 is recorded with settled_at = T1 - δ < T1 (where T0 <= T1 - δ < T1).
>
> before selects the older T0 started event, healthy_since_start is True, and started_at > at (T1 > T1 - δ) evaluates to True.
>
> restart_evidence(conn)(at) falsely returns True even though PID 200 has never restarted since the cancellation and the cancelled operation (or failed retain sub-batch) can still write.
>
> unsettled_retains() returns {} and unsettled_operations() returns []. Olo immediately admits changed-rendering replacements (delete → retain), retirement finalization, bank clears, consolidations, and mental-model refreshes while the cancelled operation is still live—violating the X2 Stage 1 async-operation safety invariant (§5 "Unsettled operations").
>
> Wider than "about a second": The vulnerable window is not bounded to ~1 s; it equals the full size of any backward clock step Δ (up to T1 - T0) following any supervisor restart, and applies equally to cancelled retains, worker-failed retains, cancelled consolidations, and cancelled mental-model refreshes.
>
> Independent reproduction (executed on detached fa7d6ce72b):
>
> Setup: hindsight_service_events has started (12:00:00, PID 100) and restarted (12:05:00, PID 200); hindsight_service_state is healthy at 12:05:01.
>
> Inserted op_still_writing (kind='retain', status='cancelled', settled_at='2026-12-20T12:04:59.500000+00:00', -0.5 s WSL step) naming sig:g:m1 and op_mm_still_writing (kind='mental_model', status='cancelled', settled_at='2026-12-20T12:04:30+00:00', -30 s NTP step).
>
> Observed result: restart_evidence(-0.5s) == True, restart_evidence(-30s) == True, unsettled_retains(conn, bank) == {}, unsettled_operations(conn, bank, ("retain",)) == [], unsettled_operations(conn, bank, ("consolidation", "mental_model")) == [].
>
> Note on fix boundary: Recording the current supervisor lifecycle event id (monotonic SQLite rowid) on hindsight_operations and comparing lifecycle IDs rather than wall-clock strings eliminates this clock dependency cleanly, matching A36's record-order design.
>
> 2. Verification of Cumulative Changes (dd9ca4a8d4..fa7d6ce72b)
>
> Evidence Commit & Repository Boundary
>
> fa7d6ce72b..cb7b7f9282 is documentation and evidence only (7 files under docs/olo/x2/: VERIFICATION_A36_fa7d6ce72b.md and 6 stub-probe JSON reports).
>
> All three fa7d6ce72b stub-probe JSONs are stamped with exact SHA fa7d6ce72b1ea483466e49656068d1245413da1b (isolation 15/15, derived 20/20, asynchronous 22/22, 0 credential-pattern hits).
>
> Committed-tree checks on detached fa7d6ce72b: check_removed.py 0 findings, check_wording.py 0 findings, zero files modified outside allowed Olo paths, olo/executor/ untouched, and origin/X2 (a349503707) plus all frozen tags (X0.5, X1-FINAL, X1.1-FINAL, X2-STAGE1-FINAL, main) unchanged.
>
> A22 (cannot_tell neutral statement, cases 116–120) — Verified
>
> Verified in answers.py and effects.py plus independent adversarial execution:
>
> cannot_tell with empty or whitespace statement opens an undetermined item with neutral rule statement "Check whether this message needs a reply." and statement_by='rule'.
>
> work with empty statement is refused and not cached; missing statement key is refused; non-empty cannot_tell statement is preserved with statement_by=None.
>
> Purge Authority Across Ingestion, Upgrades, Concurrent Readers & Transitive Derived Information (A23–A35, A10 clarified, cases 121–170, 177–180) — Verified
>
> Sequence authority & ingestion (rule.py, store.py): Purge vs. activation precedence uses audit_events.id (POSITION), independent of wall-clock ordering. Independently reproduced with a backwards wall-clock step (activate at 10:00:00 after purge at 12:00:00). ingest_batch checks _withheld inside BEGIN IMMEDIATE, refusing purged full-content blobs on re-sync/retry while still allowing post-purge metadata-only signals.
>
> Upgrade reconciliation & concurrent readers (reconcile.py, blobs.py): Verified fail-closed behaviour when a read-only reader opens a pre-migration DB (before purge_reconciliation exists) — blobs.read_bytes() refuses content until migrate() runs reconcile(). Verified per-message atomic deletion, preservation of hashes still referenced by unpurged sources, and idempotent re-runs.
>
> Descriptive-field withholding (A26–A28, reading.py): Independently verified across load_prepared_signal, read_handle, timeline, and gather that subject, summary, title, location, description, notes, attachments[].filename, and calendar_parts[].filename are stripped for purged signals (snippet is already stripped at ingestion in gmail_full.py and never stored by gmail.py), while a later unpurged message on the same thread retains its own subject.
>
> Transitive derived withholding & A10 closure (A29–A35, A10, provenance.py, derived.py, effects.py):
>
> A35: Purged commitment wording returns WITHHELD_COMMITMENT with no fallback to earlier versions, while preserving due_at and status.
>
> A34 (one-party correction): Independently verified that an unpurged 1-party gmail_sales item whose shared pass was shown Alice's purged commitment has its statement withheld to CHECK, whereas an unpurged 2-party gmail_sales item (whose shared pass cannot see single-party commitments) remains readable.
>
> A32 & Case 180: Superseded proposal versions fail usable(); an owner handoff preserves owner_reason while withholding the purged-origin proposal.
>
> A10 clarified (cases 177–178): Purged-source replay closure settles alice (contacts=[]), making an existing due commitment eligible in due_commitments() (clock firing itself remains deferred to Increment 6, as documented).
>
> A36 Operation-Identity Refresh Settlement (cases 171–176) — Verified
>
> Audited refresh.py in full and independently executed:
>
> Case 171 (clock step back): Refresh settles solely by recorded operation identity (status == 'completed'), ignoring wall-clock timestamps (last_refreshed_at < requested_at).
>
> Case 172 (stale completion): owe_refresh() clears operations=NULL, requested_at=NULL atomically; a prior operation completing afterwards cannot settle the new requirement (test_x2_a36.py 49/49 pass).
>
> Case 173 (folded requests): Pre-request _listed() snapshot rejects an already-running folded operation (status='processing' → None, re-requested later) and accepts only a pre-existing operation that is still waiting to start (status == 'pending' and not retry_count).
>
> Case 174 (lost replies): Lost replies record listed_before operation IDs inside the intent detail and match only an unambiguous single new operation ID for that model; two ambiguous new operations are not adopted and settle lost after timeout.
>
> Probe-Script Changes (926631f073..fa7d6ce72b) — Guarantees Preserved
>
> Audited git diff 926631f073..fa7d6ce72b across hindsight_async_probe.py and hindsight_derived_probe.py, plus the archived 926631f073 check 9b failure JSON:
>
> 926631f073 check 9b failed strictly because stage(BIZ, timeout=0) ran <1 s after submission while WSL's clock stepped backward (now_dt() - submitted_at < 0). Passing clock=ahead (now_dt() + 30s) to the four overdue-check calls simulates time past the timeout without weakening any assertion.
>
> Check 6d (s6_after) is strengthened: passing clock=ahead on the requesting run deterministically forces last_refreshed_at < requested_at on every execution (written_before_requested_by_the_clock == True).
>
> 3. Executed Evidence
>
> | Check (on detached scratch checkout of fa7d6ce72b) | Result |
> |---|---|
> | Targeted pytest across 15 suites (test_x2_a22, test_x2_purge_order, test_x2_a23_a24, test_x2_a25, test_x2_a26, test_x2_a29, test_x2_a36, test_business_bank_stage, test_x1_remediation, test_x2_boundary, test_x2_waits, test_x2_gap_isolation, test_x2_neon_remediation, test_x2_a20_a21, test_build_checks) | 510 passed, 0 failed (182.85 s) |
> | Committed-tree checks (check_removed.py, check_wording.py, core-diff path boundary) | 0 findings, clean |
> | Independent adversarial repro script (repro_fa7d6ce72b_audit.py) — Checks 1–4 (A22, A23–A28 purge authority/clock step/upgrade/fail-closed reader/descriptive fields, A29–A35 & A10 transitive withholding/replay closure, A36 clock step/folded ops/lost-reply ambiguity) | 4/4 PASS |
> | Independent adversarial repro script — Check 5 (restart_evidence cancellation-after-restart backward clock step, -0.5 s WSL and -30 s NTP) | REPRODUCED (B1): restart_evidence == True, unsettled_retains == {}, unsettled_operations == [] |
>
> 4. Verification Limitations
>
> Tests and adversarial reproductions ran in an isolated Windows Python 3.12 virtualenv against a detached scratch clone of fa7d6ce72b; no live Hindsight 1.2.1 server was run on Windows (real-server stub evidence comes from inspecting the cb7b7f9282 JSON outputs and probe scripts directly).
>
> No paid model calls were executed, no production systems were accessed, and the source repository at [local checkout path redacted] was not modified.
>
> Actual clock firing (including the firing half of case 178) and prose restatement remain deferred to Increment 6, as documented in the specification.

## Neon, on `dd9ca4a8d4` (as supplied; the review was not labelled)

> Verdict: PASS — Candidate `dd9ca4a8d43947d46df733b0d7bbf6331902060c`
>
> Scope reviewed: Cumulative remediation from `57da28c2b0` to `dd9ca4a8d43947d46df733b0d7bbf6331902060c` (including `66fac185a5`, `cd6a54b4dc`, and docs-only verification records `2b4492f662` and `0432e6a51e`) against A1–A21, `docs/olo/SPECIFICATION.md`, and all accepted foundation invariants. Read-only; no code modified, no paid calls, no publication.
>
> Every blocking and non-blocking finding from the `57da28c2b0` review (B1, purge provenance, NB1–NB4, N1) plus Fable's A20 and A21 rulings are cleanly resolved without architectural drift.
>
> 1. Verification Summary
>
> 1. Full authoritative-context coverage under A16 / W5 (B1 resolved):
>    * `_restriction()` (candidates.py) now renders the entire timeless `Context` (`now=""`, `dataclasses.astuple(seen)`) paired with `_read_from()` (candidates.py), which captures each earlier thread message's live `olo.canonical.basis` (representation, record ID, content digest, participants, identity).
>    * Both `AnswerBook` (`Asked.digest`) and W5 (`_still()`) now cover the full timeless context sent to every pass: the signal, every earlier thread message's text/recipients and underlying representation basis, `BusinessFacts` (business name + unscoped owner-stated facts), timeless `CounterpartyFacts` (name, org, interaction timestamps, scoped owner-stated facts, open commitments, held records), candidates, linked unowned records, and per-participant gaps `(ref, words, at)`.
>    * `_selection()` (passes.py) now uses `with_candidates(conn, g.chooser, shown, now)` (candidates.py) built from the snapshot gathered with the passes (`Gathering.chooser`), eliminating any TOCTOU mismatch between selection's model request and its A16 basis / W5 check.
>    * SPECIFICATION.md restores full A16/W5 wording accurately.
> 2. Explicit purge provenance and waits hardening (Choice 9, NB1, NB2, N1 resolved):
>    * `purged()` (missing.py) requires both a missing blob on a stored `email.content` record and an append-only `audit_events` entry (`action='content.purged'`, `json_extract(detail, '$.source') == source`, verified against both store.py and cli.py) recorded at or after the signal's `ingested_at`. A blob lost without a matching purge audit record is treated as lost, retried, and escalated normally.
>    * `escalated()` (waits/health.py) now keys `ended` per wait (`Missing(source, canonical, missing, subject)`), preventing a `PURGED` content gap from leaking into operator escalation when a neighbour wait (`PROMISEE`) on the same signal ends unresolved (NB1).
>    * `involved()` (missing.py) for `PROMISEE` now matches `addressees()` (`visible or (blind if len(blind) == 1 else frozenset())`), covering sole-Bcc `Kind.PARTIES` messages (NB2).
>    * `approve_policy()`, `declare_lost()`, and `declare_restored()` (policy.py, records.py) now enforce `checked_instant(now)` (N1).
> 3. Private gap isolation in requests and evidence (A12, A13, A17, A21, NB4 resolved):
>    * A21: `questions.state(context)` (questions.py) and `ModelJudge._jev()` / `ModelJudge.participant()` (deciders.py, deciders.py) never pass gap facts to Jev. Gap facts reach only the gapped participant's own triage request (`PARTICIPANT_GAP`) and commitment-matching pass (`MatchRequest.gaps`).
>    * NB4: `common()` (evidence.py) omits `TriageEvidence` from shared `decision_evidence` whenever triage judged no candidate (`not any(c.by == "triage" for c in ev.same_matter())`). Combined with A21, a gapped party's Jev request, Jev probabilities, and shared decision record are byte-for-byte identical with and without the gap.
>    * A13 intact: Jev still never settles `work` on a participant pass, triage still runs whenever `request.gaps` is non-empty, and dismissal still requires every gapped participant's own explicit triage `"no_work"` with a reason.
> 4. Preservation of C20 and A20 (NB3 resolved):
>    * `supports()`, `unsettled_counterparties()`, `due_by_rule()`, `settle_by_rule()`, and `recall_counterparty()` are untouched and remain completely independent of activation approval, discovery, models, and budgets.
>    * `_invalidations_withheld()` and `_late()` (business_commitments.py) conservatively cover C20 withholdings with or without replays. `DueCommitment.late` is strictly attribution-only (never read by `due_commitments()` eligibility or W8 identity), no withholding start is persisted in any derived record or shown in model context, and SPECIFICATION.md records A20's upper-bound semantics and Increment 6 firing-record precedence accurately.
> 5. Boundary and build-check integrity:
>    * Zero changes outside `olo/`, `tests/olo/`, `scripts/olo/`, and `docs/olo/` since `X1.1-FINAL`; `olo/executor/` untouched.
>    * Committed-tree `check_removed.py` and `check_wording.py` exit 0 with 0 findings.
>
> 2. Assessment of Remaining Conservative Jev-Cache Invalidation Choice
>
> Keying a participant pass's saved Jev answer on the pass's whole `Asked` basis (which includes `gaps`) is architecturally sound and acceptable:
>
> * Strictly fail-safe under A16: A16 prohibits reusing an answer when the basis changed (stale hit); a conservative cache miss when a gap appears or resolves costs at most one extra Jev call on an identical gap-free `questions.state(context)` and can never return stale output.
> * No A17 / A21 leakage: The Jev request sent on that call still carries zero gap facts (`questions.state(context)`), and its probabilities remain uninfluenced by the gap.
> * Proportionate simplicity: Avoiding a second per-pass `Asked` key inside `ParticipantRequest` / `AnswerBook` keeps the answer-reuse mechanism uniform and simple without compromising any invariant.
>
> 3. Carried Forward (As Documented, Non-Blocking)
>
> * Increment 6: Actual clock firing (cases 74–79, case 90 firing portion, case 111 by firing, and firing-record precedence over `DueCommitment.late` under A20); scheduled `olo.waits.tend`, `settle_owed`, and `settle_by_rule`; owner CLI commands for boundaries, retry policies, and source loss/restore.
> * Live / evaluation: Live model verification and labelled evaluation of `olo-promise-match/2` and `olo-triage-participant-gap/1` (plus measuring extra calls from interaction-timestamp changes in `_restriction` as noted by Fable).
> * X3 / X4: Insufficient-context no-speculative-action enforcement in preparation and execution.
