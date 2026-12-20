# X2 Stage 2, increment 4: acceptance record

**The product owner accepted X2 Stage 2, increment 4 (commitment writing) on 2026-12-20 (UTC), on Fable's final disposition.**

- **Accepted implementation, frozen:** `89ef80efcb1259e6deecba53041c0400703270a4`. Any later change to it is a new candidate. No tag was made.
- **Evidence head:** `eddcb422c018ff7c1269a594d0f8fb58c72451bd`, which adds two files under `docs/olo/x2/` to the accepted implementation and nothing else.
- **This record:** documentation only, on `eddcb422c0`. It also amends the specification (sections 6 and 11). It needs no further Neon review (Fable).
- **Independent verification:** three final Neon verdicts, all **PASS**: the architectural and the technical on `62ad1981aa`, and the technical on `89ef80efcb`. All three are reproduced in full at the end.
- **Fable's disposition:** architecturally accepted with no code change required, and no architectural issue unresolved.
- **Full Linux suite on the accepted implementation:** 3,156 passed, 0 failed, 2 skipped.
- **Integration is verified; the model's judgement is not measured** (next section).
- **One correction to the disposition:** the Jev pin is not open. It is `jev-1.16.0`, decided on 2026-12-18.
- **One requirement recorded in the specification:** each outcome must record the generative model's build, when the provider reports one. It is not built yet.
- **Publication:** not part of this acceptance. It awaits the product owner's authorisation.

## Verified integration is not measured quality

| | Established | Not established |
|---|---|---|
| **Live integration** | The real provider accepts Olo's extraction and matching requests. Olo reads, checks, records and accounts for the answers, and refuses the ones it cannot use | That no other incompatible answer form exists. L1 was found only by going live |
| **Intelligence quality** | Nothing. The live conversations were short, synthetic and mostly run once | How often the model misses, invents, misassigns or wrongly fulfils promises on real mail. This needs the labelled evaluation |

The live counts (144 of 144 integration checks, 82 of 84 expected answers) must not be quoted as an accuracy rate (Fable).

## Review history

| Candidate | Technical Neon | Architectural Neon | Record |
|---|---|---|---|
| `5155abecda` | FAIL: B1 a commitment could stay kept after its promise lost its source; B2 a party who left a message did not hold back later ones; B3 a visible party's blind-copied address reached the shared request. Notes N1, N2 | **PASS** | `VERIFICATION_COMMITMENTS_5155abecda.md`; defects in `VERIFICATION_COMMITMENTS_9980fd3485.md` |
| `9980fd3485` | FAIL: F1, commitments stayed visible between a change of direction and its correction, which waited for a model | Not supplied for this record | `VERIFICATION_COMMITMENTS_9980fd3485.md`; defect in `VERIFICATION_COMMITMENTS_62ad1981aa.md` |
| `62ad1981aa` (documentation head `27470bc5e7`) | **PASS** | **PASS** | `VERIFICATION_COMMITMENTS_62ad1981aa.md`; this record |
| `89ef80efcb` (evidence head `eddcb422c0`) | **PASS** | Not needed: the L1 correction changes no ruling (Fable) | `VERIFICATION_L1_89ef80efcb.md`; this record |

Between the last two candidates, live verification of `62ad1981aa` (`238a7545ea`) found L1: the model answered `["cannot_tell"]`, a list, where Olo accepted only the word. The only code after `62ad1981aa` is its correction, in two implementation files and one test file.

## Evidence for acceptance

