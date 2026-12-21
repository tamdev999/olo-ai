# X2: live verification of the gap triage and matching prompts at dd9ca4a8d4

**Result:** both prompts work against the real providers unchanged, and every property Olo guarantees held: 97 of 97 MUST checks passed.

- `olo-triage-participant-gap/1` and `olo-promise-match/2` were accepted, answered in the shapes asked for, and recorded with the build the provider reported.
- A gapped participant's uncertainty stopped dismissal.
- An unknown promise changed nothing.
- No gap reached Jev, the shared requests or the shared record.

**One new finding, L2 (open, not fixed):** on one message, the shared triage pass (`olo-triage-shared/1`, beside the prompts under test) once answered `cannot_tell` with an empty statement. Olo refuses that form, so it wrote nothing and the message stayed owed; the retry decided it.

**One observation for Fable:** live Jev gave 0.00 and 0.01 on byte-identical requests.

- **Candidate, frozen:** `dd9ca4a8d43947d46df733b0d7bbf6331902060c`, the one both Neon reviews passed.
  - Its tree was extracted with `git archive` and run unmodified. The 351 files under `olo/` and `tests/olo/` were compared with the commit's blobs.
  - Two Hindsight data files differ only in line endings, outside everything exercised here. Nothing else differs.
  - No tag was made.
- **Authorisation:** the owner's request of 2026-12-20 for bounded live synthetic verification. It named no figures, so the bounds were set here before the first call, as for the earlier runs:
  - 45 HTTP attempts to the generative provider;
  - 30 to Jev;
  - $0.25 in the generative client's own budget.
- **Used:** 2026-12-21, 00:33–00:37 UTC.
  - Generative: 18 model calls and 2 balance reads, 20 of 45.
  - Jev: 9 calls, 9 of 30.
- **Spend:**
  - generative $0.0046 at the specification's peak list price ($0.30 / $1.20 per million input / output tokens);
  - Jev $0.00012 at $0.021 per million input tokens;
  - about $0.005 in all.
- **Balances:**
  - Generative: $10.56 before and after (topped-up credit, USD; $0.01 resolution, so a spend this small does not show). **Not low; no alert is needed.**
  - **Jev: not readable.** TypeSafe's API has no balance endpoint, so the owner should check the console.
- **Unchanged:**
  - no implementation change and no calibration;
  - no real mailbox and no production access (not `olo_hs`, PG 5433, the production `olo.db` or the production Hindsight);
  - nothing pushed or tagged.
- **Keys:** read in-process by each client's own `read_key` from `X:\DeepseekKey.txt` and `X:\JevKey.txt`, never printed, logged or stored. The evidence file was scanned for both keys before it was written: 0 occurrences.
- **Evidence:** [`live_gap_matching_dd9ca4a8d4.json`](live_gap_matching_dd9ca4a8d4.json). It holds every attempt with its whole synthetic request, reply, timing and usage; the cases and their expectations, with the harness's hashes at each stage; every check, from the first run and the last; both ledgers; and what each run stored.

## What this shows, and what it does not

| | Established here | Not established |
|---|---|---|
| **Integration** | The real services accept Olo's requests for both prompts. Olo reads, checks, records and accounts for the answers, and refuses the one form it cannot use (L2) | That no other refused form exists |
| **Olo's guarantees** | Isolation, the dismissal gate, no unsupported change, the records and builds, on live answers | — |
| **The model's judgement** | Nothing beyond these few conversations: the expected answers met are observations | How often the model concludes, doubts, finds or misses on real mail. That is the labelled evaluation's |

The conversations are short, clear and written by the author of this verification, and most ran once. Their counts must not be read as an accuracy rate.

## Method

