# X2 Stage 2, increment 1: acceptance record

**The product owner accepted X2 Stage 2, increment 1 (canonicalization) on 2026-12-16, on Fable's disposition.**

- **Accepted implementation:** `a760bb40fcdbf90b22e23e95dcb536c893be919e`.
- **Recorded at:** `a2feb7214713a27f1284ae685cd159eb4b563320`. Between the two, `a2feb72147` adds only the verification record `VERIFICATION_STAGE2_INC1_R1_a760bb40fc.md`.
- **Independent verification:** both Neon reviews passed `a760bb40fc`, the technical and the architectural.
- **Fable's sign-off:** aligned with rulings R1–R16 and ready to accept, with no code change required.
- **Further review:** this record is documentation only and needs no further Neon review (Fable; product owner).
- **Discovery:** the next increment may start from this commit. It inherits the eight obligations below.
- **Still open:** the backfill policy, a product-owner decision.

## Review history

| Candidate | Technical Neon | Architectural Neon | Record |
|---|---|---|---|
| `75e2033069` | FAIL | FAIL | `VERIFICATION_STAGE2_INC1_75e2033069.md` |
| `cfdde9a04d` | PASS | FAIL: R1, disposition-only re-settlement rolled back | `VERIFICATION_STAGE2_INC1_REMEDIATION_cfdde9a04d.md` |
| `a760bb40fc` | **PASS** | **PASS** | `VERIFICATION_STAGE2_INC1_R1_a760bb40fc.md` |

## Evidence for acceptance

| Evidence | Result | Where |
|---|---|---|
| Full Olo Linux suite on `a760bb40fc`, 6 workers | 2,766 passed, 0 failed, 2 skipped | `VERIFICATION_STAGE2_INC1_R1_a760bb40fc.md` |
| R1, reproduced on `f9ea1310fe` and corrected on `a760bb40fc` | `unknown → own` and `unknown → contested`: 2 failed on the baseline, 13 of 13 passed on the candidate; an unchanged message stays identical, `updated_at` included | `VERIFICATION_STAGE2_INC1_R1_a760bb40fc.md` |
| Committed-tree build checks on `a760bb40fc` | `check_removed` 0, `check_wording` 0, `test_build_checks.py` 35 passed | `VERIFICATION_STAGE2_INC1_R1_a760bb40fc.md` |
| `scripts/check --commit` | identical to `aef4b0cc34`, `75e2033069` and `cfdde9a04d` | `VERIFICATION_STAGE2_INC1_R1_a760bb40fc.md` |
| Hermes core boundary, since `c24a7c713c` | no file outside the allowed Olo paths | `VERIFICATION_STAGE2_INC1_R1_a760bb40fc.md` |
| Stub probes (derived, asynchronous, isolation) on `cfdde9a04d` | pass; not rerun for R1, which touches only the re-settlement commit decision | `VERIFICATION_STAGE2_INC1_REMEDIATION_cfdde9a04d.md`, `hindsight_*_stub_cfdde9a04d.json` |
| Model spend for the increment | none | all three verification records |

## Discovery obligations

Fable's disposition lists eight obligations for discovery. None is a defect in this increment, because nothing yet depends on them. Items 1–4 were already recorded. Items 5–8 are added by this acceptance.

1. **One work item per message.** Every arrival order gives at most one work item.
2. **Upgrades.** On a representation upgrade, a dismissed message is judged again. An opened one keeps its work item at a new version.
3. **Promises.** An upgraded business-side message gets one promise check, with no duplicate promise.
4. **Judging and writing.**
   - Discovery judges on `basis()`.
   - It writes through `record_decision()` in the same transaction as the work effect.
   - A refused write means judge again.
5. **Every wait must be able to end.**
   - Metadata stored before a mailbox provided content waits indefinitely if no backfill reaches it. That follows from the no-timer rule, and health shows the wait.
   - Discovery cannot meet "100% of canonical signals receive a recorded decision" until these messages get their content or recorded evidence that it is unavailable.
   - This is settled together with the backfill decision.
6. **Failed identities must be resolved.**
   - A signal whose identity settlement failed is never reported as owing a decision.
   - Discovery must recover it or count it as undecided, never as complete.
7. **Context restriction must count both records.**
   - `outside_parties` counts one record's addresses. That is enough for its present Calendar-only use.
   - Before discovery or X3 restricts email context with it, it must count the combined message. Otherwise an unknown Bcc address found only in content could be missed.
8. **Bcc isolation extends to discovery's outputs.** Work items, reasons and handoffs scoped to one participant must not reveal a Bcc recipient. Nor may they say that one caused a restriction.

## Open product-owner decision

**Whether old mail imported by backfill may open work.**
- Canonicalization gives such mail one identity and one decision, but sets no age policy.
- The decision is needed before discovery runs on a real mailbox. Obligation 5 is settled with it.
- It stays open: this acceptance decides nothing about it.

## Implementation choices accepted

