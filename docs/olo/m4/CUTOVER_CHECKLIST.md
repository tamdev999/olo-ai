# M4 cutover checklist: the M3 host onto the protected install

**Status, 2026-12-04: cut over through C8 and validated (V1 to V3) under A5 (§6). The executor runs `eaf958b026` and `builder` is enrolled with `--os-auth`, approving by a typed confirmation with no passphrase (§7). WSL interop is disabled (§8). A6 was given and C9 ran. The first scheduled run failed on the expired Google grant, and the timer was disabled (§9). After the operator renewed the read-only grant, the timer was re-enabled and V4/V5 passed. Live read-only ingestion ran (§10) until 2026-12-04 12:04 UTC. Gmail extraction was then enabled, and the timer was disabled after its first run exited `degraded: budget_exhausted` ([EXTRACTION_ACTIVATION.md](EXTRACTION_ACTIVATION.md) §7). The drain resumed at 20:01 UTC and stopped again (§7.1 there). Under the timer, the oneshot unit killed the Hindsight server it started, and the distro powered off with no `wsl.exe` session attached; A6's V4/V5 had not exercised either. Both are fixed (§7.2 there, step C9b): Hindsight runs as `olo-hindsight-olo_hs.service`, and a Windows logon task keeps the distro up. The drain then ran five clean runs. It stopped at 22:10 UTC on a business-sent delivery confirmation for order 4471, which was rejected for lacking a date (§7.3 there). The operator kept both 4471 signals as outstanding review items and resumed, and the backlog drained at 22:35 UTC (§7.4 there). The timer is enabled. Both operator health stages stay `degraded` until those two items are resolved. The grant is in Testing mode and must be renewed every 7 days (next by 2026-12-11 11:15 UTC).** This is the executable form of [MIGRATION_RUNBOOK.md](MIGRATION_RUNBOOK.md) §5. The runbook explains each step. This file gives the exact commands, expected results and gates. It authorizes nothing.

Revision checked: `40d9622c3582d3b9ce79dfb489bed8f9f53395f5`.

## 1. Readiness

**Verdict: READY. The configuration inputs A1 to A4 are answered; the cutover waits on A5, and live ingestion on A6.** No blocker was found.

| Check (2026-12-04, read-only) | Result |
|---|---|
| Focused tests at the exact revision: installed runtime, scheduler, four identities, operator service, local outbox, rehearsal, backup, core guard | 12 files, 107 passed, 0 failed, retries off |
| Launcher against M3's real `plugins/olo` link into `/mnt/c` (on a copy) | Refused: exit 2, `olo-boot: refusing to run untrusted code` naming `/mnt/c`. Re-pointed to the install: exit 0 |
| Real-data dry run at the exact revision (copy of the home, credentials excluded) | Every check passed. Scrub and share left all 13 authoritative tables identical. Executor active on the local outbox with the ingested mailbox. Hindsight healthy in 11 s, reconcile 133/133. Shims rewritten and passing the boot's check. Rollback equals M3. The M3 home's fingerprint is unchanged |
| M3 home unchanged since the 12-03 inventory | Newest change 2026-11-30; nothing modified since. Ledger integrity ok, row counts as inventoried (3 contacts, 12 commitments, 25 versions, 371 signals, 133 projections), empty `-wal`, no pending request |
| Schedulers and services | None: no Olo, Hermes or Hindsight process, no open file in the home, no crontab, unit, timer or user unit. No Windows scheduled task. Only the system `postgresql@14` runs, which no acceptance home uses |
| Ledger, Hindsight, Google | pg0 present (150 MB), stopped, no pid file. Registry `accept` on 18800, bank `olo-accept`. The Hindsight venv and model cache are present. One read-only grant (`gmail.readonly`, `calendar.events.readonly`, `calendar.calendarlist.readonly`), 0600, refresh token present, no write scope |
| Other homes on the same mailbox | Four local homes hold a copy of a grant for the same account. `acceptB` and `acceptE2` (copies of this grant) have no jobs. `/root/olo_live_home` and `/root/olo_m2b_home` (older grants) each define enabled gmail/gcal `livetest` jobs, **but nothing schedules them**. Windows' Hermes home holds no Olo data. Other machines cannot be checked from here |
| Operator login `builder` (re-checked 2026-12-04 after A1) | Exists: uid 1000, password set, home 0750, member of its own group only (no `sudo`). Distinct from `olo_hs` and from both new service identities, none of which exists yet; `/opt/olo`, `/var/lib/olo` and `/var/backups/olo` are absent |
| Last ingestion | 2026-11-27. When the timer starts, Gmail resumes from the checkpoint. If Google has pruned that history, the adapter records a gap and backfills (`gmail.history_gap`); it does not fail |

## 2. Outstanding authorization inputs

None of these is assumed. Each is the operator's. A1 to A4 were given on 2026-12-04 as configuration decisions; they authorize no step.

| # | Input | Decision | Needed at |
|---|---|---|---|
| A1 | **Operator logins**: the Linux logins on this host that may approve drafts, and an operator name for each | The existing WSL login `builder`, operator name `builder`. No other human login is created | S1, C7, V3 |
| A2 | **Backup retention**: how long the backup, which holds the Google refresh token, is kept | 14 days, root-only (`/var/backups/olo` 0700), after `verify` reports `ok` | V6 |
| A3 | **Other machines**: confirmation that no machine outside this WSL host uses the `livetest` grant | Confirmed: this is the only machine running Olo | P2 |
| A4 | **The four local homes** holding copies of the grant | Left untouched and unscheduled. Their jobs are never started | P2 |
| A5 | **Go-ahead for the cutover** (S1 to C8), naming the approved commit | Given 2026-12-04 for S1 to C8 and V1 to V3 at `40d9622c35`; executed (§6) | before S1 |
| A6 | **Separate go-ahead for live ingestion** (C9 enables the timer) | Given 2026-12-04 for C9 and V4/V5. Stopped once on the expired grant (§9); resumed after the grant was renewed (§10) | C9 |

