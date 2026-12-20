# X2 A20 and A21: verification of dd9ca4a8d4

**Result:** Fable's A21 is built. Jev is never shown a gap fact, while the participant's triage request and the matching pass still are, and the A13/A17 triage gate before dismissal is unchanged. A20 needs no code change and is written into the specification. Cases 110–115 are demonstrated; the clock's actual firing (case 111) and the firing record's precedence over the late flag are carried into Increment 6. The full Linux suite, the architectural checks and the isolation stub probe pass.

- **Candidate:** `dd9ca4a8d43947d46df733b0d7bbf6331902060c` on X2, local. Two commits on the evidence head `2b4492f662`:
  - `cd6a54b4dc` makes the change;
  - `dd9ca4a8d4` builds the tests' fixture in place. Importing it had left one F811 finding and collected case 110's two tests a second time.
- **Date:** 2026-12-20 (UTC).
- **Spend and publication:** no live or paid model call, no production change, no real mailbox. Nothing was pushed or tagged.
- **Scope:** only what A20 and A21 need. No scheduled integration, preparation or executor change.

## What changed

| Part | Where |
|---|---|
| A21: the participant pass's Jev request is its context alone; `questions.state` takes no gaps | `olo/discovery/deciders.py`, `olo/discovery/questions.py` |
| A20: what the late flag means, on `DueCommitment.late` | `olo/memory/business_commitments.py` (documentation only) |
| Who a gap is told to | `olo/waits/gaps.py` (documentation only) |
| Specification, section 6: A12 names the discovery pass's triage request only; A21 added under A17; A20 under the clock | `docs/olo/SPECIFICATION.md` |
| Specification, section 11: the verification table, the Increment 6 obligations (case 111 by firing, and the firing record's precedence) and the amendments register | `docs/olo/SPECIFICATION.md` |

Everything else stays as it was: the gap still reaches the participant's triage request (`triage.participant(context, judge_ids, gaps)`) and the commitment writer's matching pass. A participant with a gap still has a pass of their own, and "no work" still needs that pass's explicit answer.

## Cases

A = `tests/olo/test_x2_neon_remediation.py`, B = `tests/olo/test_x2_a20_a21.py`; tests named without their `test_` prefix.

| Case | Test | What it shows |
|---|---|---|
| 110. Withheld across its due time: late, by invalidation with a replay and with none | A `m1_withheld_while_the_replay_it_caused_was_not_yet_owed`, `m1_withheld_by_an_invalidation_with_no_replay[7-True]` (control `[9-False]`) | Never understated |
| 111. Marked late, fires exactly once like an unmarked one | B `111_a_commitment_marked_late_is_eligible_exactly_as_an_unmarked_one` | With the flag forced false and true, `due_commitments` returns the same commitments, once each, under the same identity. Eligibility and W8 never read the flag. **The firing itself is Increment 6's** |
| 112. No record or context states a withholding start | B `112_no_record_or_context_states_when_a_withholding_began` | `DueCommitment` has no start field. The instant the flag reads as the start (18:00 on the 7th) appears only where ingestion records the record's own arrival: `signals`, `signal_resolution`, `ingest_runs`, `sync_checkpoints`, `pipeline_health`, `gmail_message_state`, `audit_events`. It is in no commitment, discovery, wait or other derived record, and not in a later message's context |
| 113. Her Jev request is byte-identical without the gap | B `113_114_her_jev_request_and_the_shared_record_are_the_same_with_her_gap` | Alice has a finished item of her own and a gap from a message in another thread. Her Jev request equals the one sent with no gap, byte for byte, item IDs aside. Her triage request is told the gap |
| 114. Shared decision evidence is byte-identical, probabilities included | the same | The Jev double used here answers differently whenever a request shows a gap, as a model a gap sways might. The shared decision record is still equal with and without the gap |
| 115. Jev beyond the dismissal threshold: no dismissal until her triage pass answers | B `115_jev_beyond_the_dismissal_threshold_still_waits_for_her_triage_pass` | Without the gap, Jev dismisses alone (work 0.01, no triage call). With it, nothing is written while her triage pass fails. Her explicit "no work" then dismisses (decider `triage`), and "cannot tell" opens work. Her Jev request is the same in both |

**Reproduced on `2b4492f662` first:** cases 113–115 failed there because Alice's Jev request carried her gap, and with the swayable double her own item was then confirmed and the result became `opened`. Cases 111 and 112 passed: A20's properties already held, as Fable's disposition expected (run log SHA-256 `6e1828819030314390568886f1865e6420870eb1990568ef38c47fc288592e59`; that run also collected case 110's two tests a second time). All pass on the candidate.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite, from a checkout of `dd9ca4a8d4`, 6 workers | 169 files, 3,261 passed, 0 failed, 2 skipped, no flaky file, 412.9 s; log SHA-256 `da91aa5db3bd94d9b719d6901fa8ebab69cb96b9fbd9a7e31b215e6614ef8b7f` |
| `check_removed`, `check_wording`, `test_build_checks` on the committed tree | 0, 0, 35 passed |
| ruff, code-health ratchet on the change | Clean; 0 blocking, 0 advisory |
| `scripts/check` | Exit 1 with the same seven failing checks and the same 242 blocking health findings as `66fac185a5` |
| Core boundary | Only `olo/`, `tests/olo/`, `docs/olo/` changed; `olo/executor/` unchanged |
| Hindsight isolation stub probe | 15/15 PASS, `11_gap` included (`hindsight_isolation_stub_dd9ca4a8d4.json`). The derived and asynchronous probes concern nothing this change touches and were not rerun |

## Readings

1. **Jev's kept answer for a participant pass is still keyed to that pass's whole basis, gap facts included** (A16). The request is the same with or without a gap, so a gap appearing costs at most one more Jev call, and the probability is still one no gap influenced. Keying Jev on a basis without gap facts would save that call, at the price of a second basis per pass; it was not done.
2. **Case 112's "no record"** means no record Olo derives. The instant that the late flag reads as a withholding's start is also, unavoidably, the time the record arrived, and ingestion stores that as such.

## Obligations carried forward

- **Increment 6:**
  - case 111 verified by firing: a commitment marked late under A20 fires exactly once, as an unmarked one does;
  - the firing record supersedes the flag: a commitment whose due signal already fired on time is never marked late;
  - with the rest of the clock's firing (cases 74–79, and the firing portion of case 90), the scheduled `tend`, `settle_owed` and `settle_by_rule`.
- **A20's upper bound:** any health or evaluation figure built on the late flag is labelled an upper bound when it is built; none exists yet.
- **Carried from earlier:**
  - owner commands for boundaries, the retry policy and source losses;
  - a live check of `olo-promise-match/2` and `olo-triage-participant-gap/1`;
  - the labelled evaluation, where Fable asks the extra calls from choice 2 to be measured;
  - "insufficient context never justifies speculative action" carried into X3 and X4;
  - the two intermittent results recorded at `66fac185a5`.
