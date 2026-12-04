# M4 cutover checklist: the M3 host onto the protected install

**Status, 2026-12-04: complete and ready for the cutover decision. A1 to A4 are answered; A5 (cutover) and A6 (live ingestion) are not given. Nothing here has been run on the live home.** This is the executable form of [MIGRATION_RUNBOOK.md](MIGRATION_RUNBOOK.md) §5. The runbook explains each step. This file gives the exact commands, expected results and gates. It authorizes nothing.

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
| A5 | **Go-ahead for the cutover** (S1 to C8), naming the approved commit | **Not given** | before S1 |
| A6 | **Separate go-ahead for live ingestion** (C9 enables the timer) | **Not given** | C9 |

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

- [ ] **P1** A5 given, naming the commit `$SHA` checks out. (A1 to A4: answered 2026-12-04.)
- [ ] **P2** Each of these prints nothing:
  ```
  pgrep -af 'hermes|olo|hindsight' ; find /proc/[0-9]*/fd -lname "$H/*" 2>/dev/null
  systemctl list-timers --all | grep -iE 'olo|hermes' ; ls /etc/cron.d ; crontab -l -u olo_hs ; crontab -l -u root
  ls $H/businesses/*/.pg0/instances/*/data/postmaster.pid 2>/dev/null
  ```
  On Windows: `Get-ScheduledTask | Where-Object TaskName -match 'hermes|olo|wsl'` prints nothing.
- [ ] **P3** Verified source:
  ```
  mkdir -p -m 0755 /opt/olo
  git clone -q "<origin URL, or the local checkout>" $SRC && git -C $SRC checkout -q $SHA
  test "$(git -C $SRC rev-parse HEAD)" = "$SHA" && test -z "$(git -C $SRC status --porcelain)" && echo OK
  chown -R root:root $SRC && chmod -R go-w $SRC
  ```
  The commit hash is what is verified. Cloning from the local checkout is acceptable only because of this check.
- [ ] **P4** Tests, from a throwaway copy so `$SRC` stays pristine. All must pass:
  ```
  git clone -q $SRC /var/tmp/olo-p4 && cd /var/tmp/olo-p4 && chmod 755 .
  unshare -n bash -c 'ip link set lo up; HERMES_PYTHON=/root/olo_linux_venv/bin/python HERMES_TEST_FILE_RETRIES=0 scripts/run_tests.sh tests/olo/test_migration_rehearsal.py tests/olo/test_migration_backup.py tests/olo/test_trusted_runtime.py'
  cd / && rm -rf /var/tmp/olo-p4
  ```
- [ ] **P5** Backup, then verify. Expect `"ok": true`; exit 3 means a process held a database, so abort:
  ```
  mkdir -p -m 0700 /var/backups/olo
  /root/olo_linux_venv/bin/python -I -S $SRC/scripts/olo/m4/migration_backup.py backup $H $BK
  /root/olo_linux_venv/bin/python -I -S $SRC/scripts/olo/m4/migration_backup.py verify $BK
  ```
- [ ] **P6** Restore check, `ok` with no problems, then delete the check copy:
  ```
  /root/olo_linux_venv/bin/python -I -S $SRC/scripts/olo/m4/migration_backup.py restore $BK /var/tmp/olo-restore-check
  rm -rf /var/tmp/olo-restore-check
  ```

### Staging (new identities and code; the home untouched)

- [ ] **S1** Identities. The operator is the existing login `builder` (A1); it is only added to the operators' group:
  ```
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin olo-accept-agent
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin olo-accept-exec
  groupadd --system olo-accept-ledger && usermod -aG olo-accept-ledger olo-accept-agent && usermod -aG olo-accept-ledger olo-accept-exec
  groupadd --system olo-accept-ops && usermod -aG olo-accept-ops builder
  ```
- [ ] **S2** `mkdir -p -m 0755 /var/lib/olo/accept`
- [ ] **S3** Install. It is refused if the source or interpreter could be changed by anyone but root:
  ```
  $PY -c 'import sys; from pathlib import Path; from olo.executor import install; print(install.install_app(Path(sys.argv[1]), source=Path(sys.argv[2])))' $OWN $SRC
  ```
- [ ] **S4** Plugin boundary on the installed launcher, on a scratch home. Run the block in runbook §5 S4. Expect exit non-zero with `olo-boot: refusing to run untrusted code` naming the writable copy; then, re-pointed, exit 0 with no `olo-boot:` line. Executed exactly as written on 2026-12-03.

### Cutover

- [ ] **C1** P2 again: all empty. From here to C9 nothing runs the M3 shims.
- [ ] **C2** Hindsight stays stopped until C8.
- [ ] **C3** Re-point the plugin and check it:
  ```
  ln -sfn $OWN/app/olo/hermes_plugin $H/plugins/olo && chown -h olo_hs:olo_hs $H/plugins/olo
  readlink -f $H/plugins/olo                       # under /opt/olo/owner/
  $OWNER $OWN/bin/hermes olo --help >/dev/null; echo $?   # 0, and no olo-boot: line
  ```
- [ ] **C4** **IRREVERSIBLE** (backup only). The scrub: `$OWNER $OWN/bin/hermes olo status`, exit 0.
- [ ] **C5** Share the ledger:
  ```
  $PY -c 'from pathlib import Path; from olo.executor import install; install.share_ledger(Path("/home/olo_hs/accept/home"), Path("/var/lib/olo/accept/ledger"), owner="olo_hs", group="olo-accept-ledger")'
  stat -c '%a %U:%G %n' $V/ledger $V/ledger/olo.db* $V/ledger/credentials ; readlink $H/olo
  ```
  Expect 2750 on the ledger, 0640 on `olo.db*`, 700 and `olo_hs` on `credentials`, and `$H/olo` → `$V/ledger`.
