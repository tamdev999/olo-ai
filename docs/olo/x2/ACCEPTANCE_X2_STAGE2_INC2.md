# X2 Stage 2, increment 2: acceptance record

**The product owner accepted X2 Stage 2, increment 2 (work items and candidate gathering) on 2026-12-17, on Fable's disposition.**

- **Accepted implementation:** `8e82474d4616f7aea7ece380d983eb7463d0d074`.
- **Recorded at:** this commit, documentation only, on `8e82474d46`.
- **Independent verification:** both Neon reviews passed `8e82474d46`, the technical and the architectural.
  - The technical review reproduced all five reported issues on `dc9676e3f1` and found each fixed on `8e82474d46`, with controls showing no spurious stale decisions.
  - The architectural review found provider-state authority, context isolation, the model and code decision boundary, and the specification aligned.
  - An earlier technical review passed `e6b08f56ad` (documentation head `dc9676e3f1`) with one non-blocking note, N1. `8e82474d46` corrects N1 and three further defects.
- **Fable's sign-off:** aligned with the approved rulings and ready to accept, with no code change required.
- **Full Linux suite on the accepted commit:** 2,888 passed, 0 failed, 2 skipped. This closes the evidence gap Fable noted (Evidence, below).
- **Further review:** this record is documentation only and needs no further Neon review (Fable).
- **Next increment:** it may start from this commit. It inherits the three new obligations and the preserved obligations below.
- **Still open:** two decisions, one for the architect and one for the product owner (Decisions still open, below).

## Review history

| Candidate | Technical Neon | Architectural Neon | Record |
|---|---|---|---|
| `c45d7d9c12` | FAIL: B1 merge strands, B2 reconsideration, B3 merges and malformed answers, B4 failed sibling identity, M1 stale answering item | FAIL: B1 linked-record state, B2 reconsideration, NB1–NB3 | `VERIFICATION_WORK_ITEMS_c45d7d9c12.md`; defects in `VERIFICATION_WORK_ITEMS_REMEDIATION_e6b08f56ad.md` |
| `e6b08f56ad` (documentation head `dc9676e3f1`) | **PASS**, with note N1 (a newest revision the ledger refused still showed its record) | — | `VERIFICATION_WORK_ITEMS_REMEDIATION_e6b08f56ad.md` |
| `8e82474d46` | **PASS** | **PASS** | Section 11, "Verified by running: X2 work items hardening"; this record |

`8e82474d46` is one commit on `dc9676e3f1`. It corrects N1 and three further defects:
- the stale-decision check did not cover the signal's audience or what each request was shown;
- T6 reported a decision owed while the signal waited;
- a reconsidered item's decision was labelled by merges between other items.

## Evidence for acceptance

| Evidence | Result | Where |
|---|---|---|
| Full Olo Linux suite on `8e82474d4616f7aea7ece380d983eb7463d0d074`, 6 workers | 156 files, 2,888 passed, 0 failed, 2 skipped (358.3 s); exit 0. See "Full-suite run" below | Recovered run log (not committed) |
| Full Olo Linux suite on `e6b08f56ad`, 6 workers | 155 files, 2,883 passed, 0 failed, 2 skipped | `VERIFICATION_WORK_ITEMS_REMEDIATION_e6b08f56ad.md` |
| The four hardening corrections, reproduced on `dc9676e3f1` and corrected on `8e82474d46` | The five tests in `tests/olo/test_x2_discovery_hardening.py` each failed on `dc9676e3f1` for the reported reason, and all pass on `8e82474d46` | Section 11, X2 work items hardening |
| The remediation defects, reproduced on `c45d7d9c12` and corrected on `e6b08f56ad` | 49 of 55 cases failed on `c45d7d9c12`; Fable's 16 verification cases demonstrated | `VERIFICATION_WORK_ITEMS_REMEDIATION_e6b08f56ad.md` |
| Committed-tree build checks on `8e82474d46` | Untracked files in the checkout: 0. `check_removed` 0, `check_wording` 0, `test_build_checks.py` 35 passed | Recovered check log (not committed) |
| `scripts/check --commit 8e82474d46` | Same results as `e6b08f56ad` and `c45d7d9c12`. Its seven failing checks were already failing before this increment (ruff 469, health 242 blocking and 7 advisory); one more file counted (332), the new test | Recovered check log (not committed) |
| Hermes core boundary, since `c24a7c713c` | No file outside the allowed Olo paths; `olo/executor/` unchanged | Both Neon reviews; this record |
| Neon's own runs (Windows) | Technical, on `8e82474d46`: 201 passed; adversarial reproduction passed on both commits, with controls showing no spurious stale decisions. Architectural, on `8e82474d46`: `check_removed` and `check_wording` 0 findings. Earlier technical, on `e6b08f56ad`: 152 and 161 passed | Verdicts below |
| Model spend for the increment | None | All records |

