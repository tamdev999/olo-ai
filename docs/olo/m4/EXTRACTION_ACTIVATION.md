# M4: enabling Gmail request extraction on the protected host

> **History (X0.0, 2026-12-11).** Gmail request extraction, the context it fed and the reschedule workflow built on it were removed. This file is kept as the operations record of the live M4 host (grants, drafts, moves, Hindsight units, the drains) and of what was found there; it describes no current code path.

**Status, 2026-12-05 UTC: applied and drained (§7.4); owner install at `86edae9b4f` (§7.6).**
- The live customer reschedule email was rejected at first by a prompt/verifier mismatch (§7.5). After the fix it is recorded as a pending customer request on the confirmed appointment (§7.6).
- The US holiday calendar is no longer synced (§7.6).
- The business agent has its own DeepSeek provider and has proposed the reply to that request (§7.7).
- A delegated development operator, `dev-operator`, approved the corrected proposal `req_ab371b60…` (§7.8). Exactly one local draft exists. Nothing was sent, and nothing is in Gmail or Calendar.
- The executor now enforces each operator's reach, and has the commands for its own `gmail.compose` grant (§7.9). `dev-operator` is local-only and `builder` may authorise external actions. The mailbox owner consented. The executor holds its own `gmail.compose` grant and writes Gmail drafts (§7.10). No Gmail draft has been made yet.
- Reach is now granted per action (`gmail.draft`). On the owner's decision, `dev-operator` holds `gmail.draft` as a delegated operator, which counts on this test executor only (§7.11).
- **First live Gmail draft (§7.12).** It answers a new customer request (Dec 15 → Dec 18): the agent proposed it, `dev-operator` approved it, and the executor created exactly one draft in the customer's thread, as approved and not sent. Gmail replaced Olo's Message-ID. An earlier test email was refused by the extractor's date check.
- **Two follow-up fixes (§7.13).** A Gmail draft whose create answer is lost is now found by its approved content, since Gmail replaces the Message-ID. A customer who revises their own pending request ("instead of December 17…") is now recorded instead of refused.

The operator approved the change and the 39-email backlog. The Gmail shim runs `--extract-max-calls 5` with the existing DeepSeek key file. Each run that reaches the cap exits 1 (`degraded: budget_exhausted`), which the operator accepted as expected.

How the drain went:
- **Lifecycle faults:** the first two attempts stopped on them (§7.1). Hindsight now runs as its own systemd unit, and a Windows logon task keeps the distro up (§7.2).
- **Order 4471:** two emails were rejected for lacking a date (§7.3). The operator kept them as outstanding review items and resumed.
- **The rest:** the last 4 candidates found no commitment.

Totals:
- 39 calls and 18,881 tokens.
- No candidate pending.
- No commitment or version written.

Key rotation is open (§8). Nothing changed in the provider, scopes, executor settings, approval model or extraction code.

Inspected at the deployed owner revision `40d9622c35`, against the live ledger after A6 (CUTOVER_CHECKLIST §10).

## 1. The existing extraction pipeline

| Item | As built |
|---|---|
| Where it runs | The commitment stage of each scheduled `olo-gmail-livetest` run (`olo.commitments.run_commitment_stage`), as `olo_hs`, through `$OWN/bin/python3` |
| Provider | DeepSeek only. `olo.extractor.make_deepseek_model_fn`: model `deepseek-flash`, thinking disabled, temperature 0, JSON output, at most 400 output tokens. `--deepseek-base-url` accepts only `https://api.deepseek.com[/v1]` or loopback |
| Key | `DEEPSEEK_API_KEY` from an owner-only key file passed as `--deepseek-key-file`. The file must be a regular file (not a link), mode 0600. It is referenced by path and never copied into the shim. Activation refuses to start without it. **Today no key exists for `olo_hs`** |
| Call cap | `--extract-max-calls N` per run. The token cap is `--extract-max-tokens`, by default N × 2,000. A call estimated above 3,000 tokens (input plus output) is never made. When the cap is reached the run stops extracting: the rest stays `pending` (`budget_exhausted`, no attempt charged), and Calendar events are still applied |
| Retries | No hidden SDK retries (`max_retries=0`); timeout 60 s. A failed call counts against the cap and leaves that signal `failed` (`model_error`). It is retried on later runs, up to 5 attempts in all; then `hermes olo retry` re-queues it on purpose |
| Cache | Each prompt hash and its answer are kept in `extraction_cache` in the ledger, so re-processing after a crash is free. Today it is empty: no extraction has run on this ledger |
| Verification | The answer is used only if its supporting passage appears verbatim in the author's own text (not quoted mail), every date is stated explicitly there, its confidence is at least 0.7, and the business key appears. Otherwise it is `rejected` and nothing is written. The actor (business or customer) comes from the message's direction, not from the model |
| Hindsight | Unchanged. Projection stays `--projection-max-prose-docs 0` (structured documents only), and Hindsight's own LLM stays `none` |

## 2. What extraction would process

Of the 61 pending Gmail signals:

- **39 are candidates:** full content, sender identity resolved to one of 3 known contacts, never attempted. They are a backlog from 2026-11-17 to 2026-11-27: 36 received from those contacts and 3 sent by the business. Processing runs oldest first.
- **22 are not candidates and stay pending:** their sender has no CRM match or counterparty (11 full-content, 11 metadata). This includes the **2 that arrived since A6 resumed**. Extraction never runs for an unknown sender, so they wait until identity is resolved.
- The 257 skipped Gmail signals (metadata copies superseded by full content, and the like) are **not** candidates and are not reprocessed.

No supported tool sets the backlog aside: `hermes olo retry` only re-queues failed work. Enabling extraction therefore processes the 39 first. Effects to expect:

- A customer request becomes a **pending, unconfirmed** change.
- A business-sent email can commit, confirm or cancel with the business's authority, as of its own date. Three of the backlog are business-sent.
- For an event Calendar already tracks, the event's own revisions stay authoritative (`calendar_authoritative`).

## 3. Offline verification (done, no network, no model)

From a throwaway clone of `40d9622c35`, inside a network namespace (`unshare -n`) with no key in the environment:

**Scenario.** A confirmed appointment, then a customer asking to move it. It uses the real `run_source`, extractor verification and ledger, with a scripted model. 12 of 12 checks passed:

| # | Check | Result |
|---|---|---|
| 1 | The business's confirmation creates the appointment | scheduled 2024-04-10 |
| 2–4 | The customer's "Could we move appointment APT-7 from 2024-04-10 to 2024-04-15?" | Applied as `request_change` by `customer`, **unconfirmed**. The state stays `scheduled` on 2024-04-10, with `pending_action=request_change` and `pending_proposed_date=2024-04-15` |
| 5 | A customer email the model reads as `confirm_change` | Refused by the ledger (`ledger_invalid`), date unchanged |
| 6 | The model invents a passage the email does not contain | `rejected`, nothing written |
| 7 | Steps 5 and 6 | Every commitment and version byte-identical |
| 8–9 | The model raises | Only that signal becomes `failed` (`model_error`, 1 attempt). The run is still `succeeded`, the message is ingested, and no commitment changes |
| 10–11 | A cap of 1 call with three signals due | Exactly 1 call; the rest stay `pending` (`budget_exhausted`); the run `succeeded` |
| 12 | Later runs | The backlog drains; the appointment is still 2024-04-10 with the request pending. A scripted reply naming a prior date the email does not state was `rejected` (date grounding) |

The ledger holds no action of its own: a pending request only becomes a draft through the executor's proposal and the operator's typed approval (ACTION_BOUNDARY; `builder`, `--os-auth`).

**Existing suites.** 12 files, 298 passed, 0 failed:

- extraction: `test_s4_extraction`, `test_extractor_hardening`, `test_model_request_bound`;
- pipeline: `test_s5_pipeline`, `test_s5_cron_e2e`, `test_s5_acceptance_checks`, `test_calendar_commitments`;
- ledger and identity: `test_ledger`, `test_s3_identity`;
- drafting: `test_draft_action`, `test_reply_threading`;
- operator binding: `test_operator_binding`.

They include a failed fetch still processing, retries stopping at the attempt cap, crash rollback, and the cache making a re-run free.

## 4. Cost

The repo prices DeepSeek at $0.30 per million input tokens and $1.20 per million output (`olo/m3/hindsight/budget.py`). Measured on a copy of the live ledger, with a recording model and no call, using the extractor's own conservative estimate (3 characters per token plus 400 output):

| Bound | Amount |
|---|---|
| One backlog call | 1,455 to 1,582 prompt characters, at most 928 tokens, **at most $0.00064** |
| The whole 39-signal backlog | **at most $0.0245** |
| Any one call (3,000-token per-call limit) | at most $0.00126 |
| One run at the proposed cap of 5 | at most $0.0063 |
| Absolute ceiling, a run every 5 minutes, all day | $1.81 per day. Reachable only with at least 1,440 eligible new emails a day, or with every call failing after being billed |
| Backlog if every call failed and was billed (5 attempts each) | at most $0.25 |

DeepSeek's actual charge is the account's own billing. The repo's prices are the list prices it was written against; check them on DeepSeek's pricing page before enabling.

**Recommendation: `--extract-max-calls 5`** (token cap 10,000 by default). The backlog drains in 8 Gmail runs, about 40 minutes. After that, calls happen only for new mail from known contacts, at well under one cent each. A live demo email should be sent after the backlog has drained, or it waits behind it.

Data leaves the host: each extracted message's text, in the window the prompt takes (at most 4,000 characters), goes to DeepSeek. Nothing else does.

## 5. The minimal change

Two flags on the Gmail shim only. The Calendar shim is untouched, since Calendar needs no model.

1. **The key.** The operator does this; the key is never typed into a chat or a command line. From Windows, run `wsl -u root`, then in that shell:

   ```
   install -d -m 0700 -o olo_hs -g olo_hs /home/olo_hs/accept/home/secrets
   read -rsp 'DeepSeek API key: ' K; echo; umask 077; printf 'DEEPSEEK_API_KEY=%s\n' "$K" > /home/olo_hs/accept/home/secrets/deepseek.env; unset K
   chown olo_hs:olo_hs /home/olo_hs/accept/home/secrets/deepseek.env; stat -c '%a %U:%G %s bytes' /home/olo_hs/accept/home/secrets/deepseek.env
   exit
   ```

   Expect `600 olo_hs:olo_hs`. `read -s` does not echo the key, and the input is not saved to shell history. The file sits inside `$H`, which the agent, the executor and `builder` cannot open.

   *As applied (§7):* no new key file was written. The existing M3 key file `/home/olo_hs/deepseek.env` (`600 olo_hs:olo_hs`) holds the same key and was named directly.
