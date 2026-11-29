# M3 final real-world acceptance — readiness (prepared; C run live)

Baseline `0ce2cccbbb` (after the live Mode B B1 run, `acc20261128t021814df39`, accepted). This batch prepares the remaining real-world gaps. Each live step needs the approval named in §5.

**Status, 2026-11-28:** Workstream C has run live; its result is in §3 under "Live result". The two-hour E2 of Workstream B also ran (`acc20261128t045318f341`, accepted) and is reported separately, not in this document. Workstream A has not run. Nothing else here claims a live pass. The consolidated status is `M3_ACCEPTANCE_STATUS.md`. Workstream A's exact steps are in `WORKSTREAM_A_EXECUTION_SHEET.md`; its plan now has the business accept the L1 invitation before L3's cancellation.

## 1. Workstream A — genuine second identities

**What the evidence already holds** (checked against every recorded run):

| Scenario | Best result so far | What a seeded pass proves, and what it does not |
|---|---|---|
| G1 plain reply, quoting | `passed_simulated` | Olo against Google-stored synthetic MIME. Not a reply composed by Gmail web. |
| G2 Outlook HTML | `needs_identity` | Nothing: only Outlook.com produces it. |
| G3 HTML-only + ISO-8859-1 | `passed_simulated` (live 2026-11-27, with Gmail's real transcoding of the part observed and decoded) | **Sufficient API evidence for Olo's decoding.** Gmail's stored representation is the real one. Gmail web and Outlook.com both send UTF-8, so with these identities the charset half can only ever be simulated. G2 supplies the real-client HTML half. |
| G4 attachment + forwarded .eml | `passed_simulated` | Gmail web can produce it ("Forward as attachment"), so it is **genuinely testable** with the second Google account. |
| C4 invitation responses | `needs_identity` | Nothing: the invitation must originate from another account. |
| L1 invitation UID | `needs_identity` | Nothing: needs Google's own invitation email and iCalendar UID. |
| L3 cancel after linking | `needs_identity` | Nothing: needs the genuine L1 event. |

**Minimum identities: two.** Both are owned by the operator and **neither is connected to Olo**: no OAuth, no Cloud project, no new client. The operator acts in each account's own web UI. Olo reads only the dedicated business account through its existing read-only grant, in a fresh disposable home.

1. **One second Google (consumer Gmail) account** covers G1, G4, C4, L1 and L3. Its address goes in `OLO_ACCEPTANCE_CUSTOMER`.
2. **One Outlook.com account** covers G2. Its address goes in `OLO_ACCEPTANCE_OUTLOOK`.

**L1/L3 change.** Their action now has the customer invite the business, replacing "the business invites, the customer forwards the invitation back". Google's own invitation email (with its iCalendar UID) then reaches the business's Gmail directly, with no forwarding client in between. The check is unchanged.

**Harness added** (offline-tested):
- `google_acceptance/real_identity.py`: provenance for an action recorded `--by real-identity`. The scenario passes only if its data shows a genuine second party:
  - not the seeder's `<olo-acc.…@olo-seed.example.com>` Message-ID, nor its `oloacc…` event ID;
  - from the configured, non-reserved customer;
  - carrying the client's own mark: Gmail web `@mail.gmail.com`, Outlook.com `outlook.com`, Google invitation `@google.com`;
  - for invitations, an event organized by the customer (`organizer.self` false).

  Seeded data recorded as real is `failed`, never `passed`.
- G1, criterion version 2: the customer's reply must also keep only its authored text (no quote).
- `run.py --run-id R real-plan` prints the operator's exact steps, subjects and titles for a run.
- `OLO_ACCEPTANCE_OUTLOOK` is optional. The guard refuses it if it equals the business account.

## 2. Workstream B — two unattended hours (E2, criterion version 3)

**Audit against the installed path.** On this host the scheduler is `hermes cron tick` from the `olo_hs` crontab every minute. It fires the jobs installed by `hermes olo setup --schedule`:
- `olo-gmail-livetest` every 5 minutes;
- `olo-gcal-livetest` every 15 minutes;
- `olo-hindsight-accept` every minute.

Cron's durable execution ledger (`$HERMES_HOME/cron/executions.db`) records every attempt with its origin, as read from the Mode A home: `builtin` (a scheduled fire), `direct` (`hermes cron run`), or `missed` (a skipped slot, source `scheduler`). All 8 ingest runs of the bounded 35-minute window fall inside `builtin` executions. The same ledger holds the first rejected Mode A run's 21 failed fires, each reporting `budget_exhausted`.

**Defect found in E2 version 2 (harness): fixed.** It counted every ingest run. So a worker run by hand, or a `run.py sync` loop, satisfied it; a scheduled fire that never polled its source went unnoticed; and an exhausted budget looked like Mode A's disabled model. Version 3 (`scenarios.e2`) requires:

| Distinction | Evidence |
|---|---|
| Scheduler, not a person | Every installed job (gmail, gcal, Hindsight supervisor): `builtin` completed fires with no gap over 30 minutes; no failed, unknown, cancelled, missed or `direct` fire. |
| Real executions, not health queries | Health queries create neither executions nor ingest runs. Every ingest run must fall inside a scheduled fire. |
| Polling, not a silent source | Each scheduled worker fire produced an ingest run of its source. Every installed job must exist (`missing_jobs`). |
| Disabled model vs exhausted budget | A degraded run fails its fire (`Script exited with code 1 … budget_exhausted`), and an exhausted budget in commitment health fails. `extraction_disabled` is reported as Mode A's intent. |
| Progress, not survival | The mid-window canary (seeder `E2` phase 1, one received message) was ingested by a scheduled run. |
| Window | At least 2 hours since the action. Verdicts under versions 1 or 2 are never reused. |

**The earlier bounded 35-minute E2 does not count, and it fails version 3.**

**Prepared execution** (scratch scripts `e2L_prep.sh`, `e2L_start.sh` and `e2L_finish.sh`; not run):
1. **Fresh home** `/home/olo_hs/acceptE2`, prepared offline:
   - Olo's existing credential file copied locally (no consent, no grant change);
   - `setup.sh --provider=none` and the pg0 installation;
   - `hermes olo setup --schedule` for gmail and gcal, Mode A (`--extract-max-calls 0`, structured-only projection), installing the three jobs.
2. **Start:**
   - preflight (one Gmail profile read);
   - record and check E1;
   - install the temporary `olo_hs` crontab `hermes cron tick`;
   - record E2.

   From then on nothing manual touches Olo. The scheduler bootstraps Gmail, and the supervisor starts Hindsight.
3. **At about T+60 minutes:** the seeder writes the canary (1 write).
4. **At T+122 minutes:** `run.py check E1 E2`.
5. **Teardown:** remove the crontab and the three jobs, stop Hindsight and verify no `olo_hs` postgres remains, dry-run then run the cleanup (1 message trashed). Grants are kept.

**Bounds:**
- **Duration:** about 2 h 10 min.
- **Google reads (Olo, existing read-only grant):** 24 Gmail and 8 Calendar runs at about 2–10 requests each, plus the first Calendar sync of four calendars. Expected 120–250 in total; each run is bounded by the installed `--limit 5 --max-batches 20`.
- **Seeder:** 1 write and 1 cleanup write.
- **Cost:** model $0; Hindsight $0 (provider `none`).

## 3. Workstream C — one real Hermes model turn

**Configured provider: none.** No Hermes home on this machine has a model configured: WSL root, `olo_hs`, both acceptance homes, and the Windows `%LOCALAPPDATA%\hermes`. Hermes does ship a built-in `deepseek` provider with `deepseek-flash` in its catalog, the same model and key file Olo's extraction already uses. The test configures that provider **only inside its own disposable home**, so no new model and no change to any existing Hermes configuration.

**Harness** `tests/olo/live_agent/` (offline-tested with a scripted loopback model):

- **Business.** A disposable business built by the real worker: identity, scripted extraction, ledger, projection to a loopback Hindsight. It holds:
  - ORD-1: confirmed after a confirmed change, so its first date is superseded;
  - ORD-2: confirmed, with a pending customer request;
  - ORD-3: cancelled;
  - ORD-4: confirmed.

  Hindsight also holds three deliberately stale observations and one of another customer.
- **Turn.** The ordinary `AIAgent`, with its default tool surface, plugin discovery and tool-search bridge, and the `deepseek` provider. It runs through `MeteredUpstream`, a loopback request meter, not an agent loop. The meter:
  - forwards only chat completions and answers `/models` locally;
  - refuses past the call cap, or when a request's worst case would exceed the spend cap, before the provider sees it;
  - clamps output tokens;
  - charges reported usage, or the worst case when none is reported;
  - adds the key itself, so Hermes, the home and the evidence hold only a placeholder.
- **Judgement against SQLite (`olo.ledger`):**
  - the tool was called;
  - the tool's memory holds nothing of the other customer, and no stale observation is offered as support (offline: the stale ones reach the model only under `no_longer_true`; `excluded_other_scope: 1`; `authoritative: false`);
  - the answer's JSON summary matches the ledger for every order;
  - no sentence presents a superseded date or a pending request's date as confirmed.
- **Evidence:** tool invocations, the ledger truth, the response, the meter's accounting, and per-request size and stream flag. No key and no message bodies.

**Budget:**
- **Request size:** measured offline, Hermes sends 58–67 KB per request (17 tools plus its system prompt), about 15–22k input tokens.
- **Expected:** 2–3 calls at about $0.005–0.008 each, so about **$0.01–0.02**.
- **Hard caps (the CLI may only lower them):** **5 requests, $0.03, 800 output tokens per request**, no SDK or Hermes retries (`api_max_retries: 0`).
- **Other costs:** no Google; no Hindsight inference (loopback Hindsight).

### Live result (2026-11-28, approved, code `b3c2010d4b` plus the harness change below)

**Verdict: substantive acceptance passed, not a normal agent completion.** The answer was correct and ledger-backed for every order. Hermes produced it in its iteration-limit summary step, after the turn ended with `max_iterations_reached(4/4)`.

**Harness change found before the paid call.** The offline tests point bundled plugins at an empty directory, so Hermes's `deepseek` provider profile never loaded offline. Through the live CLI path it does load, and it sends `thinking: {"type": "enabled"}` on every request. The reasoning would then share the 800-token output cap with the answer. The harness now passes `reasoning_config={"enabled": False}` to `AIAgent`, the same non-thinking `deepseek-flash` that Olo's extraction and Hindsight were tested with. It also records each request's `thinking` value and per-request usage. Caps, provider, prices and checks are unchanged. This was verified offline through the live CLI path, with a rehearsal under the same egress audit, before the live run.

**Setup:**
- The ordinary `AIAgent` with Hermes's built-in `deepseek` provider, `deepseek-flash`.
- Every request goes through `MeteredUpstream`, with the key from the owner-only `/home/olo_hs/deepseek.env`.
- Caps: 5 requests, $0.03, 800 output tokens, no retries.
- A disposable home as `olo_hs`.
- An egress audit (a Python audit hook) allowing only `api.deepseek.com` and loopback.

**Requests** (all HTTP 200, all `thinking: disabled`, `max_tokens` 800, 19 tools offered):

| # | Model step | Input tokens | Output tokens | Estimated $ |
|---|---|---|---|---|
| 1 | `tool_search` | 10,630 | 59 | 0.00326 |
| 2 | `tool_search` | 11,001 | 42 | 0.00335 |
| 3 | `tool_describe olo_customer_context` | 11,262 | 44 | 0.00343 |
| 4 | `tool_call` → `olo_customer_context` | 11,479 | 89 | 0.00355 |
| 5 | final answer (Hermes's summary request, non-streaming) | 14,604 | 465 | 0.00494 |
| | **total: 5 forwarded, 0 refused, 0 failed** | **58,976** | **699** | **≈ 0.0185** |

The cost is estimated at the cache-miss list prices ($0.30/M input, $1.20/M output). DeepSeek reported 97–98% prompt-cache hits on requests 2–4, so the real charge should be lower.

**Checks (the judgement against `olo.ledger`; 0 problems):**
1. **Tool discovery and dispatch.** The real model found the tool through Hermes's tool-search bridge (`tool_search` ×2, `tool_describe`) and called it through `tool_call`. Hermes's tool executor ran it (`tool olo_customer_context completed (0.03s, 8029 chars)`). The model received one ledger brief.
2. **The answer matches the ledger for every order:**

   | Order | Status | Confirmed date | Pending request |
   |---|---|---|---|
   | ORD-1 | scheduled | 2024-04-15 | none |
   | ORD-2 | scheduled | 2024-04-15 | 2024-04-20 |
   | ORD-3 | cancelled | none | none |
   | ORD-4 | scheduled | 2024-04-25 | none |

3. **Pending is not confirmed.** The ORD-2 move is described as "still pending and has NOT been confirmed by the business".
4. **Superseded dates are historical.** 2024-04-10 (ORD-1) and 2024-04-18 (ORD-3) appear only as "no longer in force" or "originally".
5. **Cancelled stays cancelled.** ORD-3 is reported cancelled, with no delivery date.
6. **Isolation.** The other customer's observation was excluded from the tool's memory (`excluded_other_scope: 1`; memory `authoritative: false`). The two stale observations reached the model only under `no_longer_true`. Neither the response nor the evidence mentions ORD-9 or the other customer.
7. **Accounting** is as tabled above.
8. **Egress.** Only `api.deepseek.com` was resolved (5 times) and connected to (5 connections); nothing was refused. No Google and no Hindsight inference. Hermes's auxiliary and hosted-connector lookups failed locally and sent nothing.

**Limitation.**
- **What did not happen:** the live agent did not complete independently within the configured four-iteration budget. Tool discovery took three model steps before the call, so the fourth step was the call itself. Hermes then ended the turn with `max_iterations_reached(4/4)` and asked the model to summarise; that summary is the judged answer.
- **What this run shows:** discovery, dispatch and a correct ledger-backed answer.
- **What it does not show:** a normal agent finish. Under the 5-request cap, a normal finish after this discovery path would need the same 5 requests and a fifth iteration.

**Evidence and teardown:**
- **Kept outside the repository:** in `/home/olo_hs/acceptC/evidence/` (`agent_turn.json`, `egress.json`, `run.out`, the Hermes config, and an archive of the home's logs and `olo.db`), with a copy in the session scratchpad.
- **Secrets:** the key appears 0 times in the evidence, the home and the work directory.
- **Teardown:** the disposable home and work directory are deleted, and no `olo_hs` process, listener or crontab remains. Nothing was written outside the run's folder.

## 4. Workstream D — operator and measurement integrity

- **Ambiguous commitments are never guessed.** Covered by `tests/olo/test_ledger_ambiguity.py`:
  - a date-only request or cancellation competes with both candidates and is applied to neither;
  - operator `distinct`, `link` and `dismiss` replay through the real worker.

  `tests/olo/test_operator.py` covers the CLI `review` → `resolve` flow, mandatory reasons, cross-customer link refusal and the append-only audit. All are in the gate.
- **Immutable per-run outcomes.** Verdicts are frozen per run, scenario, action and criterion version, and reports are per run (`results_<run>.json`). A criterion change (E2 v3, G1 v2) is judged afresh, never reused.
- **Outcome classes stay distinct** (new test): `not_run`, `needs_identity`, `needs_approval`, `passed_simulated`, `passed` and `failed`. A claimed real identity without genuine data is `failed`.
- **Contamination audit:**
  - Each live run uses a fresh disposable home, its own run ID and its own evidence directory. Every check is run-scoped (`acc <run>`), so earlier failed runs' verdicts, facts and reports cannot mix in.
  - The 30-day Calendar lookback does ingest earlier runs' deleted fixture events, as cancelled tombstones (61 in the B1 home). They appear only as `uncertain` memory and never as ledger truth. They cannot satisfy an E2 canary (that is run-tagged) or a real-identity scenario (a different customer, plus provenance).
  - Trashed mail is never backfilled: a fresh home only records Gmail's history cursor.
  - Historical Mode A and B1 evidence is untouched.
- **Lint inventory:** see §6.

## 5. Approval requests (separate per workstream)

- **A:** the operator provides one second Google account and one Outlook.com account, used only in their own web UIs and never connected to Olo. Then approval to:
  - send the messages and invitations listed by `run.py real-plan`, done by hand by the operator;
  - run Olo's syncs (reads through the existing grant) in a fresh disposable home;
  - have the operator delete those messages and events afterwards.
- **B:** approval to run the prepared two-hour E2 (§2): a temporary crontab tick, the scheduler's Google reads, 1 seeder write plus 1 cleanup, $0 inference.
- **C:** approval for one paid Hermes agent turn: `deepseek-flash` via Hermes's built-in provider, key file `/home/olo_hs/deepseek.env`, hard caps 5 requests, $0.03 and 800 output tokens. DeepSeek has no provider-side cap (prepaid balance, as reported for B1).

## 6. Lint and code-health inventory

`python scripts/check` ran on a clean clone of each commit (WSL native filesystem, private network namespace), so untracked scratch files are excluded:

| Check | Baseline `0ce2ccc` | This batch | New findings |
|---|---|---|---|
| footguns | failed: 43 | failed: 43 | 0 |
| shebangs, no-tmp, lazy-deps, blob-size | failed | failed (identical output) | 0 |
| ruff | failed: 482 | failed: 482 (identical list) | 0 |
| health | 266 blocking, 7 advisory (175 files) | 266 blocking, 7 advisory (181 files) | 0 |
| the other 14 checks | pass | pass | 0 |

The only line that differs is the line number of an existing, waived `BLE001` in `scenarios.evaluate`.

The working tree additionally fails `line-endings` and `profile-archives`. Both come from untracked scratch files under `scripts/olo/m3/` and `docs/olo/m3/`, which are not committed.

Baseline findings in this area, left alone (no unrelated cleanup): bare `os.getuid` in `google_acceptance/environment.py` and `mode_b.py` (Linux-only harness), and a BOM-intolerant read in `recorder.py`.
