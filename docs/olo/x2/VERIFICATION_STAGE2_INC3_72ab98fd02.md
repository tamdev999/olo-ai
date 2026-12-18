# X2 Stage 2, increment 3 (model access): verification of 72ab98fd02

**Result:** decision B's model-access seam and the pinned Jev client are built, and Jev and generative triage replace discovery's typed doubles behind the accepted judging and statement-writing interfaces. Fable's I3 ruling (U1–U7) is built, with versioned threshold sets and a decision-evidence record. All twelve of Fable's verification cases are shown. The full Linux suite and the architectural build checks pass.

- **Candidate:** `72ab98fd02547d7bc3aa42116b186833ed2831d8` on X2, local. It is one commit on baseline `08e97ebb3d`.
- **Date:** 2026-12-17 (UTC).
- **Spend and publication:** no paid model call and no production change. Every model request went to a loopback endpoint on synthetic data. Nothing was pushed or tagged; `origin/X2` is unchanged at `08e97ebb3d`.
- **Jev's dismissal stays disabled:** no threshold set is in force, so Jev concludes nothing alone and triage decides every signal (U3).
- **Still excluded:** commitment writing, clock integration, scheduled discovery, preparation, executor changes and real-mailbox processing. `olo/executor/` is untouched.

## What was built

| Scope item | Built |
|---|---|
| 1. Provider-neutral generative client | `olo/models/generative.py`, the one model-access seam. A chat-completions request with a system and a user message, `max_tokens` and a JSON-object response format. The endpoint, model, key file, prices, budget and any provider-specific request fields come from configuration (`GenerativeConfig`); nothing in code names a provider (I11). The answer is checked against a typed shape (`olo/models/shapes.py`) |
| Endpoint, timeouts, retries | `olo/models/transport.py`: an allowlisted host, HTTPS except for a listed loopback host, no proxy, no redirect; a timeout per attempt; temporary statuses (429, 500, 502, 503, 529) and timeouts retried with growing pauses, `Retry-After` capped at 30 s |
| Key files | Owner-only regular files, a bare key or a named variable. The key is held in memory and sent only in the `Authorization` header |
| Output limits | `max_output_tokens` in every request. An answer cut off at it, blank, not JSON or not of the shape is refused, never repaired |
| Spending accounting | `olo/models/usage.py`: an append-only `model_usage` row per call, priced at the configured rates. When no usage is reported, or a reply was an error, the row carries a marked, conservative estimate. Per-day budgets refuse a call before it is sent if its worst case would pass them |
| 2. Jev client | `olo/models/jev.py`: a named version only (`jev-<major>.<minor>.<patch>`); an answer from any other model is refused. Endpoint allowlist (`api.typesafe.ai`, `api.us.typesafe.ai` by default), key file, and call and input-token budgets per day. Every question asked must be answered with its own type and a value in range, or the whole answer is refused |
| The generic questions | `olo/discovery/questions.py`: the four questions of section 6, each referring to the state by path. The state is exactly one request's context, so a participant's questions are asked on that participant's context alone (M2) |
| 3. Discovery integration | `olo/discovery/deciders.py`: `ModelJudge` and `ModelWriter` implement the accepted `Judge` and `Writer`. Each pass asks Jev first; a value strictly beyond a threshold of the set in force concludes its question; triage decides the rest in one call per pass (`olo/discovery/triage.py`). Selection and restatement are triage's alone |
| U1–U7 | `olo/discovery/evidence.py` checks every work and promise conclusion against its decider (`conclusive`), whoever built the answer; `olo/discovery/thresholds.py` holds versioned threshold sets and which is in force. The decision-evidence record (`decision_evidence`) is written in the decision's transaction |
| Existing behaviour | Informing, merging, reconsideration and safe stops are unchanged; the accepted suites pass unaltered apart from the typed double's evidence (Deviations, 1) |

## Fable's 12 verification cases

All in `tests/olo/test_x2_model_discovery.py`, through the real clients over HTTP to loopback endpoints, on messages settled by the worker.