## 3. Commands

Run as root in WSL unless stated. Every command is one line: copy each as it is. **Abort** at any failed expectation (runbook §5 abort conditions); before C9, roll back with §4.

```
SHA=40d9622c3582d3b9ce79dfb489bed8f9f53395f5
SRC=/opt/olo/src-${SHA:0:10}
OWN=/opt/olo/owner
H=/home/olo_hs/accept/home
V=/var/lib/olo/accept
BK=/var/backups/olo/m3-accept-$(date -u +%Y%m%d)
PY="env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin PYTHONPATH=$SRC /root/olo_linux_venv/bin/python"
OWNER="runuser -u olo_hs -- env -i HOME=$H HERMES_HOME=$H PATH=/usr/bin:/bin"
```

### Preflight (changes nothing in the home)

- [x] **P1** A5 given, naming the commit `$SHA` checks out. (A1 to A4: answered 2026-12-04.)
- [x] **P2** Each of these prints nothing:
  ```
  pgrep -af 'hermes|olo|hindsight' ; find /proc/[0-9]*/fd -lname "$H/*" 2>/dev/null
  systemctl list-timers --all | grep -iE 'olo|hermes' ; ls /etc/cron.d ; crontab -l -u olo_hs ; crontab -l -u root
  ls $H/businesses/*/.pg0/instances/*/data/postmaster.pid 2>/dev/null
  ```
  On Windows: `Get-ScheduledTask | Where-Object TaskName -match 'hermes|olo|wsl'` prints nothing.
- [x] **P3** Verified source:
  ```
  mkdir -p -m 0755 /opt/olo
  git clone -q "<origin URL, or the local checkout>" $SRC && git -C $SRC checkout -q $SHA
  test "$(git -C $SRC rev-parse HEAD)" = "$SHA" && test -z "$(git -C $SRC status --porcelain)" && echo OK
  chown -R root:root $SRC && chmod -R go-w $SRC
  ```
  The commit hash is what is verified. Cloning from the local checkout is acceptable only because of this check.
- [x] **P4** Tests, from a throwaway copy so `$SRC` stays pristine. All must pass:
  ```
  git clone -q $SRC /var/tmp/olo-p4 && cd /var/tmp/olo-p4 && chmod 755 .
  unshare -n bash -c 'ip link set lo up; HERMES_PYTHON=/root/olo_linux_venv/bin/python HERMES_TEST_FILE_RETRIES=0 scripts/run_tests.sh tests/olo/test_migration_rehearsal.py tests/olo/test_migration_backup.py tests/olo/test_trusted_runtime.py'
  cd / && rm -rf /var/tmp/olo-p4
  ```
- [x] **P5** Backup, then verify. Expect `"ok": true`; exit 3 means a process held a database, so abort:
  ```
  mkdir -p -m 0700 /var/backups/olo
  /root/olo_linux_venv/bin/python -I -S $SRC/scripts/olo/m4/migration_backup.py backup $H $BK
  /root/olo_linux_venv/bin/python -I -S $SRC/scripts/olo/m4/migration_backup.py verify $BK
  ```
- [x] **P6** Restore check, `ok` with no problems, then delete the check copy:
  ```
  /root/olo_linux_venv/bin/python -I -S $SRC/scripts/olo/m4/migration_backup.py restore $BK /var/tmp/olo-restore-check
  rm -rf /var/tmp/olo-restore-check
  ```

### Staging (new identities and code; the home untouched)

- [x] **S1** Identities. The operator is the existing login `builder` (A1); it is only added to the operators' group:
  ```
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin olo-accept-agent
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin olo-accept-exec
  groupadd --system olo-accept-ledger && usermod -aG olo-accept-ledger olo-accept-agent && usermod -aG olo-accept-ledger olo-accept-exec
  groupadd --system olo-accept-ops && usermod -aG olo-accept-ops builder
  ```
- [x] **S2** `mkdir -p -m 0755 /var/lib/olo/accept`
- [x] **S3** Install. It is refused if the source or interpreter could be changed by anyone but root:
  ```
  $PY -c 'import sys; from pathlib import Path; from olo.executor import install; print(install.install_app(Path(sys.argv[1]), source=Path(sys.argv[2])))' $OWN $SRC
  ```
- [x] **S4** Plugin boundary on the installed launcher, on a scratch home. Run the block in runbook §5 S4. Expect exit non-zero with `olo-boot: refusing to run untrusted code` naming the writable copy; then, re-pointed, exit 0 with no `olo-boot:` line. Executed exactly as written on 2026-12-03.

### Cutover

- [x] **C1** P2 again: all empty. From here to C9 nothing runs the M3 shims.
- [x] **C2** Hindsight stays stopped until C8.
- [x] **C3** Re-point the plugin and check it:
  ```
  ln -sfn $OWN/app/olo/hermes_plugin $H/plugins/olo && chown -h olo_hs:olo_hs $H/plugins/olo
  readlink -f $H/plugins/olo                       # under /opt/olo/owner/
  $OWNER $OWN/bin/hermes olo --help >/dev/null; echo $?   # 0, and no olo-boot: line
  ```
- [x] **C4** **IRREVERSIBLE** (backup only). The scrub: `$OWNER $OWN/bin/hermes olo status`, exit 0.
- [x] **C5** Share the ledger:
  ```
  $PY -c 'from pathlib import Path; from olo.executor import install; install.share_ledger(Path("/home/olo_hs/accept/home"), Path("/var/lib/olo/accept/ledger"), owner="olo_hs", group="olo-accept-ledger")'
  stat -c '%a %U:%G %n' $V/ledger $V/ledger/olo.db* $V/ledger/credentials ; readlink $H/olo
  ```
  Expect 2750 on the ledger, 0640 on `olo.db*`, 700 and `olo_hs` on `credentials`, and `$H/olo` → `$V/ledger`.
