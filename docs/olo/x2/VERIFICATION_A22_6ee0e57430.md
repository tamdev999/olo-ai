# X2 A22: verification of 6ee0e57430

**Result:** Fable's A22 is built on the frozen candidate `dd9ca4a8d4`, with the live evidence commit `e13229b29f` kept. Shared triage's otherwise valid `cannot_tell` with an empty or whitespace-only statement now opens work under the existing neutral statement, and the decision record says the wording was supplied by rule. Every other refusal stands, the prompt is unchanged, and the accepted answer is reused for an identical basis. Cases 116–121 are demonstrated. The live L2 answer, replayed offline through the same path, is refused on `dd9ca4a8d4` and decided on the candidate. Jev's observed run-to-run variation is written into the specification as a calibration obligation. The full Linux suite, the architectural checks and the isolation stub probe pass. One test outside A22's reach failed once under the full suite's load and passed on retry; it is recorded below, not fixed.

- **Candidate:** `6ee0e574309fdf07e08e37dbce3bf282a9aa4456` on X2, local, one commit on `e13229b29f`.
- **Date:** 2026-12-21 (UTC).
- **Spend and publication:** no live or paid model call. The L2 replay uses loopback services returning the replies recorded live. No production change and no real mailbox. Nothing was pushed or tagged.
- **Scope:** only what A22 needs.

## What changed

| Part | Where |
|---|---|
| Where triage's typed reply becomes the shared answer: a `cannot_tell` with no statement gets `CHECK` and is flagged `statement_by_rule` | `olo/discovery/deciders.py` |
| `SharedAnswer.statement_by_rule`. Discovery accepts the flag only on triage's own `cannot_tell` under `CHECK`; a judge claiming it for anything else is refused. "Work without a statement" is unchanged. The decision record gains `"statement_by": "rule"` only when the rule applied, so every other record is byte-for-byte as before | `olo/discovery/passes.py` |
| The record's description | `olo/discovery/evidence.py` (documentation only) |
| Cases 116–121 | `tests/olo/test_x2_a22.py` |
| Specification: A22 in section 6, after triage's three values; Jev's run-to-run variation as a calibration obligation in section 9; the verification row, Increment 6's list (the live verification marked done, L2 corrected by A22) and the amendments register in section 11 | `docs/olo/SPECIFICATION.md` |

Unchanged: the triage prompt (`olo-triage-shared/1`) and every request; the shape check, which still refuses a statement field that is missing or not text before discovery sees the answer; the reason requirement on a dismissal; the A13/A17 gate; and A21's isolation. `CHECK` names no gap and no business fact.

## Cases

All in `tests/olo/test_x2_a22.py`, through the real generative client against a loopback endpoint that records each request. Tests are named without their `test_` prefix. The answer used is the live L2 answer's form on a synthetic message.

| Case | Test | What it shows |
|---|---|---|
| 116. `cannot_tell`, empty statement | `116_117_cannot_tell_with_a_blank_statement_opens_under_the_neutral_wording[]` | One triage call. The work opens with statement `CHECK` and triage's own reason. Decider `triage`; the record holds the answer `cannot_tell` and `"statement_by": "rule"` |
| 117. The same, whitespace only | the same, `[ ]` and `[ \t\n ]` | As 116 |
| 118. `work`, empty statement | `118_work_with_an_empty_statement_is_still_refused_and_asked_again`, `118_only_triage_cannot_tell_may_carry_the_rules_wording` | Undecided: nothing written and no answer kept. The retry asks again and is decided, with no rule mark. A judge that claims the rule's wording for Jev's work, or for triage's work, is refused |
| 119. `cannot_tell` with a statement | `119_cannot_tell_with_a_statement_keeps_the_models` | The model's statement is kept, with no rule mark |
| 120. Statement field absent or of the wrong type | `120_a_missing_or_malformed_statement_field_is_refused` (absent, `null`, `0`, `[]`, an object) | Refused by the shape check. Nothing written, no answer kept |
| 121. A retry of 116 on an identical basis | `121_a_retry_on_the_identical_basis_uses_the_kept_answer` | Judged in full and stopped before the decision was written: one answer kept. The retry is decided from it, with no further call, and opened under the rule as in 116 |