| # | Case | Observed |
|---|---|---|
| 1 | No dismissal threshold in force: Jev's "no work" at any probability, 0.0 included | At 0.0, 0.01 and 0.3, as a typed answer: undecided, nothing written. Through the real judge, Jev at that probability concludes nothing; with triage failing, nothing is written either |
| 2 | None in force: triage's "no work" dismisses | Decision `no_work`. The record shows decider triage, set "none", Jev's probability (0.07), triage's reason, typed answer, model and prompt versions |
| 3 | Triage's "cannot tell" | Opens work; the record keeps the typed answer `cannot_tell` |
| 4 | A failed or malformed triage response | Undecided, nothing written, for: a 503 after retries; non-JSON content; a missing `work`; a value outside the three; an item it was not asked about; work with no statement. A later call decides it |
| 5 | A threshold in force: Jev dismisses only beyond it | Calibrated set (dismissal 0.1): Jev at 0.05 dismisses with no triage call, and the record names the 0.1 it passed. At exactly 0.1, triage decides. A forged Jev dismissal at 0.1, or one whose record omits the threshold or names set "none", is refused |
| 6 | Open work or a private match, with a threshold in force | Jev at 0.01 cannot dismiss: triage is told `jev_may_dismiss: false` and decides (no work; informed for the private match). A forged Jev dismissal is refused ("Jev may not dismiss this signal") |
| 7 | A Jev answer without a probability | As a typed answer: refused. From the service: the client refuses the answer, triage decides, and the record says Jev's answer was refused, with no values |
| 8 | A triage answer carrying a confidence number | Volunteered `confidence` and `probability` fields are dropped; neither figure appears anywhere in the record |
| 9 | Jev unavailable | Down (529 after retries), slow (timeouts) and over budget (nothing sent): triage decides, and the record says Jev was unavailable |
| 10 | After a Jev version change | With the set for `jev-1.14.0` in force, a judge on `jev-1.16.0` has no set: triage decides, the record says set "none", and a forged dismissal citing the old set is refused |
| 11 | A triage-dismissed signal on reconsideration | Dismissed on metadata; when the content arrives it is judged afresh (one new shared request) and opens work |
| 12 | The promise question follows 1 and 2 | With no low threshold, a typed Jev "no promise" at 0.0 is refused. Through the judge, triage is asked the promise and its "no promise" is recorded with Jev's 0.0 kept. With a calibrated set, Jev at 0.05 concludes it and triage is not asked |

## Isolation, recovery and budgets

| Case | Observed |
|---|---|
| Request isolation (M2, U6) | Alice's private candidate is in her participant Jev and triage requests and in no shared request. No probability any pass received (four distinctive values) appears in any later request, Jev or triage; triage is never shown a probability |
| Opening thresholds | Under a provisional set, Jev at 0.95 opens work (triage is not asked whether there is work, and still writes the statement); Jev at 0.001 dismisses nothing |
| Recovery | A 503 from triage is retried within the call and the signal decided |
| Generative budget | Over budget: nothing sent to triage, the signal undecided, only Jev's call in the ledger |
| Writer | Restatement through triage; a blank statement is refused, so the item stays blocked |
| Records | One `decision_evidence` row per decision; it, the usage ledger and both threshold tables are append-only |
| Client behaviour | 38 cases in `tests/olo/test_x2_models.py`: allowlist and HTTPS; key file forms and permissions; the key only in the header; no redirect; shapes; output limit; retries, timeouts and refusals; budgets before sending; pricing and estimates; Jev pinning and answer checks |

## Reproduction on 08e97ebb3d

`tests/olo/test_x2_dismissal_gate.py` uses only the judging interface the accepted increment already had. On `08e97ebb3d` both tests fail: Jev's "no work" was accepted with no threshold set in force (`decided` where `undecided` is required), and no decision recorded its decider (`no such table: decision_evidence`). Both pass on `72ab98fd02`.

With the conclusion check removed from `olo/discovery/passes.py`, nine of the new tests fail (cases 1, 5, 6, 7, 10 and 12, and the gate test), so the tests detect the rule.

## Checks on 72ab98fd02

| Check | Result |
|---|---|
| Full Olo suite, Linux, from a fresh clone detached at the full SHA and verified before running (6 workers) | 159 files, **2,965 passed, 0 failed, 2 skipped** (354.4 s); log SHA-256 `cb19528f1f8cdae8bfc46786c8b71a1007359ed3f57b450043b8e4d81babd7b2`, not committed |
| Committed tree: untracked files; `check_removed`; `check_wording`; `test_build_checks` | 0; 0 findings; 0 findings; 35 passed |
| `scripts/check --commit` | Identical to `8e82474d46`'s output apart from 15 more files counted (the new modules and tests): footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff (469) and health (242 blocking, 7 advisory) fail as before, all pre-existing |
| Ruff, `check_wording`, code health on the change | Clean; 0 blocking, 0 advisory |
| Provider names (I11) | None in `olo/models/`, `olo/discovery/` or the new tests |
| Core diff since `c24a7c713c` | Nothing outside the allowed Olo paths; `olo/executor/` unchanged |

## Preflight

Documentation read on 2026-12-17. Nothing live was called and no key was read.