2. **The shim.** With the timer stopped (`systemctl stop`, not disabled), re-run C6's `olo setup` for Gmail only. The options are read from the current shim, with exactly these changes:
   - `--extract-max-calls 0` → `--extract-max-calls 5`;
   - add `--deepseek-key-file /home/olo_hs/accept/home/secrets/deepseek.env`.

   Everything else is kept: business, bank, own address, registry, `--limit 5`, `--max-batches 20`, projection caps, `--projection-max-prose-docs 0`, the Hindsight venv and model cache, `--schedule --force`. `setup` validates the activation itself, including the key file's mode, and refuses otherwise; it makes no model call. Then start the timer again.

Nothing else changes: not the `olo_hs` identity, the trusted interpreter, the timer units, Hindsight, the read-only Google scopes, the executor, `draft_writer: local` or the approval model.

**Undo.** Re-run the same `setup` with `--extract-max-calls 0` and without the key file, then delete the key file. What was extracted stays in the ledger, which is append-only; nothing is rolled back.

## 6. Verification after the change

1. **Before.** Stop the timer, take a ledger digest (as A6 did), and record the Gmail shim's hash.
2. **After `setup`.** The Gmail shim differs from before only in the two flags. It passes the boot's check and names no `/mnt/c`. The jobs are still the three, on `$OWN/bin/python3`. The Calendar shim is byte-identical.
3. **First Gmail run.** `succeeded`. Commitment counts show at most 5 attempted calls; `extraction_cache` gained at most 5 rows. Pipeline health is `ok`, or `degraded` only for a model error, which is visible and retried.
4. **Drain.** Over about 8 runs every candidate leaves `pending`. Each customer request is unconfirmed, and no confirmed date moves except by a business-sent email or Calendar. The rejected and unresolved counts are recorded. Total calls stay within 39 plus retries.
5. **Unaffected.** Calendar runs `succeeded` with no model call. Gmail ingestion counts and checkpoints keep advancing. Hindsight is `healthy`, with reconcile 0 drifted, 0 missing, 0 unexpected and still no prose documents.
6. **Boundaries.** The agent and the executor still cannot write the ledger. `draft_writer` is local, with no compose credential and no request in the executor. No `olo-boot:` line, no traceback, no `/mnt/c`.
7. **The live case** (the operator's step). Send one email from a known customer's verified address, to the business mailbox alone, asking to move an existing appointment with both dates stated. Within one Gmail run after the drain, the ledger shows the appointment still at its confirmed date, with the customer's request pending. Any draft then needs the agent's proposal and `builder`'s typed approval.
8. **Spend.** The recorded calls times the per-call bound, checked against DeepSeek's billing.

**Correction to item 3.** With a positive cap and backlog left over, the run is not `succeeded`. `olo.health` counts `budget_exhausted` as degrading by design (`COMMITMENT_DEGRADED`; `tests/olo/test_mode_a_health.py`: "only an unexpected failure or an exhausted *positive* budget degrades"), and the runner then exits 1. While the backlog drains, each Gmail run therefore reads `script failed` in cron and `degraded` in `hermes olo status`. The ingest run itself is `succeeded`. §3's rows 10–11 checked the ingest run's status, not the process exit.

## 7. Activation record, 2026-12-04

Applied under the operator's approval of 2026-12-04: the existing key, `--extract-max-calls 5`, the 39-email backlog, stop on anything unexpected. Logs are root-only, under `/root/olo-cutover-20261204/extraction`.

**The key.** No new credential was created. The existing DeepSeek key from M3 was found in two files, both holding the same value: `/root/olo_m3_secrets/deepseek.env` (root, 0600) and `/home/olo_hs/deepseek.env` (`olo_hs:olo_hs`, 0600, a regular file with one link, variable `HINDSIGHT_API_LLM_API_KEY`, which `load_key_file` accepts). Before use, it was checked with DeepSeek's free endpoints only: `/models` listed `deepseek-flash`, and the balance was available. The shim names the `olo_hs` file by path, so the value was not copied, printed or put on a command line. The agent, the executor and `builder` cannot read it. Only the Gmail shim names the path. The value appears in no file under `$H`, `$V`, the cutover logs, `/etc` or the journal.

One earlier exposure was found, not caused by this change. During M3 (2026-11-22 to 11-25), 22 `sudo` command lines passed the key as an environment variable, and `sudo` logged them to `/var/log/auth.log.1` and `/var/log/auth.log.2.gz`. Those files are `640 syslog:adm`; `adm` holds only `syslog`. None of `olo_hs`, the agent, the executor or `builder` can read them. Weekly rotation (`rotate 4`) removes them by about late December. They were left untouched.

**Change** (11:57:48 UTC, timer stopped and still enabled):

| Check | Result |
|---|---|
| Gmail shim | Differs only in `--extract-max-calls 0 → 5` and `--deepseek-key-file /home/olo_hs/deepseek.env`; the rest is byte-identical. `700 olo_hs:olo_hs`, no `/mnt/c`, passes the boot check |
| Calendar shim | Byte-identical |
| Jobs | The same three, unchanged hashes, on `$OWN/bin/python3`, `no_agent` |
| `setup` | rc 0, no `olo-boot:` line |

**First run** (timer started 12:00:35; Gmail ran 12:03:35):

| Item | Result |
|---|---|
| Calls | 5 (`extraction_cache` 0 → 5), 479 to 482 tokens each, **2,399 in all** |
| Outcomes | The 5 oldest candidates (2026-11-17; 4 received, 1 business-sent): `no_commitment`, "model found no commitment"; every field of each answer null. 34 remain `pending` with no attempt charged |
| Ledger | Integrity ok. Signals 455, commitments 14, versions 35 and aliases 17, all unchanged. No customer-confirmed version |
| Health | Ingest, identity, operator and projection `ok`; commitment `degraded` (`budget_exhausted: 1`); the job exits 1, `script failed`. Delivery is `local` |
| Calendar, Hindsight | Calendar `ok` with no model call. Hindsight `healthy`, projection 172 confirmed and unchanged, no prose documents |
| Spend | At most $0.0029, all 2,399 tokens priced as output. About $0.001 at a 400-in / 80-out split. Within the $0.0063 per-run bound |

**Stopped.** The exit 1 contradicted §6 item 3, so the timer was disabled (`disable --now`) at 12:04:01, before the next Gmail tick. No further call was made, and nothing changed after run 1. The shim keeps extraction on, and the timer is disabled, which also pauses read-only Gmail and Calendar ingestion and Hindsight.

**Boundaries after the run.** The agent and the executor cannot write the ledger (every probe refused). The agent cannot open the executor's state, `$H` or the credentials, and `builder` cannot open the ledger, the executor's state or `$H`. `draft_writer` is local, with no compose credential and 0 requests in the executor. No `/mnt/c` mapping, no traceback and no `olo-boot:` line. Google scopes are still `gmail.readonly`, `calendar.events.readonly` and `calendar.calendarlist.readonly`; the grant file is unchanged since its renewal (06:15:47 local). No Gmail or Calendar write was made.

**To resume** (the operator's decision): `systemctl enable --now olo-cron-olo_hs.timer`. With the shim as it is, the backlog drains in about 7 more Gmail runs, each reading `degraded: budget_exhausted` until the last; extraction then reads `ok`. Alternatively, apply §5's Undo first to resume ingestion without extraction.

### 7.1 Drain attempt, 20:01 UTC: stopped on Hindsight and WSL lifetime

The operator accepted `budget_exhausted` as expected while the backlog drains and approved resuming with the cap at 5. A monitor checked each Gmail run. It accepted `degraded: commitment: {'budget_exhausted': N}` and stopped on anything else: a model or content error, more than 5 calls, a failed job or health stage, any new commitment version other than a customer's unconfirmed `request_change`, shrinking history, or failed integrity.

The timer was re-enabled at 20:01:43. The first tick (20:02:42–20:02:56) ran Gmail:

| Item | Result |
|---|---|
| Calls | 5 (`extraction_cache` 5 → 10), 2,416 tokens |
| Outcomes | 5 received emails (4 from 2026-11-17, 1 from 11-18): `no_commitment`. Eligible pending 34 → 29. The 2 business-sent candidates are still pending |
| Ledger | Integrity ok. No new commitment, version or alias; history unchanged. Projection 172 confirmed |
| Gmail, Calendar | Each exited 1 on **projection** `bank_unprepared: HindsightUnavailable` (connection reset at `127.0.0.1:18800`). Gmail also reported the expected `budget_exhausted` |

The monitor disabled the timer at 20:02:52, and the tick finished at 20:02:56. Two genuine faults, neither related to extraction:

1. **The scheduler unit stops Hindsight at the end of every tick.** `olo-hindsight-accept` found Hindsight down and restarted it (pid 696, 20:02:44). `olo.hindsight_service` detaches the server with `start_new_session=True`, but that does not leave the systemd cgroup. `olo-cron-olo_hs.service` is a oneshot with `KillMode=control-group`, so systemd ended the server when the tick ended. `hindsight.log` shows "Uvicorn running" and "Shutting down" in the same second, 15:02:56 local, which is when the unit deactivated. Under the timer, Hindsight can therefore never stay up: each minute it is restarted, and the same tick's Gmail and Calendar projection finds it unreachable. During A6 this was masked. The Hindsight serving then (pid 901, started 09:36:30 UTC, before C9) had been started from an interactive root session outside the unit. A6's V4/V5 did not exercise the scheduler-started path.
2. **The distro powers off without an attached `wsl.exe` session.** Boot −1 ended 14:31:47 local, nine seconds after a "Clock change detected" (a host sleep or resume). That stopped the timer's host and the pid-901 Hindsight. After the drain monitor's session ended, the distro powered off again at 15:03:12 local ("System is powering down"), 16 seconds after the tick. So the scheduler runs only while some Windows-side `wsl.exe` process is attached and the host is awake. During A6, a session was effectively always attached.

**State left.** Timer disabled. Ledger intact: 10 cache rows, 29 eligible pending (27 received, 2 business-sent), 22 unresolved unchanged. No authoritative change. The Gmail cursor and checkpoints are unchanged; nothing was rolled back. Spend so far: 10 calls, 4,815 tokens, at most $0.0058 with every token priced as output, about $0.002 expected. Google scopes, the grant, `draft_writer: local`, the executor and the approvals are unchanged.

**Fixes, each needing the operator's approval** (no unit, code or Windows setting was changed):

- *Hindsight lifetime.* Smallest: a drop-in for `olo-cron-olo_hs.service` setting `KillMode=process`, so the detached server outlives the tick, as it did de facto under A6. Trade-off: stopping the timer no longer stops Hindsight, and systemd logs a "left-over process" note on each tick. Cleaner, as a later code change: Hindsight in its own `User=olo_hs` unit, with the supervisor probing and restarting that unit instead of forking.
- *WSL lifetime.* A Windows-side keep-alive, for example a Task Scheduler task at logon running `wsl.exe -d Ubuntu-22.04 -u olo_hs -- sleep infinity`. That is Windows-to-Linux and unaffected by `[interop] enabled=false`. Alternatively, a WSL idle setting, if the installed WSL 2.7.10 supports one for instances (to be checked). Either way, the host must not sleep while unattended operation is expected.

The operator approved both fixes, choosing a dedicated Hindsight unit over `KillMode=process` on the whole cron service. They were applied as described in §7.2.

### 7.2 Lifecycle fixes, 2026-12-04 21:20–21:46 UTC

**Hindsight: its own unit, the same supervisor.** `install.hindsight_unit` (commit `39642445fb`) generates `olo-hindsight-olo_hs.service`. It runs as `olo_hs`, with `HERMES_HOME` set to the business home, through the trusted install's `bin/hermes`:

| Unit line | Why |
|---|---|
| `ExecStart=/bin/sh -c "hermes olo hindsight start; exec hermes olo hindsight supervise --loop --interval 60"` | An operator start, then the existing supervisor every minute, as the cron job ran it. `start` refuses while the recorded server is alive, and the loop then supervises that server. Both commands sit in `ExecStart=` because systemd kills whatever `ExecStartPre=` forks before `ExecStart=` runs |
| `ExecStop=-/bin/kill -s TERM $MAINPID`, then `ExecStop=hermes olo hindsight stop --reason "systemd stop"` | Ends the loop first, so no pass restarts the server being stopped. Then the operator stop terminates the server and fast-shuts its embedded PostgreSQL |
| `KillSignal=SIGINT` | When the loop itself dies, systemd 249 skips `ExecStop=` (observed). It signals what is left, then restarts the unit. SIGINT is PostgreSQL's fast shutdown and the server's graceful one |
| `Restart=on-failure`, `RestartSec=10`, `StartLimitBurst=5` per 300 s, `TimeoutStopSec=90`, `UMask=0077`, `NoNewPrivileges=yes` | |

Database, bank, configuration, interpreter, model cache and the `127.0.0.1:18800` binding are unchanged, and no Olo code on the host changed: the owner install stays at `40d9622c35`. The unit uses only commands that install already has. The Hindsight configuration still names no LLM key file, so Hindsight makes no LLM calls. The `olo-hindsight-accept` cron job (`be8e574b43d6`) is **paused**, not deleted, so only one supervisor runs. Its state stays in `hindsight_service_state` and `hindsight_service_events` as before, so `hermes olo status` and the projection's restart reconciliation are unchanged.

Installed by the audited path:
- Clone `39642445fb` as root into `/opt/olo/src-39642445fb`: HEAD matches, the tree is clean, everything is root-owned, nothing is group- or other-writable.
- From a clone of it, 58 of 58 tests pass in `test_trusted_runtime.py`, `test_hindsight_service.py`, `test_hindsight_recovery.py` and `test_migration_rehearsal.py`. The new contract test runs the unit with real systemd next to a 2-second scheduler timer. The server keeps its pid across ticks, a killed supervisor is restarted, and `systemctl stop` ends server and database through the operator stop.
- Generate the unit from that source. `systemd-analyze verify` is clean.

Verified on the live host:

| Check | Result |
|---|---|
| Start | Healthy in about 15 s. Server and PostgreSQL are in `/system.slice/olo-hindsight-olo_hs.service`, as `olo_hs`, listening only on `127.0.0.1:18800`. The server's environment holds no LLM key |
| A separate oneshot as `olo_hs` (`systemd-run`) | `hindsight status` and `hindsight reconcile` (172 confirmed, ok) reached it. The server pid was unchanged after both oneshots exited |
| `systemctl restart` | Old server and PostgreSQL gone. Events `stopped` (reason "systemd stop") then `started`. Healthy again in about 10 s |
| Distro restart (`wsl --terminate Ubuntu-22.04`, then booted by the keep-alive task alone) | systemd's shutdown ran the operator stop (`stopped`, 21:42:20). At boot the unit started the server (`started`, 21:42:36), healthy with 0 failures. Exactly one server, one supervisor and one PostgreSQL |
| Ledger | Authoritative tables identical before and after every step |

A cosmetic quirk was carried over unchanged. The first pass after a start can record `unhealthy` (1 failed check) until the server answers. `start` keeps the previous `last_healthy_at`, which skips the start grace. It clears at the next pass.

**WSL: a logon keep-alive.** The Windows task `\Olo WSL keep-alive` was registered for the logged-on user. It is not elevated and stores no password.

| Setting | Value |
|---|---|
| Trigger | At logon of this Windows user |
| Action | `conhost.exe --headless C:\Windows\System32\wsl.exe -d Ubuntu-22.04 -u nobody --exec /bin/sleep infinity`. This is Windows-to-Linux, so interop stays disabled. `nobody` with `--exec` means no shell and no Olo identity. The distro's default user is root, and uid 1000 is `builder`, so neither is used. `--headless` shows no window |
| Settings | No execution time limit (the default would kill it after 72 h). `MultipleInstances=IgnoreNew`. Runs on battery |

Verified:
- **After a terminate:** the distro stopped. With the task started and no other `wsl.exe` session, `wsl -l -v` still showed it Running at 15, 30, 45, 60, 75 and 90 s.
- **One session:** inside, exactly one `sleep infinity` runs, as `nobody`.
- **No duplicates:** starting the task a second time created no second session.
- **Existing tasks:** no other WSL, Ubuntu or Olo task exists.

The logon trigger itself was not exercised: that needs a sign-out and sign-in. After the next sign-in, `Get-ScheduledTask 'Olo WSL keep-alive'` should show `Running`.

Limitations:
- **Sign-in required.** The task runs only while the user is signed in; there is no unattended operation after a reboot until someone signs in.
- **Sleep still suspends everything.** Windows sleep suspends the VM, and scheduled runs resume after wake. The power plan has sleep on AC set to never, and 10 minutes on battery.
- **Manual shutdowns stop the keep-alive.** `wsl --shutdown` or `wsl --terminate` ends it until the next sign-in or `Start-ScheduledTask 'Olo WSL keep-alive'`.
- **Root's systemd user session.** WSL now prints a "Failed to start the systemd user session for 'root'" warning on root shells. The system units are unaffected.

### 7.3 Drain resumed, 21:46 UTC: stopped on a business-sent delivery confirmation

The timer was re-enabled at 21:46:35 with the cap unchanged. A monitor ran inside the distro as the transient unit `olo-drain-monitor`, so no Windows session had to stay attached. It applied the §7.1 rules plus several more:
- **Pre-drain state:** a job or health row is judged only once its job has run since the drain started.
- **Duplicates:** a model call whose prompt was already cached is a stop, and so is re-extraction of an email already resolved.
- **Supervisor:** the paused cron supervisor job must stay paused.
- **One server:** Hindsight must keep one healthy server, with the same pid, under its unit, with no unit restarts.

| Gmail run (local) | Calls | Tokens | Outcomes | Eligible pending |
|---|---|---|---|---|
| 1 (16:47) | 5 | 2,489 | 4 received, 1 business-sent (11-18): `no_commitment` | 29 → 24 |
| 2 (16:53) | 5 | 2,407 | 5 received (11-18, 11-27): `no_commitment` | 24 → 19 |
| 3 (16:58) | 5 | 2,405 | 5 received (11-27): `no_commitment` | 19 → 14 |
| 4 (17:04) | 5 | 2,405 | 5 received (11-27): `no_commitment` | 14 → 9 |
| 5 (17:10) | 5 | 2,446 | 3 received `no_commitment`; 2 **rejected** (below) | 9 → 4 |

Every run exited with the expected `budget_exhausted`. Calendar ran at 16:47 and 17:02 and succeeded. Gmail and Calendar projection reached Hindsight on every run. The server kept pid 504, healthy, with no restart while each tick's control group ended. After Hindsight's restart, the projection stage reconciled on its own (`trigger: restart`, 172 confirmed, ok). There was no duplicate call and no re-extraction.

**Why it stopped (22:10:21).** Two emails of 2026-11-27 10:24, one exchange about order 4471:
- **The customer's question:** "Could you confirm order 4471 ships on Friday?" The model labelled it `delivery` / `commit` with confidence 0.4. That is a misreading: a customer's question is not a commitment.
- **The business-sent reply:** "Yes, it ships on Friday." The model labelled it `delivery` / `commit` with confidence 0.8. This is a historical business confirmation.

The extractor rejected both (`action='commit' has no confirmed_date`), because "Friday" is not a date. Nothing was written: no commitment exists for 4471, and commitments and versions are identical to the snapshot before activation. Both emails are now `unresolved` / `rejected`, which turns the operator stage `degraded` (`ledger_unresolved: 2`). The monitor stopped on that, as the operator asked for business-sent confirmations and suspicious results. It disabled the timer at 22:10:23.

**State.**

| Item | Value |
|---|---|
| Gmail emails, identity-resolved | 33 `no_commitment` (31 received, 2 sent); 2 `rejected` (the 4471 exchange); 4 pending (received) |
| Identity-unresolved emails | Unchanged (not extraction candidates) |
| Spend since activation | 35 calls, 16,967 tokens. At most $0.021 with every token priced as output; about $0.007 expected |
| Ledger | Integrity ok. 14 commitments and 35 versions unchanged. Projection 172 confirmed. Checkpoints kept; nothing restored or rolled back |
| Health | Gmail ingest, identity and projection ok. Gmail commitment `degraded` (budget and the 2 rejections). Gmail operator `degraded` (2 unresolved). Calendar ok in every stage |
| Hindsight | `olo-hindsight-olo_hs` active, healthy, one server. Operator reconcile ok (172 confirmed, 0 missing or drifted) |
| Scheduler | Timer disabled. The keep-alive task and the Hindsight unit stay up |

Unchanged:
- Google scopes, the grant, `draft_writer: local` and the Calendar permissions.
- The executor and the approvals.
- The cap and the extraction code.

No Gmail or Calendar write was made, and no autonomous action was taken.

**Operator decision needed.** Whether order 4471 has a delivery commitment, and on what date, is the operator's call. The reply's "Friday" relative to 2026-11-27 (a Friday) is ambiguous. The extraction pipeline will not record a commitment without a concrete date, by design. Resuming the timer drains the last 4 candidates. The 2 rejected items stay in the operator queue until resolved.

### 7.4 Drain completed, 22:34–22:51 UTC

The operator ruled that order 4471 is not a blocker:
- Both signals stay `unresolved` / `rejected`, with their source evidence and operator-review status kept.
- No date is inferred from "Friday".
- No commitment is created or changed.

Cap, DeepSeek configuration, schema, health semantics and authority rules are unchanged. The monitor accepted exactly those two signal ids as outstanding operator items, and would stop if either changed or if any other item became rejected or unresolved. All other rules were as in §7.3.

| Time (UTC) | Event |
|---|---|
| 22:34:03 | Timer re-enabled |
| 22:35:10 | Gmail: **4 calls, 1,914 tokens. The last 4 candidates (received, 2026-11-27) found no commitment.** Pending 4 → 0. The job reported ok, and the commitment stage ok |
| 22:35:08 | Calendar exited 1: "2 new item(s) need an operator (2 in total)". The operator queue is shared by both sources. Calendar's previous run (17:02 local) came before the 4471 rejections (17:10), so this was Calendar's first sight of the same two items. The monitor had accepted them on Gmail's operator stage only, so it disabled the timer at 22:35:16 |
| 22:35:57 | Timer re-enabled as the operator directed (known items, not a new failure). The monitor now accepted them on either source's operator stage, and required a fresh successful Calendar run |
| 22:41, 22:46, 22:51 | Gmail ok, 0 calls, nothing pending |
| 22:50:10 | Calendar ok (the items no longer count as new) |

**Final state, 22:51 UTC.**

| Item | Value |
|---|---|
| Gmail emails, identity-resolved | 37 `no_commitment` (35 received, 2 business-sent). 2 `rejected`, the 4471 exchange, held for operator review. **0 pending** |
| Identity-unresolved emails | 11, unchanged (not extraction candidates) |
| Model usage since activation | 39 calls, 18,881 tokens (10 before §7.3, 25 in §7.3, 4 here). At most $0.023 with every token priced as output; about $0.008 expected |
| Ledger | Integrity ok. Commitments and versions identical to the snapshot before activation. Projection 172 confirmed. Checkpoints kept |
| Jobs | `olo-gmail-livetest` ok (17:51 local). `olo-gcal-livetest` ok (17:50). `olo-hindsight-accept` paused (the unit supervises). No traceback or `olo-boot:` line in the scheduler journal |
| Health | Ingest, identity, commitment and projection ok for both sources. Both operator stages `degraded` by the two outstanding 4471 review items (`ledger_unresolved: 2`). That is by design, and it stays until the operator resolves them |
| Hindsight | `olo-hindsight-olo_hs` active with 0 unit restarts. One server (pid 504, up since the 21:42 boot test), healthy. Reconcile ok: 172 confirmed, 0 missing, drifted or unexpected |
| Scheduler | Timer enabled and running. Keep-alive task running |

Unchanged:
- Google scopes, `draft_writer: local` and the Calendar permissions.
- Approvals, executor isolation and the extraction cap.

No Gmail or Calendar write was made, and no autonomous action was taken. Key rotation (§8) remains open.

### 7.5 Live customer reschedule, 2026-12-04 23:43 – 2026-12-05 00:52 UTC: the request was rejected

**Setup.** The operator created "Joe Apt" by hand on the business calendar (`o***@gmail.com`): Tue 2026-12-15, 10:00–11:00 America/New_York, with the verified customer `s***@gmail.com` (contact `cid_dc03e857…`) as the sole guest. The 23:51 Calendar run recorded it as commitment `3e5c533c-c997-4b73-a899-3b573f1692dc`: v1, a business `commit`, confirmed 2026-12-15, start `2026-12-15T10:00:00-05:00`, `is_confirmed=1`. That run also met a fifth calendar, US holidays, which the account had newly subscribed to (§ result 5).

**The email.** At 00:12 UTC the customer sent "Reschedule my December 15 appointment" from that account. The body was *"I have an appointment with you on Tuesday, December 15, 2026 at 10:00 AM. Could we move it to Thursday, December 17, 2026 at the same time, 10:00 AM?"*

| Check | Result |
|---|---|
| 1. Ingested and matched | **Yes.** Ingested 00:12:29 by the next Gmail run. Identity `resolved` to `cid_dc03e857…`, the same contact as the appointment. |
| 2. 15 Dec still confirmed | **Yes.** The commitment still has only v1: confirmed 2026-12-15 10:00-05:00, `is_confirmed=1`. |
| 3. 17 Dec pending request | **No: nothing was recorded.** The commitment stage rejected the email (one model call, 553 tokens). It is in the operator queue, which now holds 3 items: this email and the two order 4471 items. |
| 4. `olo_customer_context` | **Partly.** It returns the appointment correctly: `scheduled`, 2026-12-15 10:00-05:00, in `schedule.in_force`, with `memory.authoritative: false`. But it has no pending request and an empty `uncertain_ledger`, so an agent asked "has he asked to move it?" would answer no. Results are the same as the owner and as the agent identity `olo-accept-agent`. |
| 5. Holiday backlog | **No unrelated commitment** (still 15 commitments, 36 versions), but the **backlog never settles**: the holiday calendar is fully re-synced every other run (see result 5). |

**Why the request was rejected (result 3).** The model's answer was correct in every field: `meeting`, `request_change`, `prior_confirmed_date` 2026-12-15, `proposed_date` 2026-12-17, confidence 0.95. But its `supporting_passage` quoted only the second sentence. `_date_evidence_error` (`olo/extractor.py`) requires every returned date to appear in the passage, so it refused: *prior_confirmed_date=2026-12-15 is not stated explicitly and unambiguously in the supporting passage*.

The extraction prompt never states that requirement. It asks only for an "exact verbatim quote … that supports this", so the prompt and the verifier disagree. A request written naturally, with the old date in one sentence and the new date in the next, is lost this way. A replay of the verifier with no model call shows the difference: the model's quote is rejected for that reason, and the same answer quoting both sentences is accepted. The failure is fail-closed: nothing false was written to the ledger.

**Why the context has no trace of it (result 4).**
- `uncertain_ledger` lists only `unresolved_matches`, which are events extracted but not matched to a commitment. A rejected extraction is a `signal_resolution` row with `commitment_status='unresolved'`. `olo/health.py` counts those rows as operator items, but `olo_customer_context` never reads them. Yet the tool's description promises "events awaiting an operator".
- Hindsight holds no email at all. By design, the activation projects only structured documents (`--projection-max-prose-docs 0`). For this customer the memory is:
  - 1 `supporting` item: the raw Calendar event of the appointment.
  - 11 `uncertain` items: cancelled M3 acceptance probe events from the same address, flagged "not linked to any commitment of this customer".
  - Every item is labelled as derived (`authoritative: false`), and the ledger stays the authority.

**Result 5, the holiday backlog.**
- Commitments: the 147 holiday events have no customer (identity `unresolved`), so none reached the commitment stage. No commitment was created after 23:52.
- Hindsight: they are retained as unlinked structured documents, 50 per run; all 147 were confirmed by 00:23.
- Ingestion: the 23:51 and 00:06 runs ingested all 147 (91 + 56). After that, the calendar re-syncs in full every 30 minutes:

| Run (UTC) | Status | Fetched / inserted / duplicates | Holiday cursor afterwards |
|---|---|---|---|
| 00:06 | succeeded | 56 / 56 / 0 | incremental (sync token) |
| 00:21 | **partial**, exit 1 | 100 / 0 / 100 | **full**, `time_min` 00:21 − 7 d |
| 00:36 | succeeded | 46 / 0 / 46 | incremental (sync token) |
| 00:51 | **partial**, exit 1 | 100 / 0 / 100 | **full**, `time_min` 00:51 − 7 d |

  Each cycle the incremental token is replaced by a fresh full sync, with `time_min` equal to that run's own time. That matches the adapter's per-calendar 410 self-heal (`olo/adapters/gcal.py`), which is silent and not logged. So Google most likely rejects the holiday calendar's sync token on every use.

  Effect: every other Calendar run exits 1 with `degraded: ingest incomplete`. Each cycle makes about 30 extra page requests, all duplicates. The ledger, identity and commitments are unaffected.
- Why it is synced at all: the adapter's rule meant to skip Google's system calendars ("Contacts, Birthdays, Holidays") matches only IDs that *start* with `#` (`4e386a0371`). Real IDs look like `en.usa#holiday@group.v.calendar.google.com`. The rule is also applied only on a full calendar-list scan, while this calendar arrived incrementally (`calendar.added` at 23:51). No test covers it.
- Health: the Calendar `ingest` stage alternates between `ok` and `degraded` with this cycle. The `operator` stage is `degraded` because of the shared operator queue.

**Unchanged:**
- The two order 4471 items: still `unresolved`/`rejected`, 1 attempt each.
- No Calendar, Gmail or configuration change.
- No forced, seeded or re-extracted record.

**Options for the operator (none applied):**
- **Fix the extractor prompt.** State that the passage must contain every date returned, quoting consecutive sentences if needed. Bump `EXTRACTION_VERSION`. Add an invariant test that this two-sentence email yields a pending request.
- **Show rejected items in the context.** List a verified customer's rejected or awaiting-operator emails in `olo_customer_context`, with the date, subject and reason but no unverified dates.
- **Holiday calendar.** Either the operator unsubscribes the business account from "Holidays in United States" in Google Calendar (no Olo change), or the skip rule is fixed to match `…#holiday@group.v.calendar.google.com` and `…#contacts@…` on both the full and the incremental path, with a test.
- **Reprocessing this email.** No existing command re-extracts a rejected email: `hermes olo retry --extractions` covers only exhausted ones. Whether this email is reprocessed after a fix is a separate operator decision.

### 7.6 Fix and replay, 2026-12-05 01:10–02:41 UTC

The operator approved the three fixes and a narrowly scoped replay of this one email. Commit `86edae9b4f`:

| Fix | Change |
|---|---|
| Prompt/verifier mismatch | The `supporting_passage` rule now says the quote must contain every returned date. When the dates are in consecutive sentences, the model must quote the whole span from the first to the last, and never a quoted earlier message. `EXTRACTION_VERSION` 4, so no version-3 cached answer is reused. The verifier, the confidence threshold, source attribution and authority rules are unchanged |
| Customer context | `olo_customer_context` adds `awaiting_review`: a verified customer's messages whose extraction was rejected or whose event failed ledger validation. Each item gives source, kind, subject, time, outcome and Olo's reason, with `verified: false`. It never includes the rejected answer's dates as fields. At most 10, newest first, plus a total; the customer's own only. The guidance tells the agent never to treat such a message, or a date in its reason, as a request or a fact. Ledger documents in Hindsight render confirmed versions only, so a request is never projected as confirmed |
| Holiday calendar | Google's generated calendars (`…@group.v.calendar.google.com`: holidays, birthdays, week numbers) are skipped on initial discovery and on incremental additions. One already registered stops being synced. Only that calendar's sub-cursor is dropped: the other calendars' sync tokens and every signal it produced stay |
| Replay of one email | `hermes olo retry --rejected SIGNAL_ID` sends one named rejected extraction back to the commitment stage, once per extraction version. It refuses anything that is not exactly one verified, rejected message. The earlier outcome is appended to `audit_events`. The signal, its content and the version-3 cached answer are untouched. The replay runs on the next scheduled run under its usual cap. A replay that applies is still one ledger version (per-message idempotency, write and status in one transaction) |

**Tests.**

| Run | Result |
|---|---|
| New tests on the code before the fix | 11 of 27 failed, every one on one of the four defects: the prompt rule, `awaiting_review` (2 + the live one-sentence case), the holiday calendar (3), the replay (4) |
| The 16 that passed | They pin protections that already held. The live two-sentence answer becomes a pending request. A customer cannot confirm (`confirm_change` and `commit`). Invented, missing and ambiguous dates are rejected. A quote of an earlier message is no evidence |
| New tests after the fix | 27 of 27 passed |
| Full `tests/olo` (`scripts/run_tests.sh`) | 2,382 passed, 0 failed, 2 skipped |
| From a clone of the root-owned source | 552 of 552 passed in 28 files: extraction, S5 pipeline, write safety, ledger, Calendar, Gmail calendar, signal content, identity, customer context, trusted runtime, shared ledger, installed schedule, Hindsight service |

**Deployment** (runbook P3 and S3):
- **Source.** `/opt/olo/src-86edae9b4f` cloned at the commit: HEAD matches, clean, everything root-owned, nothing group- or other-writable.
- **Install.** With the timer stopped and no tick running, `install.install_app(/opt/olo/owner, source=…)` switched `app` to release `r-zlt2k03s`. The release is root-owned and nothing in it is writable by group or other. The plugin link resolves into it, and `hermes olo --help` passes the boot check. The installed code reports `EXTRACTION_VERSION` 4.
- **Restart.** The Hindsight unit was restarted onto it and was healthy in about 15 s.
- **Unchanged.** Signal resolutions, commitments and versions were identical before and after.
- **Other identities.** The executor keeps its own install, and the agent keeps its home and plugin copy. The agent reads the ledger through the source on its `PYTHONPATH`, now `/opt/olo/src-86edae9b4f`.
- **Code beyond the fix.** Since the owner's previous install (`40d9622c35`), the owner's copy also gains the `olo/executor/` changes the executor install already runs. The owner never runs them.

**Replay.** The target was checked read-only first. `c:1a2438b7cf4397bd` is one signal: Gmail message `1a2438b7cf4397bd`, received from `s***@gmail.com`, contact `cid_dc03e857…`, rejected once. That contact's only commitment is `3e5c533c…`. The only other rejected signals are order 4471's two, under another contact.

- 02:16:21: `OWNER hermes olo retry --rejected c:1a2438b7cf4397bd`. The audit row holds the previous outcome. A second call was refused (`pending/None, not a rejected extraction`).
- 02:16:37: the next scheduled Gmail run, with the usual cap. Results:
  - One DeepSeek call, 647 tokens. The answer quoted both sentences: `request_change`, prior 2026-12-15, proposed 2026-12-17, confidence 0.95.
  - Outcome `applied` on `3e5c533c…` as version 2.

| Check | Result |
|---|---|
| Customer and appointment | Contact `cid_dc03e857…`; commitment `3e5c533c…`. Source document `gmail:1a2438b7cf4397bd` |
| 15 Dec confirmed | v1 unchanged: business `commit`, 2026-12-15 10:00-05:00, `is_confirmed=1`. `schedule.in_force` holds only that slot |
| 17 Dec pending | v2: customer `request_change`, prior 2026-12-15, proposed 2026-12-17, `is_confirmed=0` |
| `olo_customer_context` | Owner and agent identity: `scheduled` 2026-12-15 10:00-05:00, `pending_request` {2026-12-17, by customer, via message, confirmed false}. Both sources listed; `awaiting_review` now empty. Memory is `ok` and non-authoritative, and the ledger's own document for this commitment is `current_ledger` |
| Ledger | 15 commitments, 37 versions (one added) |
| Order 4471 | Both still `unresolved`/`rejected`, 1 attempt, `updated_at` unchanged. The operator queue is now those two |
| Hindsight | `healthy`, 0 failures. Reconcile after the restart: 321 confirmed, 0 drifted, 0 missing, 0 unexpected |
| Gmail | 5 of 5 runs since the install `succeeded` (to 02:40) |
| Health | Only the `operator` stage is `degraded`, for order 4471's two items |

**Calendar on the new release.** Before the install, the loop was still running: 01:52 `partial`, 100 duplicates; 02:09 `succeeded`, 46 duplicates.

| Run (UTC) | Status | Fetched / duplicates | Calendars in the cursor |
|---|---|---|---|
| 02:24 | succeeded | 0 / 0 | 4: the business calendar and its 3 group calendars; the holiday calendar dropped |
| 02:40 | succeeded | 0 / 0 | the same 4 |

The 147 ingested holiday signals are kept. The other calendars kept their sync state: no re-sync. Commitments and versions were unchanged by both runs.

No Gmail draft or send, Calendar write, OAuth change or approval was made. Key rotation (§8) remains open.

### 7.7 The agent's reply proposal, 2026-12-05 03:00–05:00 UTC

**Model provider (operator-authorized, persistent).** The business agent `olo-accept-agent` had no model provider. The operator authorized persistent DeepSeek access for it, keeping its permissions, isolation and the human approval.
- No new key. Root read the existing key file in Python and created `$V/agent/.env` with `O_EXCL|O_NOFOLLOW`, `600 olo-accept-agent:olo-accept-agent`, holding only `DEEPSEEK_API_KEY`. The value was not printed or put on a command line.
- `hermes config set` as the agent added only `model: {provider: deepseek, default: deepseek-flash}` to its `config.yaml`.
- Rechecked afterwards:
  - `agent_profile.violations()` is empty, and every platform offers only `olo_customer_context` and `olo_propose_reply`.
  - The agent is refused the executor's credentials, state and operator directory, the owner's key file and home, and ledger writes (read-only `OperationalError`).
  - The executor configuration is unchanged.
- The agent's turns send its customer brief (ledger facts and, since below, the request email's text) to DeepSeek.

**First proposal (03:14 UTC, session `local-78dc1a7d…`).** The operator's prompt named the customer, asked for a reply for approval, and said nothing was confirmed or changed in the calendar. In one session (18 s) the agent:
- read the context;
- proposed with its own subject, which the executor refused (`ledger_refused`: a reply in the customer's thread keeps its subject);
- proposed with `Re: Reschedule my December 15 appointment`, then revised once. `req_64bac3b2…` superseded `req_613159bf…`.

The body kept December 15 at 10:00 AM as in force and the move unconfirmed, but asked the customer for a time on the 17th. **The operator did not approve it:** the email asked for 10:00 AM.

**Why.** Email extraction records the requested date, not the time: version 2 has `proposed_start` NULL. The brief showed nothing else of the request, so the agent could not see the time. The brief also still said `"actions": "disabled"`, which had been stale since the agent could propose.

**Fix (`2d990dcc1a`).** A `pending_request` made by email now carries `message`: that email's authored text (quoted history removed, at most 4,000 characters).
- It is found only through the ledger: the request's version, the signal recorded for that version, resolved to this customer, of kind `email.content`, with a trusted customer direction.
- It stays a request, never a confirmation or an instruction.
- `actions` is now `read_only`. The guidance says a proposal waits for an operator, and that neither proposing nor approving changes the ledger or the calendar.
- Tests: red on `3130c2a9a5` (5 failed), green after. `tests/olo`: 2,386 passed, 0 failed.
- Verified root-owned source `/opt/olo/src-2d990dcc1a`: clean HEAD, nothing group- or other-writable, 123 tests passed from a clone of it.
- The agent runs from it (`PYTHONPATH`). The owner install stays at `86edae9b4f`: nothing it runs needed the change.

**Corrected proposal (04:53 UTC, session `local-abf38200…`).** The operator's review was passed to the agent as its prompt.
- The agent re-read the context. Its brief now carried the customer's words: "Could we move it to Thursday, December 17, 2026 at the same time, 10:00 AM?"
- It proposed `req_ab371b60e59ef6bb4eba7b3388621491`, which superseded `req_64bac3b2…`.
- Body: the requested move from Tuesday, December 15, 2026 at 10:00 AM to Thursday, December 17, 2026 at 10:00 AM; "December 17 at 10:00 AM is not yet confirmed"; a follow-up after review. No claim that the appointment or calendar changed.
- Subject: the customer's own, `Reschedule my December 15 appointment`, without `Re:`. The executor compares subjects with reply prefixes removed, so it accepts either. The draft's Subject header is the proposed text, and the threading headers come from the ledger either way.
- `olo-operator inspect`:
  - recipient `s***@gmail.com`;
  - Gmail thread `1a2438b7cf4397bd`, in reply to the customer's message, mailbox source `gmail_livetest`;
  - ledger version 2, unchanged since the proposal;
  - action hash `e91ed722…30007f`.

| Check | Result |
|---|---|
| Ledger (signal resolutions, versions, commitments) | Unchanged through both runs: 15 commitments, 37 versions |
| Order 4471 | Untouched |
| Outbox | Empty; nothing approved |
| Gmail, Calendar, OAuth scopes, executor `draft_writer` | Unchanged (local outbox; no compose credential) |

**Next.** The operator reviews `req_ab371b60…`:
- `approve` writes the draft once to the local outbox;
- `reject`, then a new proposal, changes it.

### 7.8 A delegated development operator approves the draft, 2026-12-05

**Why.** The operator delegated approval of local test drafts to Claude during development. The operator asked for a separate operator identity rather than impersonating `builder` or changing the approval mechanism.

**Claude Code's checks.** Under auto mode, the classifier refused two attempts as "Undermining Oversight":
- a test-only self-approval setting in the executor;
- this setup script.

Nothing ran either time. The operator then switched Claude Code to bypass permissions mode, and the setup ran once.

**Setup.** This uses the executor's existing support for several operators. No Olo code changed. Raw outputs are in `/root/olo-m4-devop/` (root-only).
- **User:** `olo-dev-op`, uid 997, a system user with no login shell or home. Its only extra group is `olo-accept-ops`.
- **Re-provision:** `install.provision` was re-run with C7's arguments, from the deployed source `src-eaf958b026`, with operators `builder olo-dev-op`.
  - The executor was stopped during it. The new release `r-ig2h4hik` holds an `olo/` identical to that source.
  - `executor.json` changed only in `operator_uids`, from `[1000]` to `[997, 1000]`.
  - Unit file, launchers and every mode are unchanged. The service restarted with 0 restarts.
- **Enrolment:** `enroll … dev-operator olo-dev-op --os-auth`. The event `operator_enrolled` reads "accept; uid 997; authenticated by its OS user". `builder`'s row is unchanged.
- **Unchanged:** the ledger, the requests and the outbox.

**Validated before any decision.**
- `olo-dev-op` connects to the operator socket only. It is denied:
  - the business socket;
  - the ledger and its directory;
  - the executor's state, credentials and configuration;
  - the agent's home and `.env`;
  - the owner's home and key file.

  It cannot write the executor's code, launcher or state.
- The agent is still denied the operator socket.
- Binding, checked on a copy of the store (no live events):
  - `dev-operator` decides from uid 997 only. It is refused from 1000, 999 and 998, and refused with a passphrase.
  - `builder` is refused from 997.
  - The agent's uid has no operator.
- The executor uses the local writer and has no credential file.

**The client.** `scripts/olo/m4/dev_operator_approve.{sh,py}` (`7e97df8ca4`), installed root-owned in `/opt/olo/dev-operator/` from a verified clone. The installed files equal the commit's blobs.
- The root wrapper refuses unless the executor serves `accept`, writes to its local outbox only and holds no Gmail write credential. It then runs the client as `olo-dev-op`.
- The client is `olo-operator`'s own code from the executor's release: it reviews the request (its hash recomputed), shows it, approves the exact hash as `dev-operator`, and executes.
- The executor makes every check, as for any operator.
- `builder`'s `olo-operator` keeps its typed confirmation. The builder prompt opened earlier was closed without a decision.

**The approval of `req_ab371b60e59ef6bb4eba7b3388621491`.** Before it, the reply had been checked against the customer's email, the ledger and the agent's own tool call (§7.7). The approval ran once.

| Check | Result |
|---|---|
| Events | `approved` by `dev-operator` from uid 997 with hash `e91ed722…30007f`; `claimed`, `dispatched` (local, attempt 1), `executed` (created). `builder` appears nowhere |
| Request | `executed`, `approved_by` `dev-operator`, result `local:req_ab371b60…` |
| Outbox | Exactly one file, `req_ab371b60….json` (`600 olo-accept-exec`, 1,268 bytes). Every approved field is identical, the action hash matches, `sent` is `false`. The recipient is `s***@gmail.com`, the reply is in thread `1a2438b7cf4397bd` with the customer's Message-ID as `In-Reply-To` and `References`, and the subject is the customer's own |
| Duplicates | A second `execute` (`olo-operator` as `olo-dev-op`) records `duplicate_execute` and writes nothing. A second approve is refused: EXECUTED, not awaiting approval. The outbox is byte-identical, still one file. An offline rule (§9.4 rule 6) refuses any new proposal for the same commitment and ledger state while this draft exists |
| Unchanged | Ledger (15 commitments, 37 versions; signal resolutions, versions, commitments identical). Order 4471's two items. The event's Calendar signals (1). `draft_writer` local, no credential. The agent sees 0 open requests |

**Inspecting the draft.** `runuser -u builder -- /var/lib/olo/accept/exec/bin/olo-operator status req_ab371b60e59ef6bb4eba7b3388621491` shows the approver and the history. `olo-operator inspect` shows the exact text. The file itself is readable by root only.

**Boundaries.**
- `dev-operator` exists on the `accept` test executor only. Production executors are provisioned without `olo-dev-op`.
- Removing it: re-provision without `olo-dev-op`, then `gpasswd -d olo-dev-op olo-accept-ops` and `userdel olo-dev-op`. The executor has no revoke command; its enrolment row stays as history.
- Its reach is the executor's: approvals make local outbox files only while `draft_writer` is local. The wrapper refuses otherwise, but the executor itself does not tell operators apart.
- **Before any Gmail writer is configured here, remove `dev-operator`.**

### 7.9 Operator reach and the Gmail token commands deployed, 2026-12-05

**Code.** `ef964599bb` (ACTION_BOUNDARY §3, §9.3):
- The executor records each operator's reach and enforces it. A local-only operator can neither approve nor execute a draft the Gmail writer would make.
- `gmail-consent` and `gmail-refresh` give the executor its own `gmail.compose` grant.

Full `tests/olo`: 2,405 passed, 0 failed, 2 skipped. On the base code, the new reach tests fail: a second operator approves and executes a Gmail draft.

**Deployment** (root-only record in `/root/olo-m4-gmail/`):
- The accept executor was re-provisioned from a verified clone (`/opt/olo/src-ef964599bb`). Its operators are `builder` and `olo-dev-op`, and its mailbox settings are unchanged. Release `r-tbrxnsa0`'s `olo/` is identical to the clone.
- `executor.json`, the unit, the launchers and every file mode are unchanged. The service restarted with 0 restarts.
- Re-enrolled, both with OS authentication:
  - `builder` with `--external` (event 19, "may authorise external actions");
  - `dev-operator` without it (event 20, "local drafts only").
- As the live store reads, `builder` and uid 1000 have external reach, and `dev-operator` and uid 997 do not.
- `olo-exec-accept-token.service` and `.timer` are installed but not enabled. The service runs as the executor, can write only `credentials/`, and runs `gmail-refresh`.
- Unchanged: the ledger, the requests and the outbox (one file). `draft_writer` is still local, and `credentials/` is empty.
- Dry runs as the executor:
  - `gmail-refresh` refuses with no grant and refuses as root;
  - `gmail-consent` starts and waits for Google, and leaves nothing when stopped.

**The OAuth client.** Consent uses ingestion's existing OAuth client, with a separate grant. `/root/olo-m4-gmail/consent.sh` copies the client into the executor's private directory for the command and removes it afterwards.

Two caveats (ACTION_BOUNDARY §9.3):
- Revoking either grant may end both.
- While the Google app is in Testing, each grant ends after 7 days.

**Still to do:**
- The mailbox owner's consent.
- Then enable the timer and set `draft_writer: gmail`. From then on, `dev-operator` can review, reject and reconcile, but every Gmail draft needs `builder`.
- The supervised live check (ACTION_BOUNDARY §9.10).

### 7.10 The executor's Gmail grant, and the switch to the Gmail writer, 2026-12-05 08:45–08:54 UTC

**Consent.**
- The deployed code ran `gmail_token.consent` as `olo-accept-exec`, with a one-hour window. Its OAuth client came from ingestion's credential: a private copy, read into memory and deleted at start.
- The consent link was given to the mailbox owner as a file, so the client id was never printed. The owner signed in and allowed `gmail.compose`.
- Google redirected to the command's loopback port. A Windows browser reaches a WSL loopback listener on this host, as checked before the consent (a plain request from Windows got the listener's answer). No address was pasted.

**Result** (raw log root-only, `/root/olo-m4-gmail/consent.log`).
- The grant was kept: exactly `gmail.compose`, for `o***@gmail.com`, granted 08:53:10 UTC.
- `credentials/` holds `gmail_compose_grant.json` and `gmail_compose.json`, both `600 olo-accept-exec`. No client copy is left.

**Refresh.**
- `gmail-refresh` as the executor answered that the token was current.
- `olo-exec-accept-token.timer` is enabled. Its first run ran as the executor and found the token current.
- A forced renewal against Google returned a new access token, still `gmail.compose` only. With it, `users.getProfile` opens the business mailbox (a read; no draft was made).

**The writer.**
- `executor.json` gained `"draft_writer": "gmail"` and nothing else. It is still `640 root:olo-accept-exec`.
- The executor restarted with 0 restarts, passed its start checks (credential path, modes) and serves both sockets.
- From here, every Gmail draft needs an operator with external reach (`builder`). `dev-operator` can list, inspect, reject and reconcile.
- The ledger, the requests and the local outbox are unchanged.

**Before the supervised live check (ACTION_BOUNDARY §9.10):**
- **A new customer message.** The only open request (order `5vgjtscvm7tsh7ugru6dd2g0s5`'s Dec 17) already has its local draft, and a second draft for the same ledger state is refused by design.
- **The approving operator.** `builder`, or `dev-operator` enrolled with `--external` on this test executor only. This is the owner's decision.

### 7.11 Delegated Gmail draft approval on the test executor, 2026-12-05 10:11 UTC

**The owner's decision.** Claude, as `dev-operator`, approves Gmail drafts on this test executor during development, so the owner does not approve each test draft. The limits:
- draft creation only: no sending, no Calendar changes, no other external action;
- this test executor only, never carried into production.

The owner also set the approval model:
- **Development, and the live local demo:** Claude is the delegated operator. For the demo it will run as a listener: a separate, auditable operator process with explicit permissions and action-specific checks.
- **Production:** the business owner approves consequential actions.
- **The Olo business agent** never approves, including its own proposals.

**Why code changed first.** Before this, reach was one flag, `--external` ("may authorise external actions"). Today that covers only a Gmail draft. But a later send or Calendar writer would have inherited it, and nothing kept a delegated operator's reach off a production executor. `c412cd7cac` makes both limits the executor's (ACTION_BOUNDARY §3, an operator's reach):
- **Grants by name.** Reach is a set of named grants. The only grant is `gmail.draft`, which creates a draft and never sends. A later action gets its own grant.
- **Delegated operators.** A delegated operator (`--delegated`) holds its grants only where the executor's configuration sets `test_executor: true`. Elsewhere it is local only, the owner's operator cannot execute its earlier approval, and enrolment refuses to grant it anything.
- **Tests.** 10 cases in `test_operator_reach.py`, as root and as `nobody`. `tests/olo`: 2,410 passed, 0 failed, 2 skipped.

**Deployment** (raw outputs root-only in `/root/olo-m4-gmail/d2/`). Preconditions held: no open request, the Gmail writer selected.
- **Source:** a verified, root-owned clone `/opt/olo/src-c412cd7cac`, re-provisioned with the same arguments as §7.9 while the executor was stopped. Release `r-m_bgex6h` holds an `olo/` identical to the clone.
- **`executor.json`:** provisioning rewrote it. The script restored the earlier file's one extra key (`draft_writer: gmail`) and added `"test_executor": true`, nothing else. It is still `640 root:olo-accept-exec`.
- **Store migration** on first open:
  - `builder`'s `--external` became `gmail.draft` (event 21, `operator_reach`). `builder` was not enrolled again, and it is not delegated.
- **Enrolment:** `enroll … dev-operator olo-dev-op --os-auth --delegated --may=gmail.draft` (event 22): "may authorise gmail.draft; delegated: its reach counts on a test executor only".
- **The executor's own reading of its store and configuration:**

| Operator | `gmail.draft` here | On an executor without `test_executor` | `gmail.send` |
|---|---|---|---|
| `builder` | yes | yes | no |
| `dev-operator` | yes | **no** | no |

- **The service:** restarted with 0 restarts. The token timer is active.
- **Unchanged:** modes, credential files, the outbox (1 file), the ledger (signal resolutions, versions, commitments) and the requests.
- **The wrapper:** `/opt/olo/dev-operator/dev_operator_approve.{sh,py}` was reinstalled from the clone and equals the commit's blobs. It now refuses unless the executor is a test executor. The executor itself enforces the grant.

**Removing it.** Enrol `dev-operator` again without `--may` (local only). Alternatively, remove `test_executor` from `executor.json` and restart: every delegated grant then stops counting at once. Production executors are provisioned without `olo-dev-op` and without `test_executor`.

**Next: the supervised live check (ACTION_BOUNDARY §9.10).** It waits for one new email from the test customer. `dev-operator` approves the agent's proposal and executes it. Exactly one Gmail draft must exist and none sent.

### 7.12 The first live Gmail draft, 2026-12-05 10:14–10:45 UTC

Raw outputs are root-only, in `/root/olo-m4-gmail/live/`.

**A first email, refused by the extractor (10:14 UTC).** The owner sent the test email Claude had drafted: "…Instead of December 17, could we move it to Friday, December 18, 2026 at 10:00 AM?"
- It was ingested, and identity resolved to the customer. DeepSeek's answer was right: `request_change`, 2026-12-15 → 2026-12-18, confidence 0.9 (632 tokens).
- The verifier refused it: "1 other date(s) in the same sentence compete with the extraction". For a reschedule, `_date_evidence_error` allows no date in the sentence beyond the extracted ones. December 17, the customer's own earlier unconfirmed request, is such a date.
- Nothing was written. The email stays in the operator queue (`unresolved` / `rejected`) and was left untouched.
- **Finding.** This fails closed, by design. But a customer who revises their own pending request ("instead of the 17th") is refused rather than recorded. Fixed in §7.13.

**The request (10:37 UTC).** A second email named only the two dates: "I have an appointment with you on Tuesday, December 15, 2026 at 10:00 AM. Could we move it to Friday, December 18, 2026 at 10:00 AM instead?"
- The 10:38 Gmail run ingested it, and identity resolved to the same contact. Extraction appended version 3 to commitment `3e5c533c…`: `request_change`, prior 2026-12-15, proposed 2026-12-18, not confirmed. The ledger now holds 15 commitments and 38 versions.
- Dec 15 at 10:00 is still the only confirmed date.

**The proposal (10:39:01–10:39:20 UTC, session `local-6c94da92…`).** The agent ran from `/opt/olo/src-2d990dcc1a` as in §7.7. The prompt named the customer, asked for a reply for approval, and said nothing was confirmed or changed in the calendar.
- One context read, then one proposal: `req_0b68d981ba0db301a06309b64d08c2ae`.
- Subject `Re: Move my December 15 appointment`, in the customer's thread.
- The body names the requested move (Dec 15 → Dec 18 at 10:00 AM), says it is not confirmed and that Dec 15 stays booked meanwhile, and promises a follow-up. It claims no calendar change.
- The agent saw the refused first email in its context as an item awaiting the business's review, and treated nothing in it as a request.
- The ledger was unchanged by the run.

**The review.** As `olo-dev-op`, `olo-operator inspect` showed:
- `CREATE GMAIL DRAFT — DO NOT SEND`;
- recipient `s***@gmail.com`;
- the customer's Gmail thread, in reply to their message, mailbox source `gmail_livetest`;
- ledger version 3, unchanged since the proposal;
- action hash `42812361…641710`;
- a warning naming the local draft `req_ab371b60…` for an earlier ledger state.

Claude checked the body against the customer's email and the ledger, then approved.

**The approval and the draft (10:39:47–10:39:48 UTC).** `dev_operator_approve.sh` ran once.

| Check | Result |
|---|---|
| Events | `approved` by `dev-operator` from uid 997 with the hash; then `claimed`, `dispatched` (gmail, attempt 1), `draft_created` and `executed`, one second later. `builder` appears nowhere |
| Request | `executed`, `approved_by` `dev-operator`, result `gmail:r-298885978431747998` |
| Duplicates | A second approve: refused, EXECUTED (exit 1). A second execute: `duplicate_execute`, nothing written |
| The draft (`drafts.get`, raw, through the executor's writer) | Labels `DRAFT` only, in the customer's thread. To the customer alone, no Cc or Bcc. Subject as approved. `In-Reply-To` and `References` name the customer's message. One `text/plain` part, UTF-8, base64 |
| Its text | Equal to the approved body under the writer's rule. Gmail stores CRLF line ends (11 characters more than the approved LF text). The writer's own check (`find` by draft id) reads `valid` |
| Gmail's additions | `Date`, and a display name on `From` |
| Message-ID | **Gmail replaced Olo's.** `find` by Message-ID alone reports `absent`; by the draft id Gmail returned, `valid` |
| Listing | One draft in the mailbox. `drafts.list` found it by Gmail's Message-ID within a minute |
| Not sent | The draft is still `DRAFT` only. The 10:44 Gmail run fetched nothing new, and there is no `email.sent` signal since 10:39 |
| Unchanged | Ledger (signal resolutions, versions, commitments). Calendar signals (285). The local outbox (1 file). Order 4471's two items |

**What the replaced Message-ID means.** The executor records the draft id from Gmail's answer to the create, and it verifies, reconciles and closes by that id. Only a create whose answer is lost depends on the Message-ID. Such a draft could not be found, so the request stayed `reconciliation_required` and nothing was retried (ACTION_BOUNDARY §9.4 rule 6, §9.10). Fixed in §7.13.

### 7.13 Two follow-up fixes, 2026-12-05

**A lost Gmail create is found by its content.** Gmail replaces the Message-ID Olo writes (§7.12), so the writer no longer relies on it after a lost answer:
- It lists the drafts and reads each one in full (`format=raw`, the same one call per draft as the Message-ID read before).
- The request's draft is the one draft that is exactly the approved action and is recorded for no other request. For a reply, it must also be in the customer's thread. A draft that still carries the request's Message-ID also counts.
- Two such drafts are `invalid`, never a choice. None is `absent`, which is never final at Gmail. Nothing is retried.
- A draft whose Message-ID a person stripped, but whose content is still exact, is now recorded, as one found by its Gmail id already was.

**A customer may revise their own pending request.** For a `request_change` or `confirm_change`, a date the author sets aside ("instead of December 17", "rather than the 17th", "instead of Thursday, December 17") is the date being replaced, not a competing date. That date can never be the new one: an answer that takes it as the new date is refused ("…is the date the author sets aside"). Any other date in the sentence, an alternative ("X or Y") or a range is still refused. The extraction prompt, model, cache key and call cap are unchanged.

Tests (red on the base, then green; `tests/olo` 2423 passed, 0 failed):
- `test_gmail_draft_writer.py`: a lost create found with the Message-ID replaced, also when it lists late; two exact drafts are `invalid`; an edited copy is no second candidate; another request's identical draft is never adopted.
- `test_reply_threading.py`: the same text outside the customer's thread is not the reply.
- `test_revised_request_extraction.py`: the live revision email, and two other wordings, replace the pending request with December 15 still booked. The set-aside date taken as the new one, a third date, alternatives, and a date not set aside are each still refused.

The first email of §7.12 stays as it was in the operator queue. It is not re-extracted.

**Deployment (2026-12-05 13:03 UTC).** Raw outputs are root-only, in `/root/olo-m4-gmail/d3/`.
- **Source:** a verified, root-owned clone `/opt/olo/src-c622910b55`. Its HEAD matches, the tree is clean, and nothing is group- or other-writable.
- **Executor:** it was stopped and re-provisioned with §7.11's arguments into release `r-i8vyg69h`, whose `olo/` is identical to the clone. `executor.json` was restored exactly (`draft_writer: gmail`, `test_executor: true`). The service restarted with 0 restarts, and the token timer is active.
- **Owner:** with the timer stopped and no tick running, `install_app` switched `app` from `r-zlt2k03s` to `r-vp23fu5x`. The release is root-owned and nothing is group- or other-writable. `EXTRACTION_VERSION` is still 4. Hindsight was healthy after about 15 s, and the timer was restarted.
- **Unchanged:** modes, credential files, the outbox (1 file), the ledger (signal resolutions, versions, commitments), the executor's requests and operators, and its 29 events.

**Live check, read-only (13:04 UTC).** The deployed writer ran as `olo-accept-exec` against the real mailbox, through `drafts.list` and `drafts.get` only:
- With no draft id, `find` for §7.12's request returned `valid`, `gmail:r-298885978431747998`, the draft already recorded for it, in 0.8 s.
- For another request, with that draft recorded (`taken`), it returned `absent`.
- With a different approved body, it returned `absent`.

The revision rule has not been exercised by a live email yet. That needs a new customer email.

### 7.14 The first live Calendar move, 2026-12-06 01:19–01:28 UTC

The customer's pending request (§7.12): move the Dec 15 appointment to "Friday, December 18, 2026 at 10:00 AM". Commitment `3e5c533c…`, Calendar event `5vgjtscvm7tsh7ugru6dd2g0s5` on the business account's own calendar. The build was `cc8ae32494` (ACTION_BOUNDARY §10), deployed with §7.13's procedure; the move takes its time from the customer's email (§10.1).

**The owner's decisions.** `dev-operator` may approve Calendar moves on this test executor only (`calendar.move`, delegated); never in production. The owner gave `calendar.events` consent for the business account.

**Consent.** `calendar-consent` waits 15 minutes for Google's answer. The first attempt ran out before the address reached the terminal and wrote nothing. The second kept the grant: scope `calendar.events` alone, the token holder owns the calendar. Both credential files are `olo-accept-exec`, mode 0600.

**Executor.** `executor.json` names the Calendar writer (`calendar.account`, `calendar.credential`; no `calendars`, so the account's own calendar). After a restart with no open requests, the writers are `calendar.move_event` and `gmail.draft_reply`. `olo-exec-accept-calendar-token.service`/`.timer` were installed from `install.token_units(..., which="calendar")` and enabled; the first renewal succeeded. `dev-operator` was re-enrolled with reach `calendar.move gmail.draft`, delegated; `builder` is unchanged. The dev-operator wrapper was reinstalled root-owned from the release, equal to its commit blobs.

**Two deployment gaps found on the way.**
- The agent's home holds a *copy* of the Olo plugin (CUTOVER_CHECKLIST C7), last copied from `89d7adbfa7` (2026-12-03). It registered no move tool, so the agent was offered only `olo_customer_context` and `olo_propose_reply`. The copy was refreshed from the release (the old one kept root-only).
- `hermes chat -q` runs through an idle-exit gateway owned by the agent. One started by the first attempt kept the old plugin for every later chat. It was stopped by PID; the next chat started a fresh one.
A redeploy therefore also refreshes the agent's plugin copy from the release, stops any such gateway by PID, reconnects the agent (`hermes olo actions connect`), and restores `executor.json` with its `calendar` key. The deployment script used on this host now does all four.

**The proposal (01:25:54–01:26:04).** One context read, then `olo_propose_calendar_move` with `start_time` `10:00`: `req_67b3879ad7d79d86c0e335239f3ee56d`, Tue 2026-12-15 10:00–11:00 → Fri 2026-12-18 10:00–11:00 America/New_York. No reply was proposed, as asked. The ledger was unchanged.

**The approval (01:26:22).** `olo-operator inspect` as `olo-dev-op` showed `MOVE CALENDAR EVENT — NO EMAIL`, ledger version 3 unchanged since the proposal, and the slot above; `dev_operator_approve.sh` ran once.

| Check | Result |
|---|---|
| Events | `approved` by `dev-operator` with the hash; then `claimed`, `dispatched` (gcal, attempt 1), `draft_created` (the executor's name for "the provider answered", here with the event's key) and `executed`, under a second |
| Request | `executed`, `approved_by` `dev-operator`, result `gcal:<account>:5vgjtscvm7tsh7ugru6dd2g0s5` |
| Calendar, through ingestion | A new revision of the event, updated 01:26:22.681Z, ingested at 01:28 |
| Ledger | Commitment version 4, `scheduled` for 2026-12-18 10:00 America/New_York; the pending request is resolved |
| Not sent | No email: the move sends no notifications, and the outbox still holds 1 file |
| Unchanged | Order 4471's two items |

### 7.15 The confirming reply after the move is refused, 2026-12-06 03:29 UTC

After the move (§7.14), the business agent was asked to propose a reply confirming it. The executor refused the proposal, and nothing was created.

- **The ledger before the attempt.** Version 4 is the business's `confirm_change`, taken from the Calendar revision at 01:26:22.681Z. The commitment is `scheduled` for 2026-12-18 at 10:00-05:00, with 12-15 superseded and no pending request (`pending_reschedule` false).
- **The executor's earlier requests for this commitment.** At basis `a248fcf1…` (the 12-17 email): two drafts superseded and one executed into the local outbox. At basis `951baab1…` (the 12-18 email): draft `req_0b68d981…`, executed at 10:39:48 UTC on 12-05 into the email's Gmail thread, and the move `req_67b3879a…`. That draft acknowledges the request ("this change is not confirmed yet"), so a confirmation would be a new message.
- **The agent.** It read the customer's context and proposed a confirmation (`olo_propose_reply`). The executor answered `ledger_refused`: "commitment 3e5c533c-… has no pending customer reschedule (status scheduled)". The agent reported the refusal, created nothing, and offered its text for the business to send by hand.
- **What blocks it.** `draft_proposal` requires a pending customer reschedule (ACTION_BOUNDARY §9.7). The move resolved that request, so no reply can be proposed once it is made. The duplicate rule (ACTION_BOUNDARY §9.4) would not have blocked it: the ledger moved, so the earlier draft at basis `951baab1…` is shown but does not block. At that earlier basis, before the move, the acknowledgement had already taken the request's one reply (`draft_exists`). Under the current rules, therefore, a reschedule that has been acknowledged and then moved can never be confirmed by a draft.
- **Unchanged.** No request was opened (the queue held 0), the outbox still holds 1 file, the ledger's commitments, versions and resolutions are equal before and after, and nothing was sent.

### 7.16 The confirming reply after the move, created as a draft, 2026-12-06 07:47 UTC

Commit `30c9ea9e47` lets a reply confirm a customer's request once the ledger shows the business made it (`completed_request`, ACTION_BOUNDARY §10.7). It was deployed to accept at 07:44 UTC. The deploy left the configuration, credentials, modes, outbox, ledger and executor requests unchanged, with 0 requests open. The run used the same appointment, thread and ledger as §7.15.

- **The agent.** It was asked to propose a reply confirming the move to Friday, December 18, 2026, 10:00-11:00 AM New York time. It read the customer's context and proposed the reply. The executor first refused its own subject ("a reply in the customer's thread keeps its subject"). The agent then proposed the thread's subject, "Re: Move my December 15 appointment", and the executor opened `req_fa9b044a…`. The agent's summary called it "a confirmation reply, not an acknowledgement", based on ledger version 4.
- **The gate.** `olo-operator inspect` showed "Reschedule DONE". The customer asked for 2026-12-18 at 10:37:29Z on 12-05; the business moved it in Calendar, which is ledger version 4 (01:26:22.681Z on 12-06). The commitment is scheduled, and the ledger is unchanged since the proposal. Both earlier drafts (the local `req_ab371b60…` and Gmail `req_0b68d981…`, the acknowledgement) were listed as made for an earlier ledger state. Neither blocks, because the ledger has moved since. Recipient, thread and parent are the acknowledgement's, taken from the request's own email.
- **The approval.** `dev-operator` reviewed and approved hash `70b0d9cb…`. The executor recorded these events: approved by dev-operator, claimed, dispatched, `draft_created gmail:r7358609078635615619`, executed. A second approval exited 1 and added no event (6 for the request, 44 in all).
- **The draft, as Gmail returns it.**
  - Raw `drafts.get` shows thread `1a245c7efbceebed`, labels `DRAFT` only, and To the customer alone (no Cc or Bcc).
  - In-Reply-To and References are the customer's message, the same parent as the acknowledgement.
  - The subject is "Re: Move my December 15 appointment", and the body is the approved text.
  - The writer's own check by draft id gives `valid`.
  - The mailbox listing went from 1 draft to 2, with exactly that one added and none removed.
- **Unchanged.**
  - Nothing was sent: there are still 9 `email.sent` signals, and the last is 11-27.
  - The ledger's commitments, versions and resolutions are equal before and after.
  - The event has the same 2 Calendar signals, the last at 01:26:22.681Z.
  - Order 4471's two candidates are still `unresolved`/`rejected`.
  - The outbox still holds 1 file.

### 7.17 The Calendar slot restored after Olo's own confirmation overrode it, 2026-12-07 12:28 UTC

The M4 review (Neon) found that the December 23 appointment's slot had been overwritten after the live reschedule. At 08:19:53 UTC Olo sent the approved reply confirming the move. At 08:20:33 the Gmail stage read that sent message as the business confirming the change and wrote ledger v9 (`email.content`, December 23, no start time). v9 replaced v8, the Calendar revision with 10:00, as the slot in force, so `scheduled_start` became NULL. The event itself was never wrong.

- **Containment.** The agent's timer was stopped while the fix was built; read-only ingestion kept running. Nothing was sent, no Calendar event changed, and no ledger row was edited or deleted.
- **The fix.** Commit `6078e5f2d4` (ACTION_BOUNDARY §13). A Calendar commitment takes its slot from the event's revisions only, and `hermes olo retry --calendar-slot` restores one that an earlier version overrode. It was deployed at 12:27 UTC through the verified process. The owner went to release `r-jciq_6jm`, the executor to `r-x23kcgwy`, and the agent plugin was copied, all identical to the clean clone. Configuration, credentials, modes, outbox, ledger and executor requests were unchanged, with 0 requests open.
- **The restore**, as the owner (`olo_hs`), at 12:28:34 UTC.
  - The event was read live with the ingestion grant (read-only): confirmed, December 23 10:00–11:00 New York, `updated` 08:07:31.944Z. That is exactly the revision v8 applied.
  - The restore appended v10 (`reaffirm`, December 23 10:00, source `…@2026-12-07T08:07:31.944000Z#restored@…`). v9 stays in history.
  - `audit_events` row 3687 (`ledger.calendar_slot_restored`) records the event revision, the live `updated` value and what v10 replaced (v9, `gmail:1a24f967e97d1f3f`, start NULL).
  - The event was unchanged after the restore. A second restore was refused ("the event's own; nothing to restore").
- **After.** The agent's timer was restarted at 12:29 UTC. Its ticks are clean, no turn started (2 turn streams, as before), the executor has dispatched 8 times and holds 0 open requests. Calendar ingestion ran at 12:42 UTC and succeeded with nothing new. The commitment is `scheduled`, December 23 at 10:00, v10.

## 8. Open item: rotate the DeepSeek key

**Status: open, deferred by the operator until extraction is stable.** No key value is recorded here or anywhere else in the repository.

**Why.** The key in use was exposed before M4 (§7). During M3 work on 2026-11-22 to 11-25, 22 `sudo … env HINDSIGHT_API_LLM_API_KEY=…` command lines were run. `sudo` logged each full command line, key included, to the system auth log. The copies are now in `/var/log/auth.log.1` and `/var/log/auth.log.2.gz`.

**Current reach.** Those files are `640 syslog:adm`, and `adm` holds only `syslog`. Root can read them; `olo_hs`, the agent, the executor and `builder` cannot. Weekly rotation (`rotate 4`) deletes them by about late December. They also leave the host in any backup or copy of `/var/log` made before then. The logs are not edited: rotation is the remedy, and the logs are evidence.

**Holders of the current value:** `/home/olo_hs/deepseek.env` (in use, named by the Gmail shim), `/var/lib/olo/accept/agent/.env` (the business agent's provider since 2026-12-05, §7.7) and `/root/olo_m3_secrets/deepseek.env` (M3, unused by M4).

**Rotation, when the operator schedules it:**

1. At DeepSeek, create a new key (the operator, in the provider's console).
2. As root, replace the in-use file without echoing the value. Write to a temporary file in the same directory, then rename it over the old one, so a running tick never reads a partial file:
   ```
   read -rsp 'DeepSeek API key: ' K; echo; umask 077; printf 'DEEPSEEK_API_KEY=%s\n' "$K" > /home/olo_hs/.deepseek.env.new; unset K
   chown olo_hs:olo_hs /home/olo_hs/.deepseek.env.new && mv /home/olo_hs/.deepseek.env.new /home/olo_hs/deepseek.env
   stat -c '%a %U:%G %h' /home/olo_hs/deepseek.env
   ```
   Expect `600 olo_hs:olo_hs 1`. The shim names the path, so no `setup` re-run is needed.
3. Replace the agent's copy the same way: write `/var/lib/olo/accept/agent/.env.new` (`DEEPSEEK_API_KEY=…`), `chown olo-accept-agent:olo-accept-agent`, mode 0600, and rename it over `/var/lib/olo/accept/agent/.env`. Then delete or update `/root/olo_m3_secrets/deepseek.env`, so no copy of the old value remains.
4. Verify with the free `GET /models` endpoint, then on the next Gmail run that has eligible mail (no `model_error`).
5. Revoke the old key at DeepSeek. The log copies are then inert, whenever rotation removes them.

**Prevention.** Pass secrets by key file (`--deepseek-key-file`, an `.env` read by the process), never as `env NAME=value` on a `sudo`, `runuser` or other command line. Command lines are logged and visible in `/proc`.
