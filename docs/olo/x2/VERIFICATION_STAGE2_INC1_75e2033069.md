# X2 Stage 2, increment 1 (canonicalization): verification of 75e2033069

**Result: Fable's canonicalization rulings R1–R16 are built.** Every case of the required verification inventory that does not depend on discovery passes. The full suite, the architectural build checks and the three real-server stub probes pass on the candidate. The discovery-dependent cases are carried forward explicitly; no placeholder discovery was built.

- **Candidate:** `75e20330695fdceb3b7ed98bf8bdb94b7bb78270` on X2, local; baseline `724e5ef0ce` (X2-STAGE1-FINAL).
- **Date:** 2026-12-16 (UTC). No model spend, no production change, nothing published.

## What changed

| Ruling | Where | What |
|---|---|---|
| R1 identity | `olo/canonical.py` | Canonical key `(source, provider message id)`, derived by code from either record; never crosses mailboxes or uses subject, date or RFC Message-ID. Both raw records stay immutable, and both handles open (privileged and scoped readers) |
| R2, R5, R6 processed record | `olo/canonical.py` (`processed_signals`) | Append-only, keyed by canonical signal; it records the decision, the representation judged (kind, record, hash), the participants and the identity status. `owed` is the only trigger: never decided, a representation upgrade, a participant added, or ambiguity ended. `record_decision` refuses a judgement whose basis changed during it. No `commitment_*` column is reused |
| R3 when to decide | `olo/canonical.py`, `olo/commitments.py`, adapters | Content is judged per mailbox and is readable when its blob loads and verifies. The wait ends only with content, or with recorded evidence: a deletion, or a new `email.content_unavailable` auxiliary record emitted by the live fetch and the backfill on a 404. No timer; health shows the wait. The commitment stage's two defects are fixed: business-wide enablement, and mailbox-blind, readability-blind matching |
| R4 arrivals | runner, store | Repeats are deduplicated at ingest (first stored copy stands). Label and deletion records are mailbox state |
| R7–R10 participants | `olo/participants.py`, `olo/runner.py`, operator | The union of both records' dispositions, each entry kept on its record. A later record carries the other's settled entries and any operator decision, settles the rest under the date rule, and never makes a settled signal ambiguous. Records arriving together settle in one transaction: a contested address on either makes both ambiguous, with no contact created. One operator question per contested address per message, its decision applied to the whole message. Conflicts settled before this change are counted, never resolved |
| R11 Bcc | union readers, existing per-viewer views | A content-only Bcc recipient gains their own copy and timeline entry; nobody else's view, context or recall names them |
| R12 direction | `olo/canonical.py` (`effective`, `provenance`) | Disagreeing records are counterparty-authored in settlement, provenance, projection context and owner-fact and commitment checks; counted in health |
| R13, R16 representation | `olo/canonical.py`, `olo/projection.py` | Content once readable, durable and one-way (`canonical_representation`). The metadata record of a switched message is retired through the superseded path whatever its identity or outcome; existing duplicates retire in one pass |
| R14 handles | — | Content documents keep their Stage 1 identifiers; facts, commitments and outcomes are checked against the combined participants |
| R15 readers | timeline, review (`hermes olo review`), health | One entry per canonical signal |
| Specification | §5, §6, §11 | Fable's text. The Bcc-asymmetry and duplicate-copy carry-forwards are closed in the living lists. The backfill age policy is recorded as an open product-owner decision, and discovery's obligations are carried forward. The X2 Stage 1 acceptance record is left as accepted |

## Verification inventory (`tests/olo/test_x2_canonical.py`, 31 tests)