- [x] **C6** Rewrite the shims with M3's exact options, read from each old shim and never printed:
  ```
  for S in gmail gcal; do /usr/bin/python3 -I -c 'import ast, os, re, sys; shim, own, home = sys.argv[1:]; a = ast.literal_eval(re.search(r"_r\.main\((\[.*\])\)", open(shim).read()).group(1)); c = ["runuser", "-u", "olo_hs", "--", "env", "-i", "HOME=" + home, "HERMES_HOME=" + home, "PATH=/usr/bin:/bin", own + "/bin/hermes", "olo", "setup", *a, "--hindsight-venv", "/root/olo_m3_hindsight_venv", "--hindsight-hf-home", "/var/cache/huggingface", "--schedule", "--force"]; os.execvp(c[0], c)' "$H/scripts/olo_monitor_${S}_livetest.py" $OWN $H; done
  grep -l /mnt/c $H/scripts/*.py            # prints nothing
  for f in $H/scripts/*.py; do $OWNER $OWN/bin/python3 -c 'import sys; open(sys.argv[1], "rb").close()' $f || echo "REFUSED $f"; done
  ```
  M3's options are kept, `--extract-max-calls 0` included: no model is called. Expect jobs `olo-gmail-livetest`, `olo-gcal-livetest` and `olo-hindsight-accept`, each on `$OWN/bin/python3`.
- [x] **C7** Executor, operators, agent:
  ```
  $PY -c 'import json, sys; from pathlib import Path; from olo.executor import install; V = Path("/var/lib/olo/accept"); acct = json.loads((V / "ledger/credentials/google/livetest.json").read_text())["email_address"]; install.provision(V / "exec", "accept", exec_user="olo-accept-exec", agent_user="olo-accept-agent", operator_users=sys.argv[2:], operator_group="olo-accept-ops", ledger=V / "ledger/olo.db", outbox=True, source=Path(sys.argv[1]), mailbox=(acct, "gmail_livetest"))' $SRC builder
  $PY -c 'from pathlib import Path; from olo.executor import install; print(install.systemd_unit(Path("/var/lib/olo/accept/exec"), "accept", "olo-accept-exec"))' > /etc/systemd/system/olo-exec-accept.service
  systemctl daemon-reload && systemctl enable --now olo-exec-accept && systemctl is-active olo-exec-accept
  ```
  Enrol the operator `builder` (A1). Done on 2026-12-04 with `--os-auth` (§7): the OS login is the credential, and each decision is confirmed by typing its word on a terminal. No passphrase is stored or asked for:
  ```
  runuser -u olo-accept-exec -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /root/olo_linux_venv/bin/python -I -S $V/exec/bin/olo-boot.py executor enroll $V/exec/executor.json builder builder --os-auth
  ```
  (Without `--os-auth`, the operator instead types a new passphrase on stdin.)
  The agent's home, then link and connect as the agent:
  ```
  A=$V/agent; mkdir -m 0700 $A $A/plugins
  cp -r $SRC/olo/hermes_plugin $A/plugins/olo && rm -rf $A/plugins/olo/__pycache__
  printf 'plugins:\n  enabled: [olo]\n' > $A/config.yaml
  mkdir -p $A/businesses/accept && cp $H/hindsight_port_registry.json $A/ && cp $H/businesses/accept/.env $A/businesses/accept/.env
  chown -R olo-accept-agent:olo-accept-agent $A && chmod 600 $A/hindsight_port_registry.json $A/businesses/accept/.env
  AGENT="runuser -u olo-accept-agent -- env -i HOME=$A HERMES_HOME=$A PATH=/usr/bin:/bin LANG=C.UTF-8 PYTHONPATH=$SRC"
  $AGENT /root/olo_linux_venv/bin/hermes olo link-ledger $V/ledger/olo.db
  $AGENT /root/olo_linux_venv/bin/hermes olo actions connect --socket $V/exec/run/executor.sock
  ```
- [x] **C8** Hindsight: `$OWNER $OWN/bin/hermes olo hindsight start`. Then `hindsight status` must probe `healthy` within 5 minutes, and `hindsight reconcile` must show 133 confirmed, 0 missing, 0 drifted.
- [x] **V1 to V3** Run runbook §5 V1 to V3: agent and executor cannot write the ledger and can read it; the agent is refused the executor's state, operator directory, configuration, `$H` and the credentials; `olo-operator pending` works from the operator login: `runuser -u builder -- $V/exec/bin/olo-operator pending`.

**Gate A6.** Stop here until the operator gives the separate go-ahead for live ingestion. Until then rollback is lossless.

- [x] **C9** **No clean rollback after this.** Run 2026-12-04. Disabled after the first run on the expired grant (§9), and re-enabled after renewal (§10).
  ```
  $PY -c 'from pathlib import Path; from olo.executor import install; [Path("/etc/systemd/system", n).write_text(t) for n, t in install.scheduler_units(Path("/opt/olo/owner"), "olo_hs", Path("/home/olo_hs/accept/home")).items()]'
  systemctl daemon-reload
  systemctl enable --now olo-cron-olo_hs.timer      # only on A6
  ```
- [x] **C9b** Hindsight as its own unit (added 2026-12-04 after the drain stop; [EXTRACTION_ACTIVATION.md](EXTRACTION_ACTIVATION.md) §7.2). Use the verified source of `39642445fb` or later, staged as in P3:
  ```
  $PY -c 'from pathlib import Path; from olo.executor import install; [Path("/etc/systemd/system", n).write_text(t) for n, t in install.hindsight_unit(Path("/opt/olo/owner"), "olo_hs", Path("/home/olo_hs/accept/home")).items()]'
  runuser -u olo_hs -- env -i HOME=$H HERMES_HOME=$H PATH=/usr/bin:/bin $OWN/bin/hermes cron pause <olo-hindsight-accept job id>
  systemctl daemon-reload
  systemctl enable --now olo-hindsight-olo_hs.service
  ```
  The distro also needs the Windows keep-alive task (§7.2 there) to stay up with no terminal open.