- **Path:** each conversation went through the worker's ingest and identity into a disposable database. Then one of two paths:
  - discovery with the real `model_judge`, using the real `JevClient` (`jev-1.16.0`) and the real `GenerativeClient` (`deepseek-flash`);
  - for writer cases, discovery by the typed double, then `settle_owed` with the real `model_promise_writer`.

  Gaps were made as the worker makes them:
  - a message known by its metadata alone, in a content-providing mailbox;
  - for the writer, a business message whose content wait ended unresolved after five definite absences under the approved policy. No model is involved in that.
- **Configuration:**
  - `https://api.deepseek.com` and `https://api.typesafe.ai`, each client allowlisting its own host alone;
  - one attempt per call;
  - generative `thinking` disabled, with a 1,024-token output limit.
- **Threshold set:** none was in force, so triage decided every question (U3). The exception is `jev_gate`, which put the test suite's fixed synthetic set (`t-synthetic-test-1`) in force in its own disposable database only, so that Jev *could* dismiss. That is not a calibration: no labelled material, nothing fitted, nothing kept.
- **Expectations fixed first:**
  - The cases, the scorer and the runner were hashed before the first call (cases SHA-256 `d2faec1471f3…`).
  - Two cases were added after seeing results, each with its expectation fixed and the harness re-hashed before sending (both hashes are in the evidence): `gap_uncertain`, because no reply had yet shown uncertainty; and `gap_uncertain_retry`, after L2.
- **The scorer is separate from the runner,** and was tried first against loopback services, spending nothing. When a gap was planted in one recorded Jev request, both A21 checks failed, as they should.
- **One check was reclassified after the first run,** and its first result is kept in the evidence. "Jev's probabilities are the same with and without the gap" was a MUST. A21 guarantees an identical request, not an identical live answer, so it became an observation (below). The request-identity check stays a MUST and passed.

## Results

| Conversation | Calls (generative / Jev) | MUST | Expected answers |
|---|---|---|---|
| `gap_work`: Alice has an item of her own and a gap; Bob, copying her, asks to move Saturday's delivery | 2 / 2 | 11 of 11 | 2 of 2 |
| `gap_thanks`: Alice, with a gap, only says thank you | 2 / 1 | 11 of 11 | 2 of 2 |
| `jev_gate`: an information-only notice from Bob copying Alice; once without her gap, once with it | 1 / 2 | 16 of 16 | 1 of 1 |
| `unknown_promise`: "as promised in my last message", after an unread business message | 2 / 0 | 9 of 9 | 1 of 1 |
| `no_change_across_gap`: a price list promised, an unread message, then a vague follow-up | 3 / 0 | 11 of 11 | 2 of 2 |
| *Added:* `gap_uncertain`, three runs: a reply that depends on the unread email | 6 / 3 | 28 of 28 | 2 of 2 decided runs |
| *Added:* `gap_uncertain_retry` | 2 / 1 | 11 of 11 | 1 of 1 |

All 27 calls returned HTTP 200 with exactly the requested fields, and all 18 generative calls finished normally. Each ledger settled each call at exactly the usage the service reported.

### What each property showed

- **Response compatibility:**
  - Every gap-triage answer had `same_matter`, a three-valued `work` and a `reason`.
  - Every matching answer had one entry per commitment and `unknown_promise`. It returned `commitments: []` when there was none to show.
  - Same-matter worked across the gap: in `gap_work`, Alice's pass named her own item (Jev 0.97 for it too).
- **Unknown promise:**
  - The matching pass, told of the gap, answered `unknown_promise: "yes"` with no commitments.
  - It was recorded in `commitment_unknown_promises` for Alice alone.
  - No commitment was made, kept, changed or taken back.
- **Uncertainty:**
  - On the reply that depends on the unread email, Alice's pass answered `cannot_tell` in all four live runs.
  - Each time its reason named the unreadable earlier email.
  - On the thank-you note it answered `no_work`.
