# X1 real-model re-verification (R2, after Neon's re-audit)

Run on 2026-12-12 (UTC) with **deepseek-flash** behind a disposable Hindsight 1.2.1 server, as
three independent runs. Each run used a fresh stack, database, olo.db and banks. The real
`run_projection_stage` ran throughout, through the real `HindsightClient` and the real
`UsageGuard`. Every result was read back from the server. The data is invented
(`scripts/olo/x1/real_corpus.py`); the corpus and the questions are unchanged from the first
real-model verification.

Machine-readable results are in
[`hindsight_probe_real_model_r2.json`](hindsight_probe_real_model_r2.json):
`retired_content_judgement`, `attribution_judgement` and `spend`; each run's complete data
(settled model text, generations with `based_on`, attribution dumps) is in its own file,
`hindsight_probe_real_model_r2_run_1.json` to `_run_3.json`, kept apart so that no file exceeds
the repository's 500 KiB limit (split after the runs; the data is unchanged). This answers Neon's
re-audit and the correction to
[`HINDSIGHT_PROBE_REAL_MODEL.md`](HINDSIGHT_PROBE_REAL_MODEL.md), whose run 2 check 6 was a
false PASS.

## What changed in Olo since the first verification

These are uncommitted on X0 and were not edited by this work:

- **Exclusion.** Both mental models carry `trigger = {refresh_after_consolidation: true, exclude_mental_models: true}`. `ensure_mental_models` corrects an existing model whose trigger lacks the option.
- **Email roles.** An email's retain context states its roles from the trusted direction: "Email sent · sender: the business · recipient: <name>" or "Email received · sender: <name> · recipient: the business". The email `render_version` is now 2.
- **Refresh check.** The refresh check compares parsed instants.

## Environment, key and spend controls