- [x] **V4, V5** (passed 2026-12-04, §10) After the first timer runs: `succeeded` ingest runs for both sources, the checkpoints advanced, Hindsight `healthy`. The journal (`journalctl -u olo-cron-olo_hs -u olo-exec-accept`) shows no traceback and no `olo-boot:` line, and nothing maps `/mnt/c`.
- [ ] **V6** 14 days after P5 (A2), delete the backup: `rm -rf /var/backups/olo/m3-accept-<P5's date>`. Until then it stays root-only; a rollback uses it.

## 4. Rollback

Lossless before C9. After C9, anything recorded since the backup is not restored (runbook §3).

In a new shell, set the variables of §3 again, and set `BK` to the backup P5 made (`ls /var/backups/olo`), not to today's date.

```
systemctl disable --now olo-cron-olo_hs.timer olo-exec-accept 2>/dev/null
$OWNER $OWN/bin/hermes olo hindsight stop
mv $H $H.migrated-$(date -u +%Y%m%d) && mv $V/ledger $V/ledger.migrated-$(date -u +%Y%m%d)
/root/olo_linux_venv/bin/python -I -S $SRC/scripts/olo/m4/migration_backup.py restore $BK $H     # ok, no problems
```

The new users, `/opt/olo` and `$V/exec` stay in place, stopped; they hold no M3 state. The restored home links into `/mnt/c` again, so the installed launcher refuses its plugin until C3 is repeated. A retry starts at P2 with a new backup.

## 5. After the cutover: the demo's remaining prerequisites

Not part of this cutover. Each is a separate approval.

| Demo step | Today | Missing |
|---|---|---|
| A real customer's Gmail reschedule email is ingested | Ingestion is live after C9. The email must come from the customer's verified address, To the business mailbox alone | — |
| Olo retrieves the customer's history | `olo_customer_context`: ledger first, Hindsight memories labelled (dry run: 3 customers verified, recall ok) | — (since 2026-12-05 the agent has its own DeepSeek provider; EXTRACTION_ACTIVATION.md §7.7) |
| The confirmed appointment and the pending requested change | The ledger models both. Calendar moves apply without a model | Gmail prose is not extracted: M3 runs `--extract-max-calls 0`. A reschedule *email* needs extraction enabled: a DeepSeek key file for the owner and a call cap above 0, which means paid calls |
| A business-approved reply draft | Proposal, operator approval and duplicate refusal work; the draft goes to the local outbox (`$V/exec/state/outbox`) | A draft *in Gmail* needs the executor's own `gmail.compose` grant, `draft_writer: gmail` and the supervised live check (ACTION_BOUNDARY §9.10) |
| An approved Calendar update | Olo reads Calendar only, and has no Calendar write path. A change the business makes in Calendar is ingested and applied | An Olo-proposed, operator-approved Calendar write would be a new action, scope and approval path |
| A manually sent reply reaches the customer | A person sends from Gmail: the Gmail draft, or the outbox text pasted into a reply. Olo never sends (ACTION_BOUNDARY §9.9) | Recognising the sent confirmation as `confirm_change` is prose extraction, as above. A Calendar move is recognised without a model |

## 6. Cutover record, 2026-12-04 (A5)

Executed as root in WSL from the checklist above at `40d9622c3582d3b9ce79dfb489bed8f9f53395f5`, in order, every expectation checked before the next step. C3 to C6 ran in a private network namespace (no network reachable). Raw outputs are kept root-only in `/root/olo-cutover-20261204/`; nothing below holds an address or a secret.

| Step | Result |
|---|---|
| P1 | A5 given for S1 to C8 at the commit above |
| P2, C1 | Empty: no Olo, Hermes or Hindsight process, open file, timer, unit, crontab or Windows task; no `postmaster.pid` |
| P3 | `/opt/olo/src-40d9622c35`: HEAD equals the SHA, clean tree, root-owned, nothing group- or other-writable |
| P4 | 3 files, 35 passed, 0 failed (rehearsal, backup, trusted runtime), retries off; throwaway copy removed |
| P5 | `/var/backups/olo/m3-accept-20261204`: backup exit 0, 3069 entries, all 3 databases `ok`, nothing held open; `verify` ok; 151 MB, root:root 0700 |
| P6 | Restore `ok` with no problems. Beyond the checklist: a second restore compared with the live home table by table, schema included, for all three databases: identical; no other file differs (the databases differ as bytes only because the backup is a consistent copy without `-wal`/`-shm`). Check copies removed |
| S1 | `olo-accept-agent` (999) and `olo-accept-exec` (998), both in `olo-accept-ledger`; `builder` (1000) added to `olo-accept-ops` only; `olo_hs` unchanged |
| S2, S3 | `/var/lib/olo/accept` root 0755. Install `/opt/olo/owner`: everything root-owned, nothing group- or other-writable; `app` links to a root-owned release |
| S4 | Writable plugin copy refused: exit 2, `olo-boot: refusing to run untrusted code` naming it. Re-pointed: exit 0, no `olo-boot:` line. Scratch home removed |
| C3 | `plugins/olo` → the install (link owned by `olo_hs`); `olo --help` as the owner exit 0, no `olo-boot:` line |
| C4 | Scrub exit 0: 37 → 35 tables (the two empty legacy tables), the 13 authoritative tables identical, integrity ok |
| C5 | Ledger 2750, `olo.db*` 0640, `olo_hs:olo-accept-ledger`; `credentials` 0700/0600 `olo_hs`; `$H/olo` → `$V/ledger`; data identical to C4 |
| C6 | Shims rewritten from the install with M3's options (`--extract-max-calls 0` kept); 0 of 3 name `/mnt/c`; all 3 pass the boot's check; jobs `olo-gmail-livetest` (5m), `olo-gcal-livetest` (15m), `olo-hindsight-accept` (1m), each on `/opt/olo/owner/bin/python3`. Nothing schedules them |
| C7 | Provisioned with operator `builder`, local outbox (no compose credential), mailbox bound to the grant's account. `olo-exec-accept` active and enabled as `olo-accept-exec`; both sockets up in 2 s. Agent home `$V/agent`: `link-ledger` exit 0 (agent restricted to `olo_customer_context`), `actions connect` exit 0, 0 open requests. Operator enrolment left to the operator at the time; since done with `--os-auth` (§7) |
| C8 | Hindsight started as `olo_hs`, `healthy` in 10 s, listening on 127.0.0.1:18800 only (LLM provider `none`, auto-consolidation off). Reconcile: 133 confirmed, 0 missing, 0 drifted, 0 unexpected |
| V1 | Agent: every ledger write refused (`sql_write`, file, `-wal`, `-shm`, replace, plant), read ok; refused `$V/exec/state`, `$V/exec/op`, `executor.json`, `$H`, the credentials |
| V2 | Executor: the same ledger result; unit user `olo-accept-exec`; refused `$H` and the credentials. `builder` is refused the ledger, the executor's state and configuration, `$H` and the agent's home |
| V3 | `olo-operator pending` as `builder`: exit 0, 0 open requests. The agent's `hermes olo actions pending`: exit 0, 0 open requests |
| State | No timer or `olo-cron` unit; no Hermes process; last ingest run still 2026-11-27 (no ingestion ran); no Olo process maps `/mnt/c` |