- [ ] **C6** Rewrite the shims with M3's exact options, read from each old shim and never printed:
  ```
  for S in gmail gcal; do /usr/bin/python3 -I -c 'import ast, os, re, sys; shim, own, home = sys.argv[1:]; a = ast.literal_eval(re.search(r"_r\.main\((\[.*\])\)", open(shim).read()).group(1)); c = ["runuser", "-u", "olo_hs", "--", "env", "-i", "HOME=" + home, "HERMES_HOME=" + home, "PATH=/usr/bin:/bin", own + "/bin/hermes", "olo", "setup", *a, "--hindsight-venv", "/root/olo_m3_hindsight_venv", "--hindsight-hf-home", "/var/cache/huggingface", "--schedule", "--force"]; os.execvp(c[0], c)' "$H/scripts/olo_monitor_${S}_livetest.py" $OWN $H; done
  grep -l /mnt/c $H/scripts/*.py            # prints nothing
  for f in $H/scripts/*.py; do $OWNER $OWN/bin/python3 -c 'import sys; open(sys.argv[1], "rb").close()' $f || echo "REFUSED $f"; done
  ```
  M3's options are kept, `--extract-max-calls 0` included: no model is called. Expect jobs `olo-gmail-livetest`, `olo-gcal-livetest` and `olo-hindsight-accept`, each on `$OWN/bin/python3`.
- [ ] **C7** Executor, operators, agent:
  ```
  $PY -c 'import json, sys; from pathlib import Path; from olo.executor import install; V = Path("/var/lib/olo/accept"); acct = json.loads((V / "ledger/credentials/google/livetest.json").read_text())["email_address"]; install.provision(V / "exec", "accept", exec_user="olo-accept-exec", agent_user="olo-accept-agent", operator_users=sys.argv[2:], operator_group="olo-accept-ops", ledger=V / "ledger/olo.db", outbox=True, source=Path(sys.argv[1]), mailbox=(acct, "gmail_livetest"))' $SRC builder
  $PY -c 'from pathlib import Path; from olo.executor import install; print(install.systemd_unit(Path("/var/lib/olo/accept/exec"), "accept", "olo-accept-exec"))' > /etc/systemd/system/olo-exec-accept.service
  systemctl daemon-reload && systemctl enable --now olo-exec-accept && systemctl is-active olo-exec-accept
  ```
  Enrol the operator `builder` (A1). The operator types a **new** passphrase on stdin; it is not reused from anywhere:
  ```
  runuser -u olo-accept-exec -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /root/olo_linux_venv/bin/python -I -S $V/exec/bin/olo-boot.py executor enroll $V/exec/executor.json builder builder
  ```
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
- [ ] **C8** Hindsight: `$OWNER $OWN/bin/hermes olo hindsight start`. Then `hindsight status` must probe `healthy` within 5 minutes, and `hindsight reconcile` must show 133 confirmed, 0 missing, 0 drifted.
- [ ] **V1 to V3** Run runbook §5 V1 to V3: agent and executor cannot write the ledger and can read it; the agent is refused the executor's state, operator directory, configuration, `$H` and the credentials; `olo-operator pending` works from the operator login: `runuser -u builder -- $V/exec/bin/olo-operator pending`.

**Gate A6.** Stop here until the operator gives the separate go-ahead for live ingestion. Until then rollback is lossless.

- [ ] **C9** **No clean rollback after this.**
  ```
  $PY -c 'from pathlib import Path; from olo.executor import install; [Path("/etc/systemd/system", n).write_text(t) for n, t in install.scheduler_units(Path("/opt/olo/owner"), "olo_hs", Path("/home/olo_hs/accept/home")).items()]'
  systemctl daemon-reload
  systemctl enable --now olo-cron-olo_hs.timer      # only on A6
  ```
- [ ] **V4, V5** After the first timer runs: `succeeded` ingest runs for both sources, the checkpoints advanced, Hindsight `healthy`. The journal (`journalctl -u olo-cron-olo_hs -u olo-exec-accept`) shows no traceback and no `olo-boot:` line, and nothing maps `/mnt/c`.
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
| Olo retrieves the customer's history | `olo_customer_context`: ledger first, Hindsight memories labelled (dry run: 3 customers verified, recall ok) | The agent needs a model provider to converse (paid calls) |
| The confirmed appointment and the pending requested change | The ledger models both. Calendar moves apply without a model | Gmail prose is not extracted: M3 runs `--extract-max-calls 0`. A reschedule *email* needs extraction enabled: a DeepSeek key file for the owner and a call cap above 0, which means paid calls |
| A business-approved reply draft | Proposal, operator approval and duplicate refusal work; the draft goes to the local outbox (`$V/exec/state/outbox`) | A draft *in Gmail* needs the executor's own `gmail.compose` grant, `draft_writer: gmail` and the supervised live check (ACTION_BOUNDARY §9.10) |
| An approved Calendar update | Olo reads Calendar only, and has no Calendar write path. A change the business makes in Calendar is ingested and applied | An Olo-proposed, operator-approved Calendar write would be a new action, scope and approval path |
| A manually sent reply reaches the customer | A person sends from Gmail: the Gmail draft, or the outbox text pasted into a reply. Olo never sends (ACTION_BOUNDARY §9.9) | Recognising the sent confirmation as `confirm_change` is prose extraction, as above. A Calendar move is recognised without a model |