| Evidence | Result | Where |
|---|---|---|
| Full Olo Linux suite on `89ef80efcb1259e6deecba53041c0400703270a4`, fresh checkout, 6 workers | 164 files: 3,156 passed, 0 failed, 2 skipped (399.4 s); log SHA-256 `827ba8c0129c7a794a30234ebb645b69249ac7176eea4ad73a1c0dfb6aadb180` | `VERIFICATION_L1_89ef80efcb.md`; run log not committed |
| Fable's cases 1–67 | Each mapped to a test | The three `VERIFICATION_COMMITMENTS_` records |
| F1's three windows | Reproduced on `9980fd3485` and closed on `62ad1981aa` | `VERIFICATION_COMMITMENTS_62ad1981aa.md` |
| Hindsight 1.2.1 with the stub model: isolation, derived-memory and asynchronous probes | No failure. Run on `62ad1981aa`, and not again on `89ef80efcb`: the L1 correction touches nothing they exercise | `VERIFICATION_COMMITMENTS_62ad1981aa.md` |
| Live verification on `62ad1981aa`, synthetic data | Extraction, matching, fulfilment, withdrawal, late arrival and isolation worked through the real provider; L1 found. 42 HTTP attempts, about $0.005 | `LIVE_COMMITMENTS_62ad1981aa.md`, `live_commitments_62ad1981aa.json` |
| Targeted live verification on `89ef80efcb`, synthetic data | L1's message written at the first attempt in 4 of 4 runs, and the later message with it. 24 HTTP attempts, about $0.002. The model sent the bare word each time, so reading the list rests on the tests and on the eight real replies replayed | `VERIFICATION_L1_89ef80efcb.md`, `live_commitments_l1_89ef80efcb.json` |
| Technical Neon's own runs, on Windows, with no paid call | 377 passed on `62ad1981aa`; 221 passed, 1 skipped on `89ef80efcb` (the POSIX key-file test, which the Linux suite runs); adversarial scripts for C20 and for L1 | Technical verdicts, below |
| Committed-tree build checks on `89ef80efcb` | Untracked files 0; `check_removed` 0 findings; `check_wording` 0 findings; `test_build_checks.py` 35 passed | `VERIFICATION_L1_89ef80efcb.md` |
| `scripts/check --commit 89ef80efcb` | Exit 1: the same seven failing checks as `62ad1981aa`, with the same code-health counts (242 blocking and 7 advisory against `main`) | Same record |
| Hermes core boundary | No Hermes core change; `olo/executor/` unchanged | Same record; both verdicts on `62ad1981aa` |

## Correction to the disposition

Fable's disposition lists the Jev pin (`jev-1.14.0` or `jev-1.16.0`) among the decisions still open. **It is decided.** The product owner adopted `jev-1.16.0` on 2026-12-18, at increment 3's acceptance, before any calibration material is run (`ACCEPTANCE_X2_STAGE2_INC3.md`, Jev pin).

- The specification already names `jev-1.16.0` as the governing pin (section 6, Jev) and records the decision (section 11, Outstanding decisions). Neither needed a change.
- Calibration material is run on `jev-1.16.0`, and the first threshold set names it.
- The disposition is reproduced below as supplied, with this correction marked where the line occurs.

## Required: record the generative model's build

**Each commitment outcome must record the build the provider reports for the model that answered, beside the model's name.** Otherwise a labelled-evaluation result cannot be tied to the build it measured (Fable).

- **Why:** `deepseek-flash` is a name, not a build. The provider can change what it serves under that name without notice.
- **What the provider reports today:** every live reply carried a `system_fingerprint` (`73542ed2c8053d571c85d712aa4ac397`), and the provider's model list showed build 1214.
- **The gap:** the accepted code keeps the model's name and the prompt version, and drops the fingerprint. `Completion` in `olo/models/generative.py` has no field for it.
- **Needed:** before the labelled evaluation is run, since outcomes written earlier cannot be given a build afterwards.
- **Where it is recorded:** the specification, section 6 (The commitment writer) and section 11.

Fable names outcomes. Triage's decision record has the same gap, and triage's quality is also to be measured on labelled material. That was reported here at acceptance, not decided.

**Decided by the product owner on 2026-12-20, after publication of this record:** the requirement covers triage decisions as well as commitment outcomes, both before the labelled evaluation. Both require reproducible model provenance.

## Implementation choices accepted

Fable accepts each:

1. **L1:** a list holding only "cannot tell" is read as the word. C2 already fixes what it means, and every mixed form is still refused.
2. **An outcome is recorded even when no writer was called for,** so that a late promise can replay the message that kept it.
3. **A retraction may name an unsupported message** as its source: the one exemption from C20.6.
4. **The invalidation also settles the replays its signal owes** the same counterparties.
5. **Everything learned about an unsettled counterparty is withheld from recall,** not only what cites a commitment. This is stricter than C20.2.
6. **A record with unsettled identity removes no one from a message.**
7. **A day is due by its end** in the business's time zone.
8. **Matching is skipped when there is nothing to compare.**
9. **Discovery's stale check also covers the commitments shown.**

The earlier reading "standing changes with the outcome, not before it" is superseded by C20.1.

## Obligations

### New obligations

None is a defect in this increment (Fable).