**Deviations and observations**

- **Operator enrolment (C7)** was left to the operator at the time. Resolved: `builder` was enrolled with `--os-auth` on 2026-12-04 (§7); no passphrase is needed.
- **Three root-owned files in `$H`**, made on 2026-11-30 by a root-run Hermes before M4 and kept as they were: `auth.lock`, `cache/tool_discovery_cache.json` and `backups/config/config.yaml.good.20261130-061551`. The dry run could not see them (its copy was re-owned). Effect today: owner commands print the non-fatal `Could not back up ... config.yaml (good): Permission denied`; every step still passed. They were not changed then. Resolved: given to `olo_hs` on 2026-12-04; before C9 no file in `$H` was owned by anyone else.
- **Hindsight after a WSL restart.** The executor is an enabled unit and returns with WSL. Hindsight was started by C8; while C9's timer is not enabled to run its supervisor job, it stays stopped after a WSL restart (start it again with C8's command).

**Rollback** is lossless from here: §4, with `BK=/var/backups/olo/m3-accept-20261204`. The backup is kept root-only for 14 days (A2): delete it on 2026-12-18 (V6).

## 7. Executor upgrade to `eaf958b026` and operator enrolment, 2026-12-04

Authorized by the operator: deploy `eaf958b0260d91caeabb95a6252d12db56de1db2` to the executor and enrol `builder` with `--os-auth`. A6 is still not given. Raw outputs: `/root/olo-cutover-20261204/deploy-eaf958b026/` (root-only).

| Step | Result |
|---|---|
| Source | `/opt/olo/src-eaf958b026`: HEAD equals the SHA, clean, every file root-owned, nothing group- or other-writable. From `40d9622c35` only `olo/executor/` changed, so the owner's install (`/opt/olo/owner`, ingestion and the plugin) stays at `40d9622c35` |
| Tests | From a throwaway clone of that source: 5 files, 66 passed, 0 failed (operator binding, operator service under systemd, operator command, executor isolation, trusted runtime) |
| Upgrade | Executor stopped, then `install.provision` re-run with C7's arguments from the new source. The `code` link moved from `releases/r-407yospb` to `releases/r-ecrj18vd` in one rename (the previous release kept, as designed); launchers root-owned. The ledger, `executor.json`, the unit file, directory modes, outbox and credentials are byte-identical before, after and once restarted; `exec.db` rows identical (it held none), its schema gained `operators.os_auth`. The deployed `olo/` is identical to the commit |
| Service | Active in 1 s, enabled, `User=olo-accept-exec`, run through `bin/olo-boot.py`; no error in the journal. `op/` 0750 `olo-accept-exec:olo-accept-ops`, `run/` 0750 `olo-accept-exec:olo-accept-agent`, `executor.json` 0640 `root:olo-accept-exec`. `draft_writer` local (default); no compose credential |
| Isolation | Agent and executor: every ledger write refused, read ok. The agent is refused the executor's state, operator directory, configuration, `$H` and the credentials; `builder` is refused the ledger file, the executor's state and configuration, `$H` and the agent's home. Neither can write the installed operator command or code |
| Enrolment | `enroll ... builder builder --os-auth`: exit 0. One operator: `builder`, uid 1000, `os_auth` 1, no salt or verifier, not revoked; event `operator_enrolled` "authenticated by its OS user" |
| Who can decide | On the live sockets: `builder` reaches `pending` and the approval check; the agent cannot connect to the operator socket and its approval on its own socket is `not_permitted`; the executor's identity and root are `peer_refused`; `olo_hs` cannot connect to either. On a copy of the live store: a decision as `builder` with no passphrase is accepted from uid 1000 only (999, 998, 1001 and 0 refused), and refused from 1000 when a passphrase is sent. These probes left four refusal events in the executor's log |
| Terminal confirmation | No request exists on the live store, so the prompt was not reached live (a piped `approve` of an unknown request stops at `NO SUCH REQUEST`). The deployed code is the commit whose systemd rig test runs the installed command on a pseudo-terminal: a pipe is `NO TERMINAL`, another word `NOT CONFIRMED`, nothing approved; `approve` typed creates the local draft |