### Full-suite run

- **How it ran:** from a fresh `git clone` checked out detached at `8e82474d4616f7aea7ece380d983eb7463d0d074`. The run script stops ("wrong HEAD") unless `git rev-parse HEAD` equals that full SHA. It ran on 2026-12-17 in the WSL Linux environment with `scripts/run_tests.sh -j 6 tests/olo` and no model key in the environment.
- **Log:** SHA-256 `3260a0c5df84f19b437fc92471b84209a1cb0d7ea1926ce8c22ecd90e7a01f4b`. Run logs are not committed.

## Obligations

### New obligations

Fable's disposition adds three obligations. None is a defect in this increment, because nothing yet depends on them.

1. **No preparation while a decision is owed.**
   - The specification said expansion is written in the same transaction as settlement (E3). The code writes it in the signal's reconsideration decision instead.
   - Between the two, the item keeps its narrower audience. That is safe: nothing is exposed to the new party.
   - The dispatcher must still not start a turn for an item, or accept a turn's result, while any signal the item answers has a decision owed.
   - E3's wording is corrected to match (section 6, Discovery with several participants).
2. **Merged handoff reasons for the operator.**
   - A survivor may be handed off with an empty reason after a merge.
   - The operator's view must show the absorbed item's reason, so that every handoff reaching a person is reasoned (I13).
3. **One judgement time.** Any caller of `apply()` must pass the same time used for gathering, as `discover()` does. Otherwise the stale check could reject valid decisions.

### Preserved obligations

- **Clock:** due-signal identity (W8).
- **X3:**
  - recipients (M6);
  - sessions and transcripts (E5);
  - preparation reads (E2, E7);
  - handoff of a withheld signal that still needs a response (M5);
  - Bcc isolation in handoffs;
  - proposals keyed by item and version, and checked with `usable`.
- **Timelines and memory:** work items follow the version read rule (E6).
- **Integrated discovery run:**
  - schedule signals by `decision_owed`;
  - retry waiting and undecided signals;
  - restate blocked items;
  - run the promise check on an upgrade;
  - end every wait for content;
  - count failed identity settlements as undecided.
- **Operator:** one view of an undetermined item and its identity question (K3).
- **Models:** Jev and triage replace the typed doubles. Same-matter quality is measured on labelled material.
- **Provider neutrality:**
  - Only Calendar has a newest-revision reader.
  - Candidate gathering still reads Calendar payload fields directly when rendering a signal.
  - Both belong with the open provider-record shape decision (I10, X3).

## Decisions still open

This acceptance decides neither.

| Decision | Owner | Needed |
|---|---|---|
| How a commitment made to several participants is recorded | Architect | Before the commitment writer is built |
| Whether backfilled mail may open work | Product owner | Before discovery runs on a real mailbox |

## Implementation choices accepted

These go beyond Fable's text, and Fable accepts each:

- **Stricter state rule:** P3 applies to every record, not only those without a counterparty.
- **More cases withheld:** a Calendar deletion stub and a revision the ledger refused both withhold the record.
- **Attendee-only linking:** a revision that changed only attendees is linked to its record through the provider stage's own outcome. P2 requires this.
- **Reconsideration:** selection decides only merges, so the answering item never moves except by merge.
- **Merged handoffs:** only a safe stop's neutral reason crosses to the survivor. A private handoff reason stays with the absorbed item.
- **Wider stale check:** it covers the audience and what each request was shown. This is stronger than W5 as Fable wrote it.

## Fable's disposition (as supplied)