These two choices go beyond Fable's text, and Fable accepts both:

- **Recorded switch first.** Nothing acts on a switch to content until that switch is recorded. If recording fails, projection waits and the run is marked degraded.
- **No decision while waiting.** No decision is made while either record's identity is pending, or while switched content is unreadable.

## Fable's disposition (as supplied)

> Disposition: X2 Stage 2, Increment 1 at a760bb40fc
>
> Aligned with R1–R16 and ready to accept, with no code change required. Both Neon PASS verdicts stand.
>
> I read the full production diff from 724e5ef0ce, the specification changes and the verification records. I ran no tests. a2feb72147 adds only a verification document, so a760bb40fc is the code being accepted.
>
> **Alignment**
>
> | Rulings | Finding |
> |---|---|
> | R1 identity; R14 handles | Aligned. The key is derived from either record within one mailbox. Both handles open, and content document IDs are unchanged. |
> | R2 processed record; R6 races | The record, its basis and the changed-basis refusal are built. Nothing writes decisions yet, which is correct for this increment. |
> | R3 when to decide; R4 arrivals | Aligned. Both original defects, business-wide enablement and mailbox-blind matching, are fixed. |
> | R5 reconsideration | Triggers are built. Their effects on work items are carried forward. |
> | R7–R10 participants | Aligned. Records settle together in one transaction, settled entries stand, and an operator decision covers the whole message. |
> | R11 Bcc | Aligned for timeline, exact reads, projection and recall. Discovery's own outputs are carried forward. |
> | R12 direction | Aligned. Disagreeing records are treated as counterparty-authored. |
> | R13, R16 projection | Aligned. The switch to content is durable and one-way, and duplicates retire in one pass. |
> | R15 readers | Aligned for timeline, review and the canonical health counts. |
>
> The final fix (R1 finding) is correct. Committing a change that affects only dispositions is what the settlement rule already required. It changes when a result is saved, not what is decided.
>
> Two implementation choices go beyond my text, and I accept both:
>
> - Nothing acts on a switch to content until that switch is recorded. If recording fails, projection waits and the run is marked degraded.
> - No decision is made while either record's identity is pending, or while switched content is unreadable.
>
> **Obligations already recorded for discovery**
>
> - Every arrival order gives at most one work item.
> - On an upgrade, a dismissed message is judged again. An opened one keeps its work item at a new version.
> - An upgraded business-side message gets one promise check, with no duplicate promise.
> - Discovery judges on basis() and writes through record_decision() in the same transaction as the work effect. A refused write means judge again.
>
> The product-owner decision on whether backfilled mail may open work also remains open. It is needed before discovery runs on a real mailbox.
>
> **Obligations to add to the acceptance record**
>
> None of these is a defect in this increment, because nothing yet depends on them.
>
> - Every wait must be able to end. Metadata stored before a mailbox provided content waits indefinitely if no backfill reaches it. That follows from my no-timer rule, and health shows the wait. Discovery cannot meet "100% of canonical signals receive a recorded decision" until these messages get their content or recorded evidence that it is unavailable. Settle this together with the backfill decision.
> - Failed identities must also be resolved. A signal whose identity settlement failed is never reported as owing a decision. Discovery must recover it or count it as undecided, never as complete.
> - Context restriction must count both records. outside_parties counts one record's addresses, which is sufficient for its present Calendar-only use. Before discovery or X3 restricts email context with it, it must count the combined message. Otherwise an unknown Bcc address found only in content could be missed.
> - Bcc isolation extends to discovery's outputs. Work items, reasons and handoffs scoped to one participant must not reveal a Bcc recipient or say that one caused a restriction.
>
> **Acceptance**
>
> Record acceptance in a docs-only commit that names a760bb40fc as the code, states items 1–8, and keeps the backfill decision open. That commit needs no further Neon review. The next discovery increment can then start from it.

## Technical Neon (as supplied)