1. **Model build:** as above, in triage decisions and in commitment outcomes.
2. **A retracted promise found again has a new commitment ID.** The clock takes due signals from current commitments only, so nothing follows a retracted one.
3. **No production path may record a commitment without the writer.** Such a record has no assertions, so C20 cannot protect it.

### Outstanding integration obligations

**Scheduled worker run**

- Call `settle_by_rule` on every run, whether or not discovery, a model or a budget is available (C20.4).
- Call `settle_owed` after discovery's decisions.
- Set `thinking` explicitly in the worker's generative configuration, or give an output limit that covers reasoning.
- Leave a signal undecided and retried when the budget refuses an attempt.
- Report how often Jev was unavailable.
- From increments 2 and 3: schedule by `decision_owed`; retry waiting, undecided and stale signals; restate blocked items; end every wait for content.

**Clock**

- Fire one due signal per commitment and due time, from `due_commitments`, never for an unsettled or retracted one (W8, C19.3).

**X3 preparation**

- Withhold unsettled commitments from preparation contexts, including the counterparty timeline.
- Carried forward: recipients (M6); sessions and transcripts (E5); preparation reads (E2, E7); no preparation while a decision is owed; proposals keyed by item and version.

**Evaluation and calibration**

- Labelled evaluation of extraction and matching: missed, invented and misassigned promises, and false fulfilments.
- Same-matter and triage quality on labelled material.
- Jev calibration, on `jev-1.16.0`, and an approved threshold set. Jev's dismissal stays disabled until then.

**Health and operator**

- Surface for a person: owed outcomes, unsettled counterparties, promisees not recorded, and the oldest blocked message.
- The operator's single view of an undetermined item (K3) and of merged handoff reasons.

**Minor hardening, unchanged from increment 3**

- Zero-token usage on an HTTP 200 reply.
- Token counts of 2^63 or more.
- A judge double that omits a same-matter conclusion.

### Also preserved

Earlier acceptances record these too. The disposition does not repeat them, and nothing has closed them:

- **From increment 3:** Olo's ledger bounds only Olo's spend on a generative account it shares with Hindsight's model. The owner may want a provider-side limit before scheduled runs.
- **From increment 2** (`ACCEPTANCE_X2_STAGE2_INC2.md`, Obligations):
  - handoff of a withheld signal that still needs a response (M5), and Bcc isolation in handoffs (X3);
  - timelines and memory follow the version read rule (E6);
  - the promise check on an upgrade, and failed identity settlements counted as undecided (scheduled run);
  - one judgement time for every caller of `apply()`.

## Decisions still open

| Decision | Owner | Needed |
|---|---|---|
| Whether a late or backfilled promise already past due may open work | Product owner | Before discovery runs on a real mailbox |
| How a wait for content that never arrives ends. Until it does, C18 holds back commitment writing for that message's participants | Product owner | With the decision above |
| Jev's billing terms | Product owner | Before X2 relies on cost |
| Authorisation for the worker to use the generative key | Product owner | Before the worker's generative client runs |
| Where the worker's Jev key lives (from increment 3; not in the disposition's list) | Product owner | Before the worker's Jev client runs |
| The provider-record shape (I10) | Architect | X3 |
| Who supplies the calibration material and the held-out evaluation material | Unassigned | Before X2 acceptance |

**Closed:** how a commitment made to several participants is recorded (C1), and the Jev pin (`jev-1.16.0`, above).

## Source of the texts below

All four were supplied by the product owner. The first two Neon verdicts came with the live-verification mandate. The L1 verdict is taken from the product owner's request to Fable for this disposition. The wording is unchanged. Only the layout is adapted: headings are bold, tabulated text is set as tables, and one correction is marked in brackets.

## Fable's final disposition (as supplied)