> Disposition: X2 Stage 2, Increment 2 at 8e82474d46
>
> Aligned with the approved rulings and ready to accept, with no code change required. Both Neon PASS verdicts stand.
>
> I read the specification changes since 01ed3646fd, the two verification records and the hardening commit. I also spot-checked the ruled points in olo/discovery/ and olo/ledger.py. I ran no tests and repeated no audit.
>
> One evidence gap, not a defect: the repository records a full Linux suite run for e6b08f56ad (2,883 passed), but none for 8e82474d46. Neon's 201 tests ran on Windows. The acceptance record should state a full-suite result for the accepted commit.
>
> **Alignment**
>
> | Rulings | Finding |
> |---|---|
> | W1–W8 work-item identity | Aligned. The database enforces one opening per signal and one answering item. Survivors read their whole merge tree. W8 is carried to the clock. |
> | M1–M8 isolation | Aligned for items, reasons and model requests. M6 recipients are carried to X3. |
> | S1–S3 answering item | Aligned. The model selects, and code breaks only declared ties. A failed or malformed answer writes nothing. |
> | E1–E7 expansion | Aligned for the store and restatement. E5 sessions and E6 timelines and memory are carried forward. |
> | K1–K5 audience kinds | Aligned. Kinds are explicit, and handoff-only items cannot take preparation statuses. |
> | P1–P5 linked records | Aligned. Visibility follows the newest revision and tests audience kind. Discovery reads state through the ledger's neutral functions. |
> | T1–T6 K3 matching | Aligned. Matching happens in the identifying decision, and the kind-change trigger waits like the others. |
>
> **Implementation choices I accept**
>
> - Stricter state rule: P3 applies to every record, not only those without a counterparty.
> - More cases withheld: a Calendar deletion stub and a revision the ledger refused both withhold the record.
> - Attendee-only linking: a revision that changed only attendees is linked to its record through the provider stage's own outcome. P2 requires this.
> - Reconsideration: selection decides only merges, so the answering item never moves except by merge.
> - Merged handoffs: only a safe stop's neutral reason crosses to the survivor. A private handoff reason stays with the absorbed item.
> - Wider stale check: it covers the audience and what each request was shown, which is stronger than W5 as I wrote it.
>
> **Obligations to add to the acceptance record**
>
> None of these is a defect in this increment, because nothing yet depends on them.
>
> 1. No preparation while a decision is owed. The specification says expansion is written in the same transaction as settlement (E3). The code writes it in the signal's reconsideration decision. Between the two, the item keeps its narrower audience. That is safe, because nothing is exposed to the new party. The dispatcher must still not start a turn, or accept its result, for an item while any signal it answers has a decision owed. The record should also correct E3's wording to match.
> 2. Merged handoff reasons for the operator. A survivor may be handed off with an empty reason after a merge. The operator's view must show the absorbed item's reason, so that every handoff reaching a person is reasoned (I13).
> 3. One judgement time. Any caller of apply() must pass the same time used for gathering, as discover() does. Otherwise the stale check could reject valid decisions.
>
> **Obligations preserved**
>
> - Clock: due-signal identity (W8).
> - X3:
>   - recipients (M6);
>   - sessions and transcripts (E5);
>   - preparation reads (E2, E7);
>   - handoff of a withheld signal that still needs a response (M5);
>   - Bcc isolation in handoffs;
>   - proposals keyed by item and version and checked with usable.
> - Timelines and memory: work items follow the version read rule (E6).
> - Integrated discovery run:
>   - schedule signals by decision_owed;
>   - retry waiting and undecided signals;
>   - restate blocked items;
>   - run the promise check on an upgrade;
>   - end every wait for content;
>   - count failed identity settlements as undecided.
> - Operator: one view of an undetermined item and its identity question (K3).
> - Models: Jev and triage replace the typed doubles. Same-matter quality is measured on labelled material.
> - Provider neutrality: only Calendar has a newest-revision reader. Candidate gathering also still reads Calendar payload fields directly when rendering a signal. Both belong with the open provider-record shape decision (I10, X3).
>
> **Decisions still open**
>
> - Architect: how to record a commitment made to several participants, needed before the commitment writer is built.
> - Product owner: whether backfilled mail may open work, needed before discovery runs on a real mailbox.
>
> **Acceptance**
>
> Record acceptance in a docs-only commit that:
>
> - names 8e82474d46 as the accepted code;
> - includes both Neon verdicts and the full-suite result;
> - lists the three new obligations with those preserved;
> - keeps both decisions open.
>
> That commit needs no further Neon review. The next increment can start from it.

## Architectural Neon, on `8e82474d46` (as supplied)