> **Verdict: PASS**
>
> - **Code candidate:** a760bb40fcdbf90b22e23e95dcb536c893be919e (one commit on f9ea1310fe)
> - **Docs/evidence head:** a2feb7214713a27f1284ae685cd159eb4b563320
> - **Docs-only check (a760bb40fc..a2feb72147):** Confirmed (docs/olo/x2/VERIFICATION_STAGE2_INC1_R1_a760bb40fc.md only).
> - **Code diff (f9ea1310fe..a760bb40fc):** Surgical and minimal — _message_outcomes (olo/runner.py) now returns changed = any(settled.changed.values()), and _restate_messages (olo/runner.py) commits when moved or changed, rolling back untouched messages as before.
>
> **Independent Before/After Reproduction Evidence**
>
> Executed repro_x2_r1_dispositions.py sequentially against detached checkouts of f9ea1310fe and a760bb40fc:
>
> | Case | Observed on f9ea1310fe | Observed on a760bb40fc |
> |---|---|---|
> | 1. unknown → own (m1/c:m1 from Alice to desk@biz.example, then business sends from desk@biz.example) | Bug reproduced: desk@ stayed 'unknown' on both m1 and c:m1; received_without_business stayed 1 | Fixed: desk@ committed as 'own' on both records; status ('resolved') and participants ({A_ID: 'from'}) unchanged; received_without_business dropped 1 → 0; 2 repeat runs wrote nothing |
> | Unchanged controls (Case 1) | — | Both verified byte-identical (signal_resolution, signal_addresses, signal_participants): (a) unrelated two-record message m2, and (b) two-record message m_noop explicitly selected by affected_addresses via a recycled email acquired after m_noop's date (no-op rolled back cleanly) |
> | 2. unknown → contested (ambiguous m1/c:m1 on Alice + unknown Dave, then Dave becomes contested) | Bug reproduced: Dave stayed 'unknown' on both m1 and c:m1; ambiguous_signals listed only {'alice@x.com': None} | Fixed: Dave committed as 'contested' on both records; both stayed 'ambiguous' with [] participants; ambiguous_signals returned 1 entry naming {'alice@x.com': None, 'dave@w.com': None}; control m2 byte-identical; 2 repeat runs wrote nothing |
> | 3. unknown → participant (bonus) (received m1/c:m1 from Alice with Cc: alice.alt@x.com, later linked to A_ID via CRM) | Bug reproduced: alice.alt@x.com stayed 'unknown' on both records (status and participants unchanged) | Fixed: committed as 'participant' on both records with unchanged status/participants; repeat run wrote nothing |
> | 4. Failure rollback (injected exception in _record_outcome on c:m1 during disposition-only re-settlement) | — | Verified: whole message rolled back cleanly (zero partial writes), resettlement degraded, next run committed 'own' on both records |
>
> **Executed Checks on a2feb72147 (a760bb40fc)**
>
> - Committed-tree checks: check_removed.py = 0 finding(s) (exit 0); check_wording.py = 0 finding(s) (exit 0); core-diff guard vs c24a7c713c = README.md only.
> - Pytest (Windows audit venv): tests/olo/test_x2_canonical.py, tests/olo/test_x2_canonical_remediation.py, tests/olo/test_x2_participants.py, tests/olo/test_health.py, tests/olo/test_build_checks.py — 141 passed in 40.64s.
> - Scope/limitations: Stub Hindsight probes were not re-run (justified: the diff is confined to _message_outcomes and _restate_messages in olo/runner.py, with no changes to projection, recall, or Hindsight client paths). Tests ran on Windows; Linux-only POSIX/cron tests were not executed locally.

## Architectural Neon (as supplied)

> **Olo — X2 Stage 2, Increment 1 (R1): Narrow Architectural Alignment Re-verification**
>
> - **Audited candidate SHA:** `a760bb40fcdbf90b22e23e95dcb536c893be919e` (1 production file changed over `f9ea1310fe`: `olo/runner.py`, +12 / −8 lines; docs-only verification record `a2feb72147` on top has `0` code/spec changes)
> - **Verdict: PASS**
>
> **Verification of R1 Diff**
>
> - Code (runner.py, L424-L425, L667-L676):
>   - `_message_outcomes()` now preserves `changed = any(settled.changed.values())` from `settle_message()` and returns `(outcomes, created, changed)`.
>   - `_restate_messages()` commits the `BEGIN IMMEDIATE` transaction whenever `moved or changed` holds, rolling back untouched messages (`not (moved or changed)`) and any exception atomically.
>   - `_settle_participant_signal()` unpacks and ignores `changed`, since initial ingest settlement always persists its outcome.
> - Preservation of settlement invariants:
>   - Permanent settled associations, participant roles, `settle_message()`'s `SAVEPOINT olo_message` initial-ambiguity trial, and zero-contact-creation on ambiguous messages are untouched.
>   - Disposition-only transitions on two-record messages (`unknown → own` on settled messages, `unknown → contested` on ambiguous messages) now commit once without subsequent churn, matching single-record `_restate_rows()` and §6 Participants / Stage 1 N2.
>   - Both new regression tests in test_x2_canonical_remediation.py directly cover both failure modes, confirm idempotency across subsequent runs, and verify an unrelated two-record message remains byte-identical (`resolution`, `updated_at`, `addresses`, `participants`).
> - Boundaries & build checks:
>   - Hermes core (I12) & Executor (I4, I9): `0` files modified since `X1.1-FINAL`.
>   - Executed directly on `a760bb40fc` / `a2feb72147`: `scripts/olo/check_removed.py` → `0 finding(s)`, `scripts/olo/check_wording.py` → `0 finding(s)`.
>   - Scope: strictly R1 remediation; no discovery code, specification drift, or Hindsight/projection changes.

The specification records this acceptance in section 11:
- an entry under "X2 Stage 2, increment 1 acceptance";
- obligations 5–8 added to the X2 carry-forwards;
- obligation 5 noted against the open backfill decision;
- an amendments-register entry.