| Fable's case | Tests | Result |
|---|---|---|
| Every arrival order gives one canonical signal; repeats change nothing | five orders, plus R14 handles | PASS |
| Metadata dismissed, then content: one re-judgement | processed record: upgrade owed exactly once, decisions appended | PASS (the work-item part is carried forward) |
| Metadata opened, then content: same item, new version | — | **Carried forward** (work items are discovery's) |
| Two mailboxes, the same message ID in both | per-mailbox judgement and matching | PASS |
| Each row of R9, including an address transferred between arrivals | rows 1, 2, 3 and 4–5; the transfer | PASS |
| A Bcc recipient only in content | together and metadata first: access gained; other participant's timeline, scoped reads of both handles, projected text and recall reveal nothing; To and Bcc takes the visible role | PASS |
| A contested address in the first record, the second, and both | three cases | PASS |
| Unreadable content keeps metadata; readability retires it, ambiguous or settled before | unreadable → readable → unreadable (one-way); ambiguous and settled; duplicates in one pass with each scope cleared once | PASS |
| A crash at each step, and content arriving during a model call | crash after ingest, before identity, after backfill; a failed switch; a judgement discarded when content arrived during it | PASS |
| Waits and evidence (R3), direction (R12) | waiting ends on a deletion or a not-found record; disagreeing direction is counterparty-authored | PASS |

**Baseline comparison:** the test module cannot import on `724e5ef0ce` (no `olo.canonical`), so observable behaviour was compared directly, with the same message builders on both trees:

| Scenario | `724e5ef0ce` | `75e2033069` |
|---|---|---|
| Both records together | Alice's timeline: 2 entries (`c:m1`, `m1`) | 1 entry (`c:m1`) |
| Metadata first, then content | 2 entries; **both** representations projected | 1 entry; content only |
| Content-only Bcc, metadata first | 2 entries; metadata projected beside both content copies | 1 entry; the two content copies only |

## Regression checks on the candidate

| Check | Result |
|---|---|
| Full Olo Linux suite, from a git checkout, 6 workers | 2,753 passed, 0 failed, 2 skipped; no retries |
| Committed-tree build checks | `check_removed` 0, `check_wording` 0, `test_build_checks.py` 35 passed; nothing untracked |
| `scripts/check --commit` against `aef4b0cc34` | footguns 40, shebangs 9, no-tmp 36, ruff 469, health 242 blocking: all unchanged. blob-size and lazy-deps fail identically (pre-existing files). One new reviewed waiver: the switch step in the run's downstream stages records its failure and degrades the run |
| Hermes core boundary | OK |
| Derived probe (stub model, real Hindsight) | 20/20 without FAIL (16 PASS, 4 DEMONSTRATED): [`hindsight_derived_stub_75e2033069.json`](hindsight_derived_stub_75e2033069.json) |
| Asynchronous probe | 22/22 without FAIL: [`hindsight_async_stub_75e2033069.json`](hindsight_async_stub_75e2033069.json) |
| Isolation probe | 12 of 12 PASS, overall PASS: [`hindsight_isolation_stub_75e2033069.json`](hindsight_isolation_stub_75e2033069.json) |

Evidence scanned: no credentials; the only address is the synthetic `owner@biz.example`.

## Remaining integration obligations

- **Discovery:**
  - at most one work item per arrival order;
  - on a representation upgrade, a dismissed decision is judged again, and an opened one keeps its work item at a new version, superseding a waiting proposal and never creating or closing one (the ordinary merge if the body belongs elsewhere);
  - a business-side upgrade runs the promise check once, without duplicating a recorded promise.

  Discovery must judge on `basis()`, write with `record_decision()` in the same transaction as its effect on work, and treat a refused write as "judge again".
- **Product-owner decision:** whether old mail imported by backfill may open work (age policy), before discovery runs on a real mailbox.
- **Operator decisions:** a decision made on one record settles the other record on the next run's re-settlement, not in the same transaction. The canonical identity is settled at once, because either record settled settles it.
- **Recall:** the first production caller of `recall_counterparty` must pass the projection's commitment setting (carried from Stage 1).
- **Health cost:** the per-canonical summary walks every message. It runs only from the operator's status command.