| Item | Finding |
|---|---|
| Jev API | `POST https://api.typesafe.ai/v1/systemone`, bearer key; `model`, `state`, `questions` keyed by name, each with `type` (`noul`, `score`, `choice`, `box`) and `instructions`; answers keyed by name; `usage.input_tokens` and `output_tokens`. A regional endpoint, `api.us.typesafe.ai`, costs 1.1 times as much |
| Jev models | `jev-1.14.0` is current and not deprecated (the version the specification pins). `jev-1.16.0` launched on 2026-12-16 as a long-term model, supported to at least 2028-12-16. `jev-latest` still names 1.14.0; `jev-preview` names 1.16.0 |
| Jev price | $0.042 per million input tokens, output free. `jev-1.16.0` is $0.021 until 2026-12-31, then $0.042 |
| Jev limits | 64k tokens per request and 32k per question (262k with an opt-in header Olo does not send). Rate limits are per organisation, in tokens and requests per second, shown only in the console. 429 and 529 call for backoff |
| Jev billing | Whether refused or failed requests are billed is not stated |
| Generative provider (the one configured for Hindsight) | JSON-object mode only, no schema mode: Olo checks the shape itself. The current model reasons by default; that is set through `request_options`, never in code. Limits are on concurrency, not request rate. Off-peak prices are half of peak. 429, 500 and 503 are retried |
| Generative credential | The key file exists; only its size was checked. By the owner's standing rule it is used only in the Hindsight server's environment, so the worker's client may not use it without the owner's authorisation |
| Jev credential | No Jev key location is known. None was searched for |

## Needs live verification or owner access

1. **The Jev pin.** The specification pins `jev-1.14.0`. `jev-1.16.0` is newer, long-term supported and cheaper this month. Choosing between them is a decision for the architect or product owner; any threshold set is tied to the version chosen (U4).
2. **Jev's billing and rate limits:** the charged price, whether refused requests are billed and the organisation's limits need the console or an invoice. This is the existing outstanding decision on Jev's unobservable billing terms.
3. **Keys.** A Jev key file, and authorisation to use a generative key for the worker's client.
4. **The generative provider's billing of reasoning tokens**, and whether reasoning should be off for triage, set in configuration.
5. **Live behaviour.** One live run of each client against its real endpoint, with a small authorised budget, to confirm the wire formats read from the documentation.
6. **Quality and calibration.** Triage's and Jev's quality on labelled material, and the calibration material that any dismissal threshold needs. Who supplies it is unassigned.
7. **Outside providers.** Whether counterparty content may go to two outside model providers is an outstanding product-owner decision, needed before any non-test data is used.

## Deviations

1. **The typed test double states its evidence.** U1 requires a triage dismissal to carry triage's explicit "no work". The double in `tests/olo/test_x2_discovery.py` now attaches its own typed answer, with Jev "not asked". No assertion changed. The two existing tests of Jev dismissing where it may not still expect `undecided`.
2. **The answer types gained optional fields.** `SharedAnswer` has `promise` and `evidence`; `ParticipantAnswer` and `SelectionAnswer` have `evidence`. All default to none, so existing doubles keep their shape.
3. **The shared request says whether the business wrote the message** (`business_side`, from the signal's audience). A sent message's context names its sender's address, not the business, so the promise question needs this code fact. A promise answer on a message the business did not write is refused.
4. **Every low band needs calibration material.** Fable's U4 names the dismissal threshold. The same rule is applied to "not the same matter" and "no promise", so a provisional set holds only opening, attaching and promise thresholds.
5. **Jev opens nothing alone before a set is in force.** With no set, Jev's high probabilities are recorded but conclude nothing. A provisional set's opening threshold lets Jev open or attach work.
6. **Triage is shown no probability at all.** U6 forbids a participant pass's probabilities entering another request; the shared pass's are withheld from triage too.
7. **Triage writes every statement.** When Jev concludes there is work, triage is still asked, for the statement and reason, but not whether there is work. Jev spares a triage call only when its own dismissal settles every question of the pass.
8. **Urgency** is Jev's score when Jev answered, otherwise triage's level (low, normal, high, immediate).
9. **A change of threshold set while judging makes the decision stale** (W5): the record would otherwise name a set no longer in force.
10. **Configuration is parsed, not yet stored.** `GenerativeConfig` and `JevConfig` validate their settings where they enter. Keeping them in the worker's settings and building the clients for scheduled discovery belong to the excluded scheduled-discovery work.

## Outstanding integration obligations

Carried unchanged from the increment 2 acceptance: W8; X3's M6, E5, E2 and E7, M5, Bcc isolation in handoffs, and proposals keyed by item and version; E6; the integrated discovery run (scheduling by `decision_owed`, retries, restatement, the promise check on an upgrade, every wait for content ending, failed identity settlements counted as undecided); K3's single view; the three increment 2 obligations; provider neutrality (I10).

The "Jev and triage replace the typed doubles" obligation is met behind the interfaces. Same-matter quality on labelled material is still owed.

New from this increment:
- the model clients' configuration in the worker's settings, used by scheduled discovery;
- a calibration set and an approved threshold set before Jev may dismiss (U3, A5);
- the commitment writer reading the recorded promise conclusion (U7);
- per-decider miss rates and audit sampling of dismissals (I3);
- the live verification above.

The architect's decision on how a commitment to several participants is recorded, and the product owner's on whether backfilled mail may open work, remain open.