> **Final disposition: X2 Stage 2, Increment 4 at `89ef80efcb`**
>
> **Architecturally accepted, with no code change required.** The implementation aligns with C1–C20, no architectural issue is unresolved, and Technical Neon's PASS on the L1 correction stands.
>
> I read the four verification records, the live record and the declared choices. I ran no tests and repeated no audit.
>
> **What the acceptance rests on**
>
> - **Rulings:** every case I required (1–67) is mapped to a test in the records, and F1's three windows were reproduced on `9980fd3485` and closed.
> - **Reviews:** both Neons passed `62ad1981aa`. The only code after it is the L1 correction, in two implementation files and one test file, which Technical Neon re-verified. It changes no ruling, so it needs no second architectural review.
> - **Full Linux suite on the candidate:** 3,156 passed, 0 failed, 2 skipped.
> - **Evidence head:** `eddcb422c0` adds two files under `docs/olo/x2/` and nothing else.
>
> **Verified integration is not measured quality**
>
> | | Established | Not established |
> |---|---|---|
> | **Live integration** | The real provider accepts Olo's extraction and matching requests. Olo reads, checks, records and accounts for the answers, and refuses the ones it cannot use. | That no other incompatible answer form exists. L1 was found only by going live. |
> | **Intelligence quality** | Nothing. The live conversations were short, synthetic and mostly run once. | How often the model misses, invents, misassigns or wrongly fulfils promises on real mail. This needs the labelled evaluation. |
>
> The live counts (144 of 144 integration checks, 82 of 84 expected answers) must not be quoted as an accuracy rate.
>
> **Implementation choices I accept**
>
> - **L1:** a list holding only "cannot tell" is read as the word. C2 already fixes what it means, and every mixed form is still refused.
> - **An outcome is recorded even when no writer was called for,** so that a late promise can replay the message that kept it.
> - **A retraction may name an unsupported message** as its source. It is the one exemption from C20.6, since a retraction has no supported source to name.
> - **The invalidation also settles the replays its signal owes** the same counterparties.
> - **Everything learned about an unsettled counterparty is withheld from recall,** not only what cites a commitment. This is stricter than C20.2 and right, because Hindsight's citations do not prove what a text drew on.
> - **A record with unsettled identity removes no one from a message.** Reading it as "addressed to no one" would retract sound commitments.
> - **A day is due by its end** in the business's time zone.
> - **Matching is skipped when there is nothing to compare.**
> - **Discovery's stale check also covers the commitments shown.**
>
> The earlier reading "standing changes with the outcome, not before it" is superseded by C20.1.
>
> **No unresolved architectural issue**
>
> Three points are worth recording as obligations; none is a defect in this increment.
>
> 1. **The generative model name is not pinned to a build.** The provider can change what `deepseek-flash` serves. Each outcome should record the build the provider reports, so that a labelled-evaluation result can be tied to the build it measured.
> 2. **A retracted promise found again has a new commitment ID.** The clock must take due signals from current commitments only, so nothing follows a retracted one.
> 3. **No production path may record a commitment without the writer.** Such a record has no assertions, so C20 cannot protect it.
>
> **Outstanding integration obligations**
>
> **Scheduled worker run**
>
> - Call `settle_by_rule` on every run, whether or not discovery, a model or a budget is available (C20.4).
> - Call `settle_owed` after discovery's decisions.
> - Set `thinking` explicitly in the worker's generative configuration, or give an output limit that covers reasoning.
> - Leave a signal undecided and retried when the budget refuses an attempt.
> - Report how often Jev was unavailable.
> - Carry forward from Increments 2 and 3:
>   - schedule by `decision_owed`;
>   - retry waiting, undecided and stale signals;
>   - restate blocked items;
>   - end every wait for content.
>
> **Clock**
>
> - Fire one due signal per commitment and due time, from `due_commitments`, never for an unsettled or retracted one (W8, C19.3).
>
> **X3 preparation**
>
> - Withhold unsettled commitments from preparation contexts, including the counterparty timeline.
> - Carry forward:
>   - recipients (M6);
>   - sessions and transcripts (E5);
>   - preparation reads (E2, E7);
>   - no preparation while a decision is owed;
>   - proposals keyed by item and version.
>
> **Evaluation and calibration**
>
> - Labelled evaluation of extraction and matching: missed, invented and misassigned promises, and false fulfilments.
> - Same-matter and triage quality on labelled material.
> - Jev calibration and an approved threshold set. Jev's dismissal stays disabled until then.
>
> **Health and operator**
>
> - Surface the following for a person:
>   - owed outcomes;
>   - unsettled counterparties;
>   - promisees not recorded;
>   - the oldest blocked message.
> - The operator's single view of an undetermined item (K3) and of merged handoff reasons.
>
> **Minor hardening, unchanged from Increment 3**
>
> - Zero-token usage on an HTTP 200 reply.
> - Token counts of 2^63 or more.
> - A judge double that omits a same-matter conclusion.
>
> **Decisions still open**
>
> - **Product owner:**
>   - Whether a late or backfilled promise already past due may open work.
>   - How a wait for content that never arrives ends. Until it does, C18 holds back commitment writing for that message's participants.
>   - Jev's billing terms.
>   - Authorisation for the worker to use the generative key.
> - **Architect, with the product owner:** the Jev pin (`jev-1.14.0` or `jev-1.16.0`), before calibration material is run. **[Corrected at acceptance: already decided. The product owner adopted `jev-1.16.0` on 2026-12-18. See "Correction to the disposition".]**
> - **Architect:** the provider-record shape (I10, X3).
> - **Unassigned:** who supplies the calibration and held-out material.
>
> The decision on how a commitment to several participants is recorded is closed by C1.
>
> **Acceptance**
>
> Record acceptance in a docs-only commit that:
> - names `89ef80efcb` as the accepted code and `eddcb422c0` as the evidence;
> - includes both Neon verdicts on `62ad1981aa` and Technical Neon's L1 verdict;
> - states the full-suite result;
> - lists the obligations above;
> - keeps the integration and quality distinction in the table's terms.
>
> That commit needs no further Neon review.

