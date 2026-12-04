# M4 cutover checklist: the M3 host onto the protected install

**Status, 2026-12-04: cut over through C8 and validated (V1 to V3) under A5. Live ingestion is not enabled: A6 is not given and C9 has not run. The operator's passphrase enrolment is outstanding. The record is §6.** This is the executable form of [MIGRATION_RUNBOOK.md](MIGRATION_RUNBOOK.md) §5. The runbook explains each step. This file gives the exact commands, expected results and gates. It authorizes nothing.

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
- [x] **C8** Hindsight: `$OWNER $OWN/bin/hermes olo hindsight start`. Then `hindsight status` must probe `healthy` within 5 minutes, and `hindsight reconcile` must show 133 confirmed, 0 missing, 0 drifted.
- [x] **V1 to V3** Run runbook §5 V1 to V3: agent and executor cannot write the ledger and can read it; the agent is refused the executor's state, operator directory, configuration, `$H` and the credentials; `olo-operator pending` works from the operator login: `runuser -u builder -- $V/exec/bin/olo-operator pending`.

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
| C7 | Provisioned with operator `builder`, local outbox (no compose credential), mailbox bound to the grant's account. `olo-exec-accept` active and enabled as `olo-accept-exec`; both sockets up in 2 s. Agent home `$V/agent`: `link-ledger` exit 0 (agent restricted to `olo_customer_context`), `actions connect` exit 0, 0 open requests. **Operator enrolment not done**: the passphrase is the operator's to type |
| C8 | Hindsight started as `olo_hs`, `healthy` in 10 s, listening on 127.0.0.1:18800 only (LLM provider `none`, auto-consolidation off). Reconcile: 133 confirmed, 0 missing, 0 drifted, 0 unexpected |
| V1 | Agent: every ledger write refused (`sql_write`, file, `-wal`, `-shm`, replace, plant), read ok; refused `$V/exec/state`, `$V/exec/op`, `executor.json`, `$H`, the credentials |
| V2 | Executor: the same ledger result; unit user `olo-accept-exec`; refused `$H` and the credentials. `builder` is refused the ledger, the executor's state and configuration, `$H` and the agent's home |
| V3 | `olo-operator pending` as `builder`: exit 0, 0 open requests. The agent's `hermes olo actions pending`: exit 0, 0 open requests |
| State | No timer or `olo-cron` unit; no Hermes process; last ingest run still 2026-11-27 (no ingestion ran); no Olo process maps `/mnt/c` |

**Deviations and observations**

- **Operator enrolment (C7) is outstanding.** It needs the operator's new passphrase (at least 12 characters) and was left to the operator. Until it is done `olo-operator approve` cannot succeed; nothing else depends on it.
- **Three root-owned files in `$H`**, made on 2026-11-30 by a root-run Hermes before M4 and kept as they were: `auth.lock`, `cache/tool_discovery_cache.json` and `backups/config/config.yaml.good.20261130-061551`. The dry run could not see them (its copy was re-owned). Effect today: owner commands print the non-fatal `Could not back up ... config.yaml (good): Permission denied`; every step still passed. They were not changed. Decide before C9 whether to give them to `olo_hs` (its own directories already let it replace them, so no one gains access).
- **Hindsight after a WSL restart.** The executor is an enabled unit and returns with WSL. Hindsight was started by C8; until C9's timer runs its supervisor job, it stays stopped after a WSL restart (start it again with C8's command).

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