### Proposed: disable WSL interop (applied in §8)

`/etc/wsl.conf` today holds only `[boot] systemd=true`. Proposed content:

```
[boot]
systemd=true

[interop]
enabled=false
appendWindowsPath=false
```

- **Why.** The interop sockets under `/run/WSL` are writable by every Linux user. Interop execution is off today only because no `WSLInterop` binfmt entry is registered under systemd; a WSL update can register it again, and then any identity, the business agent's included, could start Windows programs as the Windows user. Disabling it removes the Linux-to-Windows direction for every identity.
- **What stays.** `wsl -u root ...` from Windows (the direction this runbook uses), the `/mnt/c` mount, systemd and every Olo unit. No Olo code starts a Windows program. `appendWindowsPath=false` only removes Windows directories from Linux `PATH` (Olo's services already run with `env -i`).
- **Applying it** needs a WSL restart (`wsl --shutdown`, then any `wsl` command), the operator's decision. Afterwards: `olo-exec-accept` starts by itself; Hindsight stays stopped until `$OWNER $OWN/bin/hermes olo hindsight start` (C8) while C9 is not given. Check `ls /proc/sys/fs/binfmt_misc/` shows no `WSLInterop`, and `/mnt/c/Windows/System32/whoami.exe` fails as each identity.

## 8. WSL interop disabled and the host restarted, 2026-12-04

Authorized by the operator: apply §7's `[interop]` change, restart WSL, verify. A6 is still not given. Raw outputs: `/root/olo-cutover-20261204/interop/` (root-only; `wsl.conf.orig` is the backup, `pre/` and `post/` the baselines).

| Step | Result |
|---|---|
| Before | `/etc/wsl.conf` backed up (identical, 0600). No Olo dependency on Linux-to-Windows execution: the only `/mnt/c` mentions in the three trusted trees are two offline benchmark scripts' default read path; no Olo module imports the core code that starts Windows programs (clipboard, terminal and similar interactive features); units, live configuration and shims name none; no process runs from `/mnt`. Even with interop enabled, no identity (root included) could start `whoami.exe`, directly or through `/init` |
| Applied | `[interop] enabled=false`, `appendWindowsPath=false` appended in one rename; `[boot] systemd=true` bytes unchanged, 0644 `root:root` |
| Restart | `wsl --shutdown`, then `wsl -u root`. WSL reported its NAT networking setup failed and fell back to VirtioProxy (Windows-side networking, not changed here; Olo uses only loopback) |
| 1 systemd | PID 1 `systemd`, `is-system-running` = running, no failed unit |
| 2 Executor | Started by itself at boot: active, enabled, `User=olo-accept-exec`, 0 restarts, no journal error; `op/`, `run/`, `executor.json` modes as in §7; `draft_writer` local, no compose credential |
| 3 Interop | Sessions get no `WSL_INTEROP` and no Windows `PATH` entries (root session, `builder` login, systemd manager). A `WSLInterop` binfmt entry was present about a minute after boot and gone a minute later; either way it only hands the program to `/init`. With a `builder` WSL session open, every identity (agent, executor, `olo_hs`, `builder`, root) through both `/run/WSL` sockets: 20 of 20 attempts to run `cmd.exe` creating a marker file in Windows failed (`accept4 failed 110`: Windows never connects back), no marker appeared, `whoami.exe` printed nothing. Not explained: one earlier round of four `/init` calls returned exit 0 with no output and could not be reproduced. The `/run/WSL/2_interop` socket stays mode 777 (WSL's own); the refusal happens on the Windows side |
| 4 Launcher, plugin | The three shims boot through `$OWN/bin/python3`; plugin link `olo_hs` → `$OWN/app/olo/hermes_plugin`; `hermes olo --help` as the owner exit 0; cron jobs defined, no timer or `olo-cron` unit; `olo-operator pending` as `builder` and `hermes olo actions pending` as the agent: 0 open requests |
| 5 Hindsight | Stopped after the restart (no supervisor while C9 is not given). `hermes olo hindsight start`: healthy in 10 s; reconcile: 133 confirmed of 133, drifted 0, missing 0, unexpected 0 |
| 6 Baseline | Taken before any probe: the four SQLite stores logically identical, 194 files byte-identical but `agent/logs/agent.log` (the baseline is its exact prefix; the additions are plugin-load lines from two `hermes olo actions pending` runs of these checks), 255 paths' modes and owners identical, outbox unchanged. Since then `exec.db` gained only one `peer_refused` event (the executor identity's probe) |
| 7 Operator | `builder`: uid 1000, `os_auth` 1, no salt or verifier. On the live sockets `builder` reaches the operator socket only, the agent the business socket only, the executor identity is `peer_refused`, `olo_hs` reaches neither. On a copy of the store, a decision with no passphrase is accepted from uid 1000 only and refused from 1000 with a passphrase. The running code is `eaf958b026` with its terminal gate |
| Isolation | Agent and executor: every ledger write refused; the agent and `builder` refused the closed paths of §7 |
| Unchanged | No ingestion run since 2026-11-27, no timer, no OAuth, Gmail, Calendar or mail action |

## 9. A6: C9 run, stopped on an expired Google grant, 2026-12-04

Authorized by the operator: A6, that is C9 and V4/V5, with the existing read-only grant and `--extract-max-calls 0`. The instruction was to stop scheduling if an authorization or credential check failed, without reconnecting OAuth. That is what happened. Raw outputs: `/root/olo-cutover-20261204/a6/` (root-only; `pre_c9_ledger_all.json` and `post_c9_ledger_all.json` are the table-by-table digests).

**Preflight, all passed**

| Check | Result |
|---|---|
| Install | Owner source `40d9622c35` and executor source `eaf958b026`: clean, root-owned, nothing group- or other-writable; `/opt/olo/owner` likewise. Plugin link into the install. No file in `$H` owned by anyone but `olo_hs` |
| Identities | `olo_hs` 1001; `olo-accept-agent` 999 and `olo-accept-exec` 998 in `olo-accept-ledger`; `builder` 1000 in `olo-accept-ops` |
| Executor, operator | Active and enabled as `olo-accept-exec`; one operator, `builder`, uid 1000, `os_auth` 1, not revoked; 0 requests; `draft_writer` local, no compose credential |
| Hindsight | `healthy`, last reconcile 133 confirmed, 0 drifted, missing or unexpected |
| Backup | `/var/backups/olo/m3-accept-20261204`: 0700 `root:root` under a 0700 parent, 151 MB, `verify` ok |
| Network | As `olo_hs`, over WSL's VirtioProxy fallback: `oauth2`, `gmail` and `www.googleapis.com` resolve and complete TLS in 0.1 to 0.2 s (unauthenticated `GET /`: 404). Not a blocker; nothing changed |
| Schedulers | No Olo or Hermes process besides the executor and Hindsight; no timer, crontab, `/etc/cron.d` entry, user unit or lingering user; no Windows scheduled task. The four other homes holding a copy of the grant (`/root/olo_live_home`, `/root/olo_m2b_home`, `acceptB`, `acceptE2`): not open by any process, unchanged since 2026-11-27/28 |
| Jobs | `olo-gmail-livetest` (5m), `olo-gcal-livetest` (15m), `olo-hindsight-accept` (1m): script jobs on `$OWN/bin/python3`, no agent, model, provider or prompt, delivery local. Both monitors `--extract-max-calls 0`, `--projection-max-prose-docs 0`; Hindsight's LLM and decision providers `none`. No paid call is possible |
| Grant | Unchanged since the restart baseline; 0600 `olo_hs`; scopes as in §1 (read-only). Refresh token issued 2026-11-27 10:17 UTC |

**C9 and the first run**

| Step | Result |
|---|---|
| Ledger baseline | Taken at 10:52:06 UTC, before the first tick (all 35 tables; integrity ok) |
| C9 | The checklist's command wrote `olo-cron-olo_hs.service` (oneshot, `User=olo_hs`, `hermes cron tick`, `UMask=0077`, `NoNewPrivileges=yes`) and `.timer` (every 1 min), both 0644 root; `daemon-reload`; `enable --now` exit 0 |
| First tick | 10:52:50 to 10:52:53 UTC, all three jobs. `olo-hindsight-accept` ok. **`olo-gmail-livetest` and `olo-gcal-livetest` failed**: `GoogleAuthRevoked: google auth revoked or expired for account 'livetest'` (Testing-mode tokens expire 7 days after consent). The token was issued 7 days and 35 minutes earlier |
| Stopped | `systemctl disable --now olo-cron-olo_hs.timer` at 10:53:11 UTC: timer disabled and inactive, no tick running. Exactly one tick ran. The unit files stay in `/etc/systemd/system`, disabled |
| Not done | No OAuth reconnect, scope change or other repair. The grant file is byte-identical |

**What the one tick changed in the ledger** (integrity ok)

| Table | Before → after | Why |
|---|---|---|
| `ingest_runs` | 199 → 201 | One `failed` run per source, 0 fetched, 0 inserted |
| `sync_checkpoints` | unchanged | Gmail still at 2026-11-27 23:05 UTC, Calendar at 23:01 UTC. Checkpoint continuity is preserved for the next run |
| `audit_events` | 737 → 741 | `run.started` and `run.failed` for each source |
| `pipeline_health` | 10 rows updated | `ingest` failed for both sources; identity, commitment, projection and operator stages ok |
| `signal_resolution` | 371 rows, 6 updated | By design, `run_source` runs the commitment and projection stages over signals already ingested, even when the fetch fails. Five Calendar signals ingested on 2026-11-27 and still pending were processed with no model (0 attempts): 4 applied, 1 skipped as a stale revision; 1 more stays pending (`no_commitment`) |
| `commitments`, `commitment_versions`, `commitment_aliases` | 12 → 13, 25 → 28, 14 → 16 | From those Calendar signals: an existing commitment gained version 3 (restored) and 4 (cancelled); one new `meeting` commitment at version 1 |
| `hindsight_projection`, `hindsight_operations`, `hindsight_operation_docs` | 133 → 136, 23 → 24, 150 → 159 | One retain of 9 documents (0 prose): 3 new, 6 updated in place. It stays `submitted` and the 9 outbox rows `pending` until a projection run settles it |

No Gmail signal, contact or identifier changed.

**After stopping**

| Check | Result |
|---|---|
| Hindsight | `healthy`. Reconcile: the server holds 136 documents, as the ledger wants; 127 confirmed, 0 drifted, 0 missing, 0 unexpected; the 9 in flight are left to the projection stage |
| Isolation | The agent and the executor: every ledger write refused, read ok; the agent is refused the executor's state, operator directory and configuration, `$H` and the credentials; `builder` is refused the ledger, the executor's state and configuration, `$H` and the agent's home. Ledger 2750, `olo.db*` 0640 `olo_hs:olo-accept-ledger`, credentials 0700 |
| Executor | Active as `olo-accept-exec`, `draft_writer` local, no compose credential, 0 requests |
| Journal | Since C9: no traceback and no `olo-boot:` line (`olo-cron-olo_hs`, `olo-exec-accept`); no Olo process maps `/mnt/c`; shims unchanged |
| V4, V5 | **Not passed**: no run succeeded, and the checkpoints did not advance because nothing could be fetched |

**Before ingestion can resume** (each step is the operator's decision)

1. Renew the read-only grant. `hermes olo google connect --account livetest` as `olo_hs` is an OAuth consent, the operator's step. The scopes must stay `gmail.readonly`, `calendar.events.readonly` and `calendar.calendarlist.readonly`.
2. The OAuth app is in Testing mode, so a renewed grant expires again after 7 days. Either renew it weekly, or move the app to production publishing status in Google Cloud Console.
3. Re-enable: `systemctl enable --now olo-cron-olo_hs.timer`, then V4/V5 again. The first successful runs settle the pending Hindsight retain, and Gmail resumes from its 2026-11-27 checkpoint. If Google has pruned that history, the run records `gmail.history_gap` and backfills.

**Rollback.** The ledger now holds state from 2026-12-04 that the backup does not have: the two failed runs and the Calendar processing above. Restoring `/var/backups/olo/m3-accept-20261204` would discard it. Preserve the current state and these logs. The backup stays root-only until 2026-12-18 (V6).

**While the timer is disabled,** Hindsight has no supervisor. After a WSL restart, start it with C8's command.

## 10. A6 resumed: grant renewed, V4 and V5 passed, 2026-12-04

The operator chose to stay in Google's Testing mode and renew the existing `livetest` grant. Raw outputs: `/root/olo-cutover-20261204/a6/` (root-only; `livetest.json.pre-renew` is the replaced grant).

| Step | Result |
|---|---|
| Consent link | `hermes olo google connect --account livetest --manual`, run as `olo_hs` through `$OWN/bin/hermes`. Its stdin was a FIFO that root held open, so the operator's redirect reached the same process; the PKCE verifier never left its memory. The client file was built from the grant's own client in a private tmpfs directory and deleted afterwards. The link was checked before it was handed over: `accounts.google.com`, the grant's client, exactly `gmail.readonly`, `calendar.events.readonly` and `calendar.calendarlist.readonly`, `access_type=offline`, `prompt=consent`, PKCE S256, redirect `http://127.0.0.1:<port>/`. It went to the operator in a local file, not printed |
| Consent | The operator signed in and approved, then supplied the redirect URL. `connect` exit 0. The new grant has the same mailbox (address hash compared) and the same client as before, exactly the three read-only scopes, profile `full_v1`, status `testing`. Refresh token issued 2026-12-04 11:15:47 UTC. File 0600, now owned `olo_hs:olo_hs`, as the connect tool writes it (previously `olo_hs:olo-accept-ledger`; with mode 0600 the group has no access). One audit event, `google.connected` |
| Grant check | `hermes olo google status --check`: `live check: OK (token refreshed)`, 7.0 days remaining. Nothing written to Google |
| Resume | Pre-resume ledger baseline taken, then `systemctl enable --now olo-cron-olo_hs.timer` at 11:16:23 UTC. No other timer, crontab or Hermes process |
| V4 Gmail | Run at 11:17:23: `succeeded`, 20 batches, 55 fetched, 55 inserted, 0 duplicates, 0 conflicts. Next run at 11:23:09: `succeeded`, 0 fetched (caught up). The cursor advanced from the 2026-11-27 checkpoint with no history gap (`gmail.history_gap`: 0), so continuity held |
| V4 Calendar | Run at 11:17:23: `succeeded`, 6 batches, 29 fetched, 29 inserted, 0 duplicates, 0 conflicts. The cursor advanced from the 2026-11-27 checkpoint |
| Processing | 84 new signals (55 Gmail, 29 Calendar). Gmail: 53 skipped, 2 pending. Calendar: 17 resolved, 12 pending. Pending signals wait for later runs, and Gmail prose needs extraction, which stays off (`--extract-max-calls 0`). No model attempt since the resume. One new contact (3 → 4) and one new `meeting` commitment. Pipeline health: every stage `ok` for both sources |
| Ledger | Integrity ok, 0 foreign-key violations, schema unchanged (35 tables). Changed since the resume baseline: `signals` and `signal_resolution` 371 → 455, `gmail_message_state` 100 → 128, `content_blobs` 158 → 188, `contacts` and `contact_identifiers` 3 → 4, `commitments` 13 → 14, `commitment_versions` 28 → 35, `commitment_aliases` 16 → 17, `ingest_runs` 201 → 204, `audit_events` 742 → 775 (27 `batch.committed`, 3 `run.started`, 3 `run.succeeded`), and the Hindsight outbox below. Nothing was reset or rolled back |
| V5 Hindsight | `healthy`, 0 failures. §9's pending retain settled `completed` on the first run. A new retain of 44 documents (0 prose) completed. Outbox: 172 confirmed, none pending. Reconcile: 172 confirmed, 0 drifted, 0 missing, 0 unexpected; the server holds 172 |
| Journal, runtime | Since the resume: 7 ticks finished, 0 failed, no traceback, no `olo-boot:` line (`olo-cron-olo_hs`, `olo-exec-accept`). No Olo process maps `/mnt/c`. Shims unchanged |
| Isolation | Re-checked with ingestion live. Agent and executor: every ledger write refused, read ok. The agent is refused the executor's state, operator directory and configuration, `$H` and the credentials. `builder` is refused the ledger, the executor's state and configuration, `$H` and the agent's home. Ledger 2750 and `olo.db*` 0640 `olo_hs:olo-accept-ledger`, credentials 0700 |
| Executor | Active as `olo-accept-exec`, `draft_writer` local, no compose credential, 0 requests |

**Operating notes**

- **Weekly renewal.** Testing-mode grants last 7 days. Renew by 2026-12-11 11:15 UTC with the same flow. After expiry, runs fail with `GoogleAuthRevoked`, and the commitment and projection stages still process what is already ingested (§9).
- **Hindsight** now has its supervisor job (every minute), so it no longer needs a manual start after a WSL restart while the timer is enabled.
- **Rollback** to the 12-04 backup would discard everything ingested since. Keep the current state; the backup stays root-only until 2026-12-18 (V6).