> **Independent Architectural Alignment Review — X2 Work Items Hardening**
>
> **Verdict: PASS** against 8e82474d4616f7aea7ece380d983eb7463d0d074.
>
> **Verified Findings**
>
> 1. Provider-state authority preserved (calendar_commitments.py, ledger.py):
>    - calendar_commitments.newest_revision now checks commitment_outcome == OUTCOME_LEDGER_INVALID and returns NewestRevision("refused"), ensuring a record whose newest revision was permanently refused by the ledger is withheld rather than rendered from pre-revision state.
>    - The neutral provider-record interface (olo.ledger.NewestRevision) remains clean; olo/discovery/ continues to test only found.status != "found" with no Calendar-specific logic.
> 2. Context isolation and W5 transactional guarantees strengthened (candidates.py, candidates.py, effects.py):
>    - Gathering.scope captures (audience, snapshot, blocked, shown), where shown records each view's (shared, selection when candidates exist, and every participant's private view) recipients, thread handles, candidate IDs, linked records, and held records.
>    - shown is used exclusively for equality checking inside effects._still()—never passed to any model request—so view isolation between shared, selection, and per-participant contexts is untouched.
>    - effects._still() recomputes gather() inside BEGIN IMMEDIATE (read-only SQLite queries under the write lock) before record_decision() and _write(), closing both the concurrent unknown -> own audience race and mid-judgement record-visibility changes. No stale imports of the removed candidates.snapshot remain.
> 3. Model/code decision boundary and T6 waiting guard preserved (canonical.py, passes.py):
>    - canonical.owed() and passes.decision_owed() now share olo.canonical.decidable(), so T6 ("audience kind changed") obeys the same wait/unsettled-identity guard as R5/R6 and aligns scheduler triggering with discover().
>    - _joined() computes the connected component of the answering item under plan.merges, fixing "reopened" vs "kept" labelling without altering merge or reopen semantics.
>    - No semantic reasoning was added to deterministic code; all four changes are structural guards over recorded state.
> 4. Specification fidelity and hard boundaries (SPECIFICATION.md):
>    - Amendments to §6 (Processed once, P2, W5, T6) and §11 (Verified by running: X2 work items hardening and amendments register) accurately reflect the implemented contract without contradictions or scope expansion.
>    - Zero changes outside allowed Olo paths since X1.1-FINAL (984786541c), zero changes to olo/executor/, and both check_removed.py and check_wording.py exit 0 with 0 findings.

## Technical Neon, on `8e82474d46` (as supplied)

The architectural and technical reviews of `8e82474d46` were supplied together; the technical review begins at its own verdict.