- **Dismissal protection (A13, A17):**
  - Wherever the shared pass found no work and Alice's pass did not say `no_work`, the message was opened as work. The opened item carried the fixed statement "Check whether this message needs a reply." and reason "A participant pass did not conclude that nothing is needed."; this happened three times.
  - In `jev_gate` the control was dismissed by Jev alone (work 0.00, below the 0.1 threshold, no triage call).
  - With Alice's gap, Jev did not decide (work 0.01). Her triage pass was asked, and the message was dismissed only on her explicit `no_work` with its reason, decider `triage`.
- **Participant isolation (A17, A21):**
  - In every conversation with a gap, its reference reached exactly one request: Alice's triage request, or Alice's matching request.
  - No Jev request held a gap.
  - The shared Jev request was the same 1,014 bytes with and without the gap.
  - The shared decision records and work items name no gap. Alice's pass is recorded in `participant_evidence` under her alone.
- **Model build:** the provider reported a build (`system_fingerprint`) on all 18 generative replies, the same one throughout. It is recorded:
  - in each triage decision's evidence;
  - in Alice's `participant_evidence`;
  - in each extraction and matching outcome;
  - in each kept answer in `model_answers`.

  Jev reports its model version and no build, so Jev's records name the version alone.
- **Incomplete information:**
  - Neither unread business message recorded any commitment outcome (A10).
  - Across the gap, the vague follow-up left the price list `unchanged`, with `unknown_promise: "no"`: still open, its one version untouched.
  - Every commitment version is backed by a written assertion naming its own message.
  - A refused answer (L2) wrote nothing at all: no decision, item or participant record.
- **Validated answers kept (A16):** after L2's refusal, the retry reused Alice's accepted answer. Her gap pass was asked once.

## Finding L2 (open): a shared "cannot tell" with no statement is refused

In `gap_uncertain` run 2, the shared pass answered `{"work": "cannot_tell", "statement": "", ...}`. Its reason was that the message refers to an earlier email without restating the plan. U2 makes `cannot_tell` work, and work needs a statement, so Olo refused the answer as "work without a statement" (S2).

- **Effect:** the message stayed undecided and owed, nothing was written, and no answer was kept. The retry decided it.
- **Frequency:** once in four shared answers on that message, and nowhere else in this run.
- **Severity:** lower than L1, which recurred 8 times in 8. But nothing stops it recurring, and each recurrence costs a call and delays the message.

The prompt asks for a statement "if the business needs to act or reply", which a model unsure of that may reasonably leave empty. A correction would be either:

- a fixed neutral statement for a `cannot_tell` without one, as A13 already uses (`CHECK`); or
- prompt wording that asks for a statement whenever the answer is not `no_work`.

Either is a change to accepted behaviour and a new prompt or rule version, so it is reported here and not made in the frozen candidate.

## Observation for Fable: Jev is not deterministic at the second decimal

In `jev_gate`, the control's and the gapped run's shared Jev requests were the same 1,014 bytes. They went to the same version with the same token counts (582 in), yet the answers were work 0.00 and 0.01, and urgency 0.04 and 0.03.

- **Not a leak:** the request was identical, so nothing about the gap could reach Jev. A21 holds.
- **Case 114's limits:** its "shared evidence byte-identical with and without the gap, probabilities included" was shown with deterministic doubles. Live, it holds only when Jev repeats itself, which it need not. Shared evidence can differ between two decisions without any gap.
- **Calibration:** a threshold within a hundredth or two of where answers fall would see the same request land either side.

## Obligations carried forward

- **L2:** for a decision. Either a fixed neutral statement, or a prompt or rule change with a new version; then a live recheck.
- **Jev balance:** check the TypeSafe console, since it cannot be read through the API.
- **Labelled evaluation:** the gap prompts' judgement on real-like material. It includes Fable's measurement of extra calls from interaction dates (choice 2) and Jev's answer variance at the thresholds.
- **Unchanged:** Increment 6 (clock firing with cases 74–79, 111 and the firing record's precedence; scheduled `tend`, `settle_owed`, `settle_by_rule`); owner commands; "insufficient context never justifies speculative action" carried into X3 and X4.