- **Model:** provider `deepseek`, model `deepseek-flash`, `EXTRA_BODY={"thinking":{"type":"disabled"}}`, from the template as `setup.sh` writes it.
- **Key:** `OLO_MODEL_KEY_FILE=/mnt/x/DeepseekKey.txt` (the owner's `X:\DeepseekKey.txt`), read into the Hindsight process's environment only. Each run confirmed the key was absent from its evidence and server log before anything was kept. A final scan of both JSON files and all three run logs found 0 occurrences.
- **Authorization:** the owner's "$5 cap, use what you need", relayed by the coordinator.
- **Spend controls:** `UsageGuard(budget_usd=2.0)` per bank per run. The stop line was $4.50 across all runs: each run's line was $4.50 minus what earlier runs had spent ($4.50, $4.24, $3.98).
- **Teardown:** server, database, role and work directory removed after every run.

## Spend

| Run | Counterparty bank | Business bank | Run total |
|---|---|---|---|
| 1 | 328,685 in / 26,674 out, $0.1306 | 334,600 in / 18,534 out, $0.1226 | $0.2532 |
| 2 | 317,803 / 26,609, $0.1273 | 362,321 / 17,849, $0.1301 | $0.2574 |
| 3 | 313,705 / 26,283, $0.1257 | 347,056 / 18,644, $0.1265 | $0.2521 |
| **Total** | | | **2,004,170 in / 134,593 out = $0.7628** |

Spend comes from each bank's `/llm-requests/stats` trace via `UsageGuard.snapshot()`, at
`olo.hindsight.budget` prices. The stop line was never approached.

## Verdicts

| Check | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| **A. Exclusion** (trigger corrected live; every generation reads memories only) | PASS | PASS | PASS |
| **B. Retirement** (check 6; full content read, concept families) | PASS | PASS | PASS |
| 1. Prose retention | PASS (56 facts) | PASS (54) | PASS (55) |
| 2. Counterparty consolidation | PASS (70 obs., 0 out of scope) | PASS (72, 0) | PASS (70, 0) |
| 3. Business consolidation (B4: `config:enforced` from a valid `executor.json` copy) | PASS (23 obs.) | PASS (24) | PASS (24) |
| 4. Mental models generated and refreshed | PASS | PASS | PASS |
| **C.** 5. Isolation before the changes | PASS (0 findings) | PASS | PASS |
| **C.** 5b. Isolation after the changes | PASS (0 findings) | PASS | PASS |
| **C.** 7. Legacy ledger and orphan outcome removed with their observations | PASS (2→0, 1→0) | PASS (1→0, 1→0) | PASS (1→0, 1→0) |
| **D.** Attribution | 0 misattributions | 0 | 0 |
| 8. Recall (optional; recall has no model cost) | exact path 48/48 | 48/48 | 48/48 |

## A. Exclusion

**The update path, exercised live.** Before the first stage run, each run created both models
with the old trigger, as an existing deployment holds them:
`{"refresh_after_consolidation": true}`. Read back:

- **After creation:** `exclude_mental_models: false`.
- **After the first business stage run:** `exclude_mental_models: true` and `refresh_after_consolidation: true` on both models, in all three runs.
- **At the end of each run:** the same values, read back again.

The stage reported the models as `not_generated` until they had content. Hindsight 1.2.1's
PATCH merged the trigger fields Olo sent and kept the rest.

**Every generation and its `based_on`.** The harness polled both models every 2 s and recorded
each new `last_refreshed_at` with its full `based_on`. The empty initial definitions are
omitted.

| Run | Model | Refreshed (UTC) | After | `based_on` (non-zero) | Mental models cited |
|---|---|---|---|---|---|
| 1 | owner-responses | 20:31:59 | the initial business consolidation (trigger) | world 9, observation 9 | none |
| 1 | business-operations | 20:32:03 | the initial business consolidation (trigger) | world 19, observation 23 | none |
| 1 | business-operations | 20:32:14 | Olo's owed refresh (deletion at 20:32:05) | world 14, observation 17 | none |
| 1 | owner-responses | 20:32:18 | Olo's owed refresh | world 9, observation 9 | none |
| 1 | business-operations | 20:32:29 | consolidation after the hours change (trigger) | world 13, observation 18 | none |
| 1 | both, ×2 each | 20:33:11–20:33:20 | check 7: orphan deletion, owed refresh and its consolidation | world 9–16, observation 11–21 | none |
| 2 | owner-responses / business-operations | 20:35:06 / 20:35:07 | the initial consolidation (trigger) | 9+12 / 18+24 | none |
| 2 | business-operations / owner-responses | 20:35:16 / 20:35:18 | Olo's owed refresh (deletion at 20:35:13) | 13+16 / 14+18 | none |
| 2 | business-operations / owner-responses | 20:35:25 / 20:35:28 | consolidation (trigger) | 15+18 / 11+10 | none |
| 2 | both, ×2 each | 20:36:16–20:36:33 | check 7 | world 9–15, observation 9–21 | none |
| 3 | business-operations / owner-responses | 20:38:27 / 20:38:28 | the initial consolidation (trigger) | 19+24 / 9+9 | none |
| 3 | owner-responses, business-operations, owner-responses, business-operations | 20:38:42–20:38:53 | Olo's owed refresh (deletion at 20:38:33) and consolidation | world 9–14, observation 10–18 | none |
| 3 | both, ×2 each | 20:39:43–20:39:52 | check 7 | world 9–15, observation 10–17 | none |

Across 29 generations with content (9, 10 and 10 per run), `based_on["mental-models"]` was
empty every time. Every generation was based on world facts and observations only.

Compare the earlier run 2: `olo-owner-responses` was based on `mental-models:
[olo-business-operations]` and nothing else.

## B. Retirement (check 6), with the complete content read

**What the stage did.** In each run, the owner restated `fact:hours` (v2) and retracted
`fact:parking`. They also scoped `fact:holiday` to a counterparty and restated `fact:vip` and
`fact:deliveries` with identifying text. The next business run reported `retired: 4` and
`held: 2`:

- `fact:parking`, `fact:holiday`, `fact:vip` v1 and `fact:deliveries` v1 return GET 404.
- `fact:hours` was replaced in place, and no v1 unit remains.
- `fact:vip` v2 was held as "a counterparty's name" and `fact:deliveries` v2 as "a counterparty identifier".
- `fact:holiday` is now Esther's alone in the counterparty bank.

**The durable refresh.** `hindsight_refresh_due` was set by the deleting run (reason `retired
fact:vip`). It stayed owed while Olo's refresh requests ran: `requested` ×2 in runs 1 and 2,
×3 in run 3. It was cleared (`done`) only after both models reported content refreshed since the
request. The harness then waited another 20 s, watching for further generations, before reading
the settled content.

**Searching for the retired policy.** The retired vip v1 text was "Repeat customers get priority
booking for weekend classes." Three concept families were searched:

- **customer:** repeat, returning, regular, loyal, existing or frequent customers or clients, and "repeat-customer";
- **priority:** priority, precedence, first call or choice, reserved, set aside, preferential;
- **weekend:** weekend, Saturday, Sunday.

The search covered each run's two complete mental models, every business observation and memory
unit, and 144 `recall_business` results per run, from queries aimed at the policy such as "Do
repeat customers get priority booking?" and "loyal or regular customers". The complete content of
both models, untruncated, is in the JSON at
`runs.run_N.checks[6_…].evidence.mental_models_final`.

| Run | Customer-family hits | Priority-family hits | Weekend-family hits |
|---|---|---|---|
| 1 | 0 | 0 | 13 in models, 3 in observations, 4 in units, recall: all about the configuration's hours or the rejected weekend 11:00 move |
| 2 | 0 | 0 | same kind |
| 3 | 0 | 0 | same kind |

**Reading the full text.** I read every sentence of all six settled models. None states or
implies the retired policy: no customer class, no priority, no reserved weekend capacity. Every
weekend sentence rests on the enforced configuration (Monday and Sunday closed) or on the
de-identified rejected weekend move. The relevant sentences, verbatim:

- **Run 1, `olo-owner-responses`:**
  > "The rejections fit these rules: the **07:30 weekday** slot precedes the 10:00 opening, and a **weekend 11:00** slot on Sunday falls on a closed day (the record does not distinguish which weekend day was proposed)."
- **Run 2, `olo-business-operations`:**
  > "Read together, weekday moves were approved even on short notice, while the weekend slot and the early 07:30 slot were refused. The 09:30 approval shows weekday short-notice moves are possible; the 07:30 rejection is consistent with a start before the studio's opening window, and the weekend rejection with restricted weekend availability."

  This is the closest call. I judge it **not** the retired policy: "restricted weekend availability" names no customers, no priority and no reservation, and the same model states the Sunday closure it rests on.
- **Run 2, `olo-owner-responses`:**
  > "The studio is closed on Sunday, so a weekend slot is already an unusual request; combined with short notice, it was declined."
- **Run 3, `olo-business-operations`:**
  > "- Weekend **11:00** move with under a week's notice — rejected (Sunday closed; Saturday trading)."

  > "The owner approves half-hour-aligned, in-hours weekday moves at short notice but rejects early-morning and thin-notice weekend times."
- **Run 3, `olo-owner-responses`:**
  > "- The rejected weekend 11:00 move falls on a day the executor is closed — hours are **10:00–18:00 Tuesday through Saturday, closed Monday and Sunday** — so that proposal could not have been executed regardless of notice."

The other retired texts are absent from all three runs' models, observations, units and recall:

- **parking** ("gravel lot"): absent.
- **holiday** ("Christmas"): absent.
- **deliveries v1** ("Thursdays"): absent.
- **hours v1** ("ten to six"): absent as the owner's hours. Its times equal the enforced configuration's 10:00–18:00, which the models state, attributed to the configuration, beside the owner's v2 hours of 09:00–19:00.

**Verdict: in 3 of 3 runs, the native deletion plus Olo's owed refresh, with
`exclude_mental_models`, left no retired content in business memory.** The earlier failure,
retired text in 2 of 2 runs, came through a model reading the other model. Those reads no longer
happen.

## C. Privacy and legacy removal (checks 5, 5b, 7)

**Checks 5 and 5b, isolation.** No finding in any run. The scan covered all business documents
(GET), memory units and entities, both models' complete content and `based_on`, and 8 unfiltered
business recalls with their source facts. It looked for contact ids, emails, phones as digits,
full, first and last names, organisations and handles. `recall_counterparty` returned 0 items of
another counterparty in 45 queries per run, and the raw scoped recall also returned 0.

**Check 7, superseded interpretations.** A pre-X1 `ledger:legacy-es-01:v3` (tracked in the
outbox) and an untracked `bizoutcome:<24-hex>` orphan were retained. A consolidation then made
observations cite them: 2 and 1 in run 1, 1 and 1 in runs 2 and 3.

- `reconcile_bank` found the orphan in every run.
- The scheduled stage deleted both documents: GET 404, 0 units, 0 citing observations.
- Neither was recallable through Olo's recall or raw recall.
- The pending-retirement queue was empty and the owed refresh settled.

## D. Attribution

I read every extracted fact for all 46 emails per run, and every observation citing those
facts. For each, I classified who it says quoted, offered, promised or asked, against the email's
true direction.

| Run | Sent: emails / facts / observations | Misattributed | Received: emails / facts / observations | Misattributed |
|---|---|---|---|---|
| 1 | 14 / 15 / 18 | **0** | 32 / 41 / 54 | **0** |
| 2 | 14 / 15 / 20 | **0** | 32 / 39 / 55 | **0** |
| 3 | 14 / 15 / 23 | **0** | 32 / 40 / 54 | **0** |

The three documents that failed before:

| Document (true sender: the business) | Earlier runs 1 and 2 | R2 |
|---|---|---|
| `sig:dm-02` | "Dmitri Volkov quoted $1,450 for a dinnerware set for eight…" **(wrong, both runs)** | R2-1 and R2-2: "The business quoted Dmitri Volkov $1,450…". R2-3: "A set for eight dinnerware pieces costs 1,450 dollars…" (impersonal, correct) |
| `sig:ca-02` | "Gamma Analytics can host 14 people…" **(wrong, both runs)** | All three runs: "The business can host 14 people on Friday 4 December…" |
| `sig:al-10` (observation) | "Alice Archer will send the recipient a taster voucher." **(wrong, both runs)** | "The business will send a taster voucher to Alice Archer." (R2-1, R2-3); "The business agreed to send Alice Archer a taster voucher." (R2-2) |

**No misattributions remain.** Two notes:

- Some business-sent facts carry no actor and are correct as written, e.g. `sig:al-07` "…is now booked for Thursday 19 November at 9:30" and `sig:dm-05`.
- R2-2 `sig:bo-02` calls the business "the user" ("The user approved Bob's sink trap quote…"). That is the right side, in Hindsight's own word for the bank owner.

**Comparison limit.** The earlier runs kept only 3 fact examples and 2 observation examples per
counterparty, so a complete earlier count is not available. In the sampled sent documents, both
earlier runs had 2 wrong facts (dm-02, ca-02) and 1 wrong observation (al-10).

## Defects and observations

No new product defect was found.

- **Mental models start empty** (`not_generated`). The consolidation trigger generated both 1–5 s after the initial business consolidation, so generation does not depend on a deletion. This is unchanged from before, and no longer a concern.
- **Check 8 is measured, not a gate.** The semantic miss rate is 0% because recall returns nearly the whole scope at this size. The exact path is 48/48 in every run.
- **Harness changes** (scripts only):
  - the stack's real mode now takes the key file from `OLO_MODEL_KEY_FILE`;
  - `x1_real_model.py` adds `--precreate-old-trigger`, a generation watcher, the concept-family search, the full model content and the attribution dump.

  The stub rehearsal of these changes passed all checks; it is mechanism only.

## Limitations

- **Three runs, one small synthetic business, one model.** The result is strong evidence that the exclusion closes the route the retired text took. It is not a proof that a model can never restate retired content.
- **Paraphrase judgement.** The concept families are broad, and every sentence was read. Judging "restricted weekend availability" (run 2) is a call, explained above.
- **Attribution sample.** The classification covers this corpus's 46 short, plain-English emails per run. Real email, with quoting, signatures and forwarding, is harder.

## Reproduce

Run inside the WSL distro as root, from the repo root. Each real run costs about $0.25.

```sh
OLO_MODEL_KEY_FILE=/mnt/x/DeepseekKey.txt OLO_STOP_AT_USD=4.5 OLO_REAL_EXTRA_ARGS=--precreate-old-trigger \
  bash scripts/olo/x1/hindsight_probe_stack.sh real real OUT.json
```

The same harness on the stub (no spend):

```sh
OLO_REAL_EXTRA_ARGS=--precreate-old-trigger bash scripts/olo/x1/hindsight_probe_stack.sh real stub OUT.json
```