## Architectural Neon, on `62ad1981aa` (as supplied)

> Independent Architectural Alignment Review — X2 Commitment Writing (C20 / F1 Remediation)
>
> Verdict: PASS against candidate 62ad1981aad80d5850d7fe686a89ca2e1d0696ad (with docs-only verification record and stub-probe evidence 27470bc5e782be17a263e74aed03cf1094d688cf on top).
>
> C20.1–C20.7 are faithfully implemented, all three F1 windows are closed, pending identity settlement cannot bypass R12 direction protections, and all authority, isolation, and scope boundaries hold cleanly.
>
> 1. Compliance with C20.1–C20.7 & Authority Rules
>
> Current-fact support & immediate withholding (C20.1, C20.2):
>
> supports evaluates canonical.direction(conn, source, canonical)[0] == "sent" and contact_id in audience.addressees(conn, source, canonical) directly from stored canonical records at read time.
>
> unsettled_counterparties unions counterparties owed a replay with any counterparty having an unsupported standing assertion (standing_signals + not supports(...)). The moment a disagreeing record is stored, that counterparty's commitments are withheld from the clock (due_commitments), discovery contexts while preserving M7 (candidates._open_commitments), projection (documents.counterparty_documents), and both direct and learned recall (recall.recall_counterparty), and are surfaced in health.py.
>
> Code-only invalidation, independence & outcome identity (C20.3–C20.5, C20.7):
>
> order.due_by_rule detects unsupported standing assertions and unsupported owed replays without waiting for discovery decisions or C14 ordering (effects.ready passes owed.by_rule through immediately).
>
> stage.settle_by_rule runs all due invalidations and unsupported replays in message-time order with no PromiseWriter, no model call, and no budget, and opens every pass of settle_owed.
>
> Due.cause keys invalidations as invalidation:\<direction>:\<kind>:\<addressees-and-opaque-refs> (_facts), guaranteeing idempotence on identical facts and distinct append-only outcomes when facts change.
>
> Per-counterparty departures (C20.7) cover only the departed party (contacts = standing | replay_contacts), leaving other parties' assertions and versions untouched.
>
> Nothing rests on unsupported assertions (C20.6):
>
> chronology.chronicles filters out all unsupported assertions from other signals via supports(...) (keeping only the currently executing signal of so take_back detects through() changes and queues C19 replays cleanly).
>
> Both check_support (all assertions) and append_version (all non-retraction versions) enforce _supported_source, refusing any positive state or assertion from an unsupported signal.
>
> 2. Pending Identity Cannot Bypass R12 Direction Protections
>
> Verified across every path:
>
> canonical.direction reads signals.kind (email.received vs email.sent) and email.content's payload directly from signals, independent of signal_resolution.identity_status.
>
> Consequently, the instant a disagreeing second record is stored—even while its identity is pending or failed—direction() returns ("received", True), so supports immediately returns False regardless of audience.addressees.
>
> Immediate withholding (unsettled_counterparties), code-only invalidation (settle_by_rule / gather with by_rule=True, which does not require signal_audience or Basis), and write refusal (_supported_source) all activate immediately without waiting for identity settlement.
>
> Conversely, an agreeing email.sent second record with pending identity keeps direction == "sent" and retains already-settled participants in addressees(), avoiding false retractions while also fixing the two unsettled-identity edge cases in later_signals and not_required.
>
> 3. Assessment of Opus's Five Declared Choices
>
> | # | Choice | Assessment |
> |---|---|---|
> | 1 | Retractions exempt from _supported_source refusal (business_commitments.py) | Aligned. Cleanly separates causal retraction provenance (recording which invalidated message terminated a commitment with zero standing support) from valid promise support (all open, fulfilled, withdrawn versions and every commitment_assertions row still strictly require _supported_source; creating a new commitment as retracted remains refused; timeline._commitment_original preserves C9 confidentiality). |
> | 2 | Invalidation settles owed replays for the same signal and counterparties in one outcome (order.py) | Aligned. Settles both invalidation and unsupported replays atomically in one rule-only outcome; unsupported replays with no standing assertions settle cleanly under Due(REPLAY, by_rule=True) without triggering cascades. |
> | 3 | Withholding all learned memory for an unsettled counterparty (recall.py) | Aligned. Required by SPECIFICATION.md §5 Rules: Hindsight citations are non-exhaustive, so learned-memory validity must fail closed at the counterparty scope. |
> | 4 | Unsettled identity on a second record takes no one off addressees (audience.py) | Aligned. Prevents false retractions on agreeing records while R12 direction() still downgrades disagreeing records immediately (verified in §2 above). |
> | 5 | Direct commitments (record_commitment) outside C20 | Aligned. Consistent with single-writer separation (outcome_id is not None guard); no production code calls record_commitment. |
>
> 4. Specification & Hard Boundaries
>
> Specification fidelity (SPECIFICATION.md): Accurately incorporates C20.1–C20.7, scope-level recall withholding, Fable's repeat confirmation, the settle_by_rule scheduling obligation, and X3's timeline withholding carry-forward.
>
> Hard boundaries: Zero changes outside allowed Olo paths since X1.1-FINAL; zero changes to olo/executor/; check_removed.py and check_wording.py exit 0 with 0 findings; scheduling, clock execution, preparation, and real-mailbox processing remain properly deferred.