**Run on the base first** (`e13229b29f`, whose code is `dd9ca4a8d4`'s): 116 and 117 (three runs) and 121 failed, each undecided with "work without a statement". 118, 119 and 120 passed, as the ruling expects: those refusals already existed. The second 118 test passed there only because the base's `SharedAnswer` has no flag to claim. Run log SHA-256 `273cd855d086eddf78e1286a1f493d5d7a82390d6f4ca791b46c0b0823ee325c`. All 12 tests pass on the candidate.

## The live L2 answer, replayed

`docs/olo/x2/l2_replay_6ee0e57430.json` holds the replay script, its SHA-256 and both runs. The conversation is the live harness's `gap_uncertain`: Alice has a gap and writes, "if that is still the plan, then that's fine". Loopback services returned the three replies recorded live for its second run (attempts 20–22 of `live_gap_matching_dd9ca4a8d4.json`), byte for byte:

- Alice's gap triage: `cannot_tell`;
- Jev: work 0.18;
- shared triage: `{"work": "cannot_tell", …, "statement": "", "reason": …}`, build `73542ed2c8053d571c85d712aa4ac397`.

| | `dd9ca4a8d4` | `6ee0e57430` |
|---|---|---|
| Requests Olo sent | Participant, shared and Jev, each equal to the one recorded live | The same |
| First decision | Undecided, "work without a statement" (L2 reproduced) | `opened`, decider `triage` |
| Work item | None | Statement `CHECK`; reason triage's own, as answered |
| Decision record | None | `work: true`, `by: triage`, `statement_by: rule`; triage's answers `cannot_tell`, `[]`, `low`; build `73542ed2c8053d571c85d712aa4ac397` |
| Second decision | Undecided again, after another shared triage call (three generative calls) | `not_owed`, with no further call (two generative calls) |
| Kept answers | Participant and Jev only | Participant, Jev and shared triage, each naming the model and its build |

Alice's own record holds her gap pass, as before; the shared record names no gap.

## Checks on the candidate

| Check | Result |
|---|---|
| Full Linux suite, from a checkout of `6ee0e57430`, 6 workers | 170 files, 3,273 passed, 0 failed, 2 skipped, 450.7 s; log SHA-256 `3b4516675bc173374ff2b07a08fd282c1b3e64f0d90520701c893b1fb45c708a`. One flaky file, see below |
| `check_removed`, `check_wording`, `test_build_checks` on the committed tree | 0, 0, 35 passed |
| ruff, code-health ratchet on the change | Clean; 0 blocking, 0 advisory |
| `scripts/check` | Exit 1 with the same seven failing checks (footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff, health) and the same 242 blocking health findings as `dd9ca4a8d4` |
| Core boundary (`check_core_diff.sh 6ee0e57430`) | OK: only `olo/`, `tests/olo/`, `docs/olo/` changed |
| Hindsight isolation stub probe | 15/15 PASS, `11_gap` included (`hindsight_isolation_stub_6ee0e57430.json`). A22 changes no request, so isolation is as at `dd9ca4a8d4` |

**Intermittent result, not A22's.** In the full suite, `tests/olo/test_x2_waits.py::test_content_the_owner_purged_is_never_fetched_back` failed once and passed on the runner's retry. After the owner's purge, the source was asked for content again (`own0`, `m1`, …), so the purge was not recognised that time. Under the suite's load the file took 66.7 s, against about 12 s alone. It did not recur in 20 isolated runs of the file, 10 on the candidate and 10 on `dd9ca4a8d4`, with retries off. A22 changes nothing the test exercises: the check is purge provenance (`olo/waits/missing.py`, `purged`), from the remediation at `66fac185a5`. Its cause is not established. One possibility is that the check compares two wall-clock readings, the purge's audit time and the content's ingestion time. This is recorded for whoever owns waits; it is not changed here.

## Jev's variation

Specification section 9 now carries the obligation. The calibration material measures the pinned Jev's run-to-run spread, and no threshold is set within it of where answers land, a dismissal threshold above all. A repeatability guarantee rests on the identical request (case 113), never on identical probabilities. This changes no ruling and no code.

## Obligations carried forward

Unchanged: Increment 6 (the clock's firing with cases 74–79, case 90's firing part, case 111 by firing and the firing record's precedence; the scheduled `tend`, `settle_owed` and `settle_by_rule`), the owner's commands, the labelled evaluation (now including Jev's spread), and X3/X4's "no speculative action". Added: the purge-provenance intermittent result above, beside the two recorded at `66fac185a5`.