> **Verdict: PASS**
>
> - Candidate: 8e82474d4616f7aea7ece380d983eb7463d0d074 (one commit on dc9676e3f1)
> - Remote origin/X2: Unchanged at 01ed3646fd318b115f0b63f7f889ee299d67caca.
>
> All five reported issues reproduce on dc9676e3f1 and are verified fixed on 8e82474d46, and rebuilding the judged scope produces no spurious stale decisions when authoritative inputs remain unchanged during a model call.
>
> **Before / After Verification (dc9676e3f1 → 8e82474d46)**
>
> Executed repro_x2_hardening.py sequentially against detached checkouts of dc9676e3f1 and 8e82474d46:
>
> | # | Correction & Code | On dc9676e3f1 | On 8e82474d46 |
> |---|---|---|---|
> | 1 | Refused newest Calendar revision (ledger_invalid) — calendar_commitments.py:933-941, ledger.py:1038-1044 | Still returned found and showed the record's earlier state | Returns NewestRevision("refused"); record is withheld (shared.records == ()) |
> | 2 | Audience learned while judging (HIDDEN → PARTIES) — candidates.py:130-134, effects.py:90-100 | Wrote decision for the old HIDDEN audience (opened) | Rejected as stale with all work tables unchanged; retry answers Bob's item |
> | 3 | Linked record leaves audience view while judging — candidates.py:184-223, effects.py:90-100 | Wrote decision whose request showed the record Bob was removed from | Rejected as stale; retry omits the record from the shared request |
> | 4 | T6 waits while message is not decidable — canonical.py:459-473, passes.py:471-489 | decision_owed returned "audience kind changed" while basis was Waiting | Returns None while Waiting; owed and decided cleanly once the content switch commits |
> | 5 | "reopened" label when two other items merge — passes.py:423-468 | Reopened item mislabelled as "kept" | _joined() inspects only items merged with the answering item (directly or transitively); decision labelled "reopened" |
>
> **Confirmation: No Spurious Stale Decisions**
>
> Inspected candidates.py:184-223, effects.py:90-100, and passes.py:515-520 and verified experimentally in check_6:
>
> - Fixed judgement instant: discover() passes the exact same now string to both gather() and apply(), so relative time phrasing in rendered record lines (_distance(..., now)) and the finished-item window cannot drift during a model call (even across midnight). (Note: direct callers of apply() must continue to pass the same now used at gather(), as discover() does.)
> - Deterministic ordering & selective scope: Gathering.scope compares (audience, snapshot, blocked, shown), where _restriction(context) records only (recipients, thread handles, candidate IDs, unheld record lines, held record lines) — all deterministically ordered. Volatile non-authoritative fields such as Context.now and CounterpartyFacts.last_interaction are excluded.
> - Verified controls:
>   - Repeated gather().scope calls on unchanged DB state are equal.
>   - Concurrent ingestion of unrelated emails for another counterparty (Carol) or for the same counterparty (Alice) in another thread (updating Alice's last_interaction) during a model call — tested on both a multi-party signal with a linked record and a single-party signal with CounterpartyFacts populated — yields status='decided' with zero spurious stale rejections.
>
> **Executed Checks on 8e82474d4616f7aea7ece380d983eb7463d0d074**
>
> - Committed-tree checks: check_removed.py: 0 finding(s) (exit 0); check_wording.py: 0 finding(s) (exit 0); core-diff guard vs c24a7c713c: README.md only.
> - Pytest suites (Windows audit venv): tests/olo/test_x2_discovery.py, tests/olo/test_x2_discovery_remediation.py, tests/olo/test_x2_discovery_hardening.py, tests/olo/test_x2_canonical.py, tests/olo/test_x2_canonical_remediation.py, tests/olo/test_build_checks.py — 201 passed in 53.55s.
> - Adversarial script (repro_x2_hardening.py): All 5 baseline reproductions succeeded on dc9676e3f1 (exit 0); all 5 fixes + non-spurious-stale controls passed on 8e82474d46 (exit 0).
> - Limitations: Executed on Windows (POSIX/cron tests not run locally); typed test doubles used for judging (no live models).

## Earlier technical Neon, on `e6b08f56ad` (as supplied)

This review passed the remediation commit and raised N1. It is not one of the two verdicts on the accepted commit.

> **Verdict: PASS**
>
> - Code candidate: e6b08f56ad68020ddfbd6cfba009793217342b67 (one commit on b22130b089 / c45d7d9c12)
> - Docs/evidence head: dc9676e3f1e34e5ef379da7dd61f6d0b9bab61ea
> - Evidence-only check (e6b08f56ad..dc9676e3f1): Confirmed. Only docs/olo/x2/VERIFICATION_WORK_ITEMS_REMEDIATION_e6b08f56ad.md changed; zero implementation changes.
> - Remote origin/X2: Unchanged at 01ed3646fd318b115f0b63f7f889ee299d67caca.
>
> All previously reproduced defects (B1–B4, M1) are verified fixed on e6b08f56ad, Fable's rulings P1–P5 and T1–T6 (and all 16 verification cases) hold through production paths, and no blocking regressions were found.
>
> **Disposition of Original Findings & Rulings**
>
> | Area | Code | Verified Behaviour |
> |---|---|---|
> | B1 — Merge-tree signals, K2 links, work_item_identified, attach guard | items.py, items.py:377-402, items.py:446-470, candidates.py:470-480 | Fixed. Tested a 2-deep merge chain (w3 → w2 → w1): upgrading m3 expands survivor w1 and restate() receives [m3]; K2 linked() and gather() find merged Kind.NONE survivors across threads; merge() copies work_item_identified (making readable() true on the survivor) and refuses conflicting mappings with MergeRefused; attach(ANSWERS) outside the merge tree raises sqlite3.IntegrityError. Storage remains append-only. |
> | B2 — Reconsideration passes & Jev dismissal guard | passes.py:225-234, passes.py:567-600 | Fixed. Content upgrade revealing Bcc: Bob and body on an open answering item runs participant and shared passes, informs wi_b, safely stops wi_ab with STOPPED_REASON and operator link, and keeps wi_a answering. Finished-item reconsideration rejects SharedAnswer(work=False, by="jev") with Outcome("undecided") and zero writes. |
> | B3 — Transitive/repeated merges & malformed typed answers | effects.py:163-177, passes.py:178-206 | Fixed. 3-way transitive + duplicate/reversed merges ((w1, w2), (w2, w3), (w2, w1)) resolve via survivor() and commit cleanly in one transaction. Malformed typed answers (string or bool urgency, None statement, wrong merge tuple arity) return Outcome("undecided") with zero writes. |
> | B4 — Failed sibling identity | audience.py:136-184 | Fixed. _unsettled() checks all records of the canonical message; when m1 is 'resolved' and c:m1 is 'failed', signal_audience() returns None and discover() returns Outcome("not_owed") with zero model calls. |
> | M1 / T5 — Stale answering-item check | effects.py:141-153, passes.py:632-658 | Fixed. Effect.prior and _still() validate both the answering item ID and its version; a concurrent transition() on an UNDETERMINED prior between gather() and apply() returns Outcome("stale") and retry succeeds. |
> | P1–P5 — Linked provider records | ledger.py:1022-1070, calendar_commitments.py:908-938, candidates.py:336-423 | Verified. Neutral ledger interface (held_state, newest_revision); attendee-only revision replacing Bob with Carol moves record visibility from {Alice, Bob} to {Alice, Carol} with zero new ledger versions and zero leaked names/emails/organiser/title/provider keys; held_state enforces state["version"] > latest_counterparty_change; late revisions ignored; unprocessed/ambiguous/failed/unreadable/deletion-stub newest revisions withhold cleanly; withheld records still act as K2 links. |
> | T1–T6 — K3 matching & triggers | items.py:300-311, items.py:480-510, passes.py:553-619 | Verified. Atomic K3 matching & merging in the identifying decision (both opening orders), T4 status/handoff/reason rules (private reasons never cross items; safe stop preserved; identity-only handoff ends; finished survivor + unfinished absorbed becomes open), and T6 decision_owed() triggering "audience kind changed" when a Bcc recipient is learned to be business-own (canonical.owed() is None). |
>
> **Independently Executed Evidence**
>
> Executed read-only on detached scratch clone at dc9676e3f1e34e5ef379da7dd61f6d0b9bab61ea (clean working tree, zero code changes, zero paid model calls):
>
> - Committed-tree build checks:
>   - check_removed.py: 0 finding(s) (exit 0)
>   - check_wording.py: 0 finding(s) (exit 0)
>   - Core-diff guard vs c24a7c713c: README.md only (zero Hermes core changes)
> - Pytest suites (Windows audit venv):
>   - tests/olo/test_x2_discovery.py, tests/olo/test_x2_discovery_remediation.py, tests/olo/test_build_checks.py: 152 passed in 39.04s.
>   - tests/olo/test_calendar_commitments.py, tests/olo/test_recurring_commitments.py, tests/olo/test_x2_canonical.py, tests/olo/test_x2_canonical_remediation.py, tests/olo/test_x2_participants.py: 161 passed in 69.86s.
> - Independent adversarial suite (repro_x2_discovery_remediation.py): All 4 sections (B1 2-deep merge tree/K2/identified/attach guard, B2/B3/B4/M1, P1–P5 via real FakeGoogleServer + GcalAdapter, and T1–T6 including T6 Bcc→own) passed (exit 0).
>
> **Non-Blocking Note & Verification Limitations**
>
> - N1 (Low / Non-blocking) — newest_revision() accepts commitment_outcome == 'ledger_invalid': olo/calendar_commitments.py checks commitment_status in ("resolved", "skipped") without rejecting commitment_outcome == "ledger_invalid". Probed in Section 3: a permanently ledger-refused newest revision (commitment_status='skipped', commitment_outcome='ledger_invalid') still returns NewestRevision(status='found', ...), allowing its attendees to see the record's prior held_state rather than withholding it. Low likelihood (requires a malformed Calendar event permanently rejected by the ledger, already flagged in olo.health), easy 1-line hardening (and row[1] != OUTCOME_LEDGER_INVALID) in the next pass.
> - Limitations: Tests ran on Windows (Linux-only POSIX/cron tests were not executed locally); judging uses typed test doubles (Jev and triage models are out of scope).

The specification records this acceptance:
- section 6: E3's wording corrected;
- section 11: an entry under "X2 Stage 2, increment 2 acceptance";
- section 11: the new obligations added to the carry-forwards;
- section 11: an amendments-register entry.