## Technical Neon, on `62ad1981aa` (as supplied)

> Verdict: PASS
>
> Audited code candidate: 62ad1981aad80d5850d7fe686a89ca2e1d0696ad
>
> Verification-docs head: 27470bc5e782be17a263e74aed03cf1094d688cf (confirmed docs/evidence-only: 4 files under docs/olo/x2/)
>
> Previous candidate: 9980fd3485507b0ef92631c51d461a623baba88d (accepted baseline 58f5ae3087b9a03ed2e56b851144859ff2b85fe2)
>
> Boundary checks: Clean — check_removed.py (0 findings), check_wording.py (0 findings), zero Hermes core changes since c24a7c713c, olo/executor/ untouched, all frozen refs and origin/X2 (58f5ae3087) unchanged.
>
> All three windows of F1, C20.1–C20.7, continuous withholding through actual recall_counterparty(), and both pending/failed-identity corrections are independently verified resolved on 62ad1981aa. No blocking defects remain.
>
> 1. F1 Three-Window Closure & C20.1–C20.7 Verification
>
> | Requirement | On 9980fd3485 | Verified on 62ad1981aa | Code Reference |
> |---|---|---|---|
> | F1 Window A (disagreeing record stored, nothing else run) / C20.1–C20.2 | due_commitments fired, discovery showed C, counterparty_documents emitted bc:\<C>, unsettled_counterparties empty, settle_owed did nothing while decision_owed was "direction changed". | Closed. Storing the disagreeing record immediately puts Alice in unsettled_counterparties() (Bob untouched); due_commitments() excludes Alice, gather_discovery() hides open_commitments while keeping open_work=True (M7), counterparty_documents() omits bc:\<C>, health reports counterparties_unsettled=1, invalidations_owed=1. | audience.py, business_commitments.py, business_commitments.py, health.py |
> | Model-independent invalidation & continuous withholding (F1 Window B / C20.3–C20.5) | Retraction blocked behind discovery's model call; commitments visible after re-decision before corrective outcome. | Closed. settle_by_rule() runs with no writer, no discovery decision (owed == "direction changed"), and no model/budget, retracting C_A and atomically queueing replays for later signals (m2, m1o). Re-running settle_by_rule() on identical facts returns [] (idempotent); changed facts (e.g., C9 Alice departure then R12 downgrade) produce distinct invalidation:\<facts> keys using opaque promisee_* references (no raw email, no UNIQUE collision). Alice stays continuously unsettled with zero gap until the final replay settles. | order.py, stage.py, effects.py |
> | F1 Window C & C20.6 (nothing rests on unsupported assertion) | Earlier m0 re-deriving while later m1 was downgraded wrote a fulfilled version citing counterparty-authored m1. | Closed. chronicles() excludes unsupported assertions from other signals at read time; m0 re-deriving while m1 is downgraded writes open citing m0 (never m1). Both append_version() (except terminal RETRACTED) and write_assertion() raise CommitmentRefused for an unsupported source. A replay owed by a downgraded signal settles via settle_by_rule() with zero model calls. | chronology.py, business_commitments.py, records.py |
> | C20.7 (C9 partial departure) | Handled only via settled decision / audience: path. | Verified. Removing Alice from a message to Alice & Bob immediately marks Alice unsettled (Bob remains settled); settle_by_rule() retracts Alice's commitment while Bob's assertions and commitment history remain byte-identical. | order.py |
> | Actual recall_counterparty() behavior (C20.2) | Returned bc:\<C> and learned observations during Windows A & B. | Verified. With real projection outbox confirmations and a recall server still returning bc:\<cid_a>, an unrelated signal sig:..., and two observation items (one citing only the unrelated signal): before downgrade Alice recalls bc + 2 observations; immediately on disagreeing record (Window A) and post-invalidation while replays are owed, Alice recalls 0 bc facts and 0 observations (while Bob's bc + 2 observations remain intact). After replays settle, learned memory stays withheld until projection retires retracted bc:\<cid_a>, after which unrelated learned memory returns while retracted bc:\<cid_a> stays excluded. | recall.py, documents.py |
> | Two pending/failed-identity fixes | (1) Later signal with pending/failed second record was skipped by later_signals (lost replay); (2) signal with failed second record could be misclassified by not_required. | Verified. (1) later_signals() uses addressees(), so a later message m2 with pending metadata still receives its replay when late m1 writes; (2) not_required() explicitly returns None when signal_audience is None or _called_for() is true; (3) an agreeing pending metadata record on m1 keeps supports(m1, alice) == True and due_by_rule(m1) == None. | order.py, order.py |
>
> 2. Independently Executed Evidence
>
> Regression & build-check suites (62ad1981aa):
>
> pytest tests/olo/test_x2_promise_authority.py -q → 26 passed (7.88s).
>
> pytest tests/olo/test_x2_promises.py tests/olo/test_x2_promise_models.py tests/olo/test_x2_promise_support.py tests/olo/test_x2_discovery.py tests/olo/test_x2_discovery_remediation.py tests/olo/test_x2_discovery_hardening.py tests/olo/test_x2_model_discovery.py tests/olo/test_x2_dismissal_gate.py tests/olo/test_x2_canonical.py tests/olo/test_x2_canonical_remediation.py tests/olo/test_build_checks.py -q → 351 passed (127.39s).
>
> Total independently executed on 62ad1981aa: 377 passed, 0 failed.
>
> Independent adversarial verification (repro_x2_c20_audit.py):
>
> Confirmed Window A immediate withholding across clock, discovery (M7 preserved), projection documents, health, and actual recall_counterparty() (0 bc facts, 0 observations for Alice; Bob unaffected).
>
> Confirmed model-independent settle_by_rule(), idempotent retry ([]), continuous withholding across invalidation → Window B → replay settlement → projection retirement, and Window C store refusal + m0 writing open citing m0.
>
> Confirmed C20.7 partial departure + C20.5 changed-facts sequential invalidation causes (['decision', 'invalidation:sent:parties:cid_b0b00000000000000002,promisee_eaefd553afac8b76', 'invalidation:received:parties:cid_a1ce0000000000000001,cid_b0b00000000000000002']), C20.6 downgraded replay settling with zero model calls, and all three pending/failed-identity cases.
>
> Limitations & carry-forwards (non-blocking): Executed on Windows with synthetic fixtures and in-memory projection/recall doubles (the live Hindsight stub probe JSONs in 27470bc5e7 were inspected rather than re-executed against a live Hindsight 1.2.1 server); no paid or live model calls were made. Scheduled settle_by_rule() invocation on every worker run, clock execution, and X3 timeline withholding remain documented carry-forwards.

## Technical Neon, on `89ef80efcb`: the L1 correction (as supplied)

> Verdict: PASS
>
> * Audited code candidate: `89ef80efcb1259e6deecba53041c0400703270a4`
> * Evidence commit: `eddcb422c018ff7c1269a594d0f8fb58c72451bd` — confirmed documentation/evidence-only (`git diff --stat 89ef80efcb..eddcb422c0` adds only `docs/olo/x2/VERIFICATION_L1_89ef80efcb.md` and `docs/olo/x2/live_commitments_l1_89ef80efcb.json`).
> * Baseline: `62ad1981aad80d5850d7fe686a89ca2e1d0696ad`
> * Boundary & refs: `check_removed.py` (0 findings), `check_wording.py` (0 findings), zero Hermes core changes since `c24a7c713c`, all frozen refs and `origin/X2` (`58f5ae3087`) unchanged.
>
> Verification Summary
>
> 1. Both authorised uncertainty formats produce identical commitment effects:
>    * Verified in shapes.py (`names_or` normalises `[word]` to `word`) and end-to-end through `ModelPromiseWriter` + `settle_owed` over loopback (repro_x2_l1_verify.py): `"cannot_tell"` and `["cannot_tell"]` yield identical `settle_owed` results, identical commitments for Alice and Bob, identical `commitment_outcomes.evidence`, and identical `derived_by`.
> 2. Malformed and mixed answers remain refused:
>    * Independently verified all 14 malformed/mixed forms (`["cannot_tell", "p1"]`, `["p1", "cannot_tell"]`, `["cannot_tell", "cannot_tell"]`, `[["cannot_tell"]]`, `["cannot_tell "]`, `["CANNOT_TELL"]`, `["cannot tell"]`, `"cannot_tell "`, `"p1"`, `[]`, `["cannot_tell", ""]`, `None`, `123`, `{"cannot_tell": True}`) through the real client and loopback endpoint: every one returns `undecided`, writes zero commitment versions, and leaves `m1` owed (holding back `m2`).
> 3. Chronological blocking resolved correctly:
>    * Verified both in `test_cannot_tell_alone_in_a_list_is_the_word_and_holds_nothing_back` (test_x2_promise_models.py) and repro_x2_l1_verify.py: while `m1` returns a mixed answer, `m2` (to Alice) waits and `outcomes_owed == 2`; once `m1` returns either `"cannot_tell"` or `["cannot_tell"]`, `settle_owed` writes `[("m1", "written"), ("m2", "written")]` in one pass with zero owed, failed, or unsettled counts remaining.
> 4. Prompt version recorded accurately:
>    * requests.py bumps `EXTRACT` to `"olo-promise-extract/2"` (with `MATCH = "olo-promise-match/1"` unchanged). Verified both `commitment_outcomes.evidence` (`extraction.prompt == "olo-promise-extract/2"`) and `business_commitment_versions.derived_by` (`"olo-promise-extract/2 <model>"`) record the new version.
> 5. No unrelated implementation changes:
>    * Complete implementation diff `62ad1981aa..89ef80efcb` touches only shapes.py (+2/-2), requests.py (+4/-3), and test_x2_promise_models.py (+51/-4). `git grep -n "names_or"` confirms requests.py (`promisees`) is its sole caller in the repository.
> 6. Regression tests & evidence integrity (`eddcb422c0`):
>    * Independently executed suites: `pytest tests/olo/test_x2_models.py tests/olo/test_x2_promise_models.py tests/olo/test_x2_promises.py tests/olo/test_x2_promise_support.py tests/olo/test_x2_promise_authority.py tests/olo/test_build_checks.py -q` → 221 passed, 1 skipped (76.37s; the 1 skip is the POSIX-only key-file mode/symlink test on Windows).
>    * Evidence JSON (`live_commitments_l1_89ef80efcb.json`): Valid JSON stamped with exact candidate `89ef80efcb1259e6deecba53041c0400703270a4`; 0 credential/key pattern matches; 8/8 replayed original L1 replies recorded `[['m1', 'written']]` with 0 failures and open commitments for both `alice@x.com` and `bob@y.com` due `2024-03-08T23:59:59-05:00`; 144/144 integration checks and 82/84 answer checks (the 2 misses match the report's two `"one of you"` / `"undecided"` cases where the model named both parties); `olo-promise-extract/2` appears 43 times and `olo-promise-extract/1` 0 times. No paid calls were made during this audit.
