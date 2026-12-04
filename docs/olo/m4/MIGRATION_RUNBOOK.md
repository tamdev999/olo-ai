# M4: migrating the M3 host to the protected four-identity install

**Status, 2026-12-03: prepared and rehearsed. Not executed.** This document is a plan. It authorizes nothing: running the cutover (§5) is the operator's decision. Until then the M3 home, its ledger and its Google grants stay as they are.

The install it targets is the audited layout of [ACTION_BOUNDARY.md](ACTION_BOUNDARY.md) §1 and §6. This document adds what applying that layout to the existing M3 host needs: what is on the host (§1), the configuration chosen for it (§2), backup and rollback (§3), what the rehearsals showed (§4), the runbook (§5), compatibility (§6), and risks with a recommendation (§7). §8 records the acceptance evidence.

Throughout: **(F)** marks a fact observed on the host, **(A)** an assumption still to be checked at preflight.

## 1. Inventory of the M3 host (read-only, 2026-12-03)

The inventory read files, process tables and databases. It used `immutable=1` reads and opened nothing for writing. It did not start or stop any Olo process and did not touch Windows networking. WSL was idle; the inventory's first command started it, and it was not rebooted.

**Platform**
- (F) WSL2, Ubuntu 22.04, kernel 6.18, systemd enabled (`/etc/wsl.conf`: `systemd=true`) and running. 916 GB free on `/`.
- (F) The checkout is on `/mnt/c`: a 9p mount, mode 777, writable by every WSL user. `/mnt/c/oloai` is a link to it.

**Nothing Olo runs or is scheduled**
- (F) No Hermes, Olo or Hindsight processes; no process holds a file in the M3 home.
- (F) No user crontabs (root, `olo_hs`), nothing in `/etc/cron.d`, no systemd units or timers mentioning Olo or Hermes.
- (F) No Windows scheduled task mentions Hermes, Olo or WSL. A Windows-side `%LOCALAPPDATA%\hermes` exists with no Olo data.
- (F) The system `postgresql@14` serves on port 5432 and has a `hindsight` database. No acceptance home uses it: they use embedded pg0.

**Identities**
- (F) The users are `root`, `builder` (1000) and `olo_hs` (1001). The group `olo_hs` has no other member.
- (F) No Olo system users or groups exist yet.

**The M3 business: `/home/olo_hs/accept/home`** (owner `olo_hs`, 0700)
- (F) Business `accept`; Hindsight bank `olo-accept` on 127.0.0.1:18800.
- (F) Hindsight's embedded PostgreSQL 18.1 (pg0) lives under `businesses/accept/.pg0`, about 147 MB, and is stopped.
  - Its `instance.json` records absolute paths into this home.
  - Its `installation/` directories are 775: group-writable, but the group is `olo_hs` alone.
- (F) Hindsight's `.env` sets the LLM provider to `none`, ONNX embeddings, and the `rrf` reranker. The ONNX model is in `/var/cache/huggingface`, root's, read-only to all.
- (F) The Hindsight venv is `/root/olo_m3_hindsight_venv`. It is root's, nothing in it is writable by group or others, and it has no `.pth` files.
  - It is reached through the home's link `olo/hindsight-venv`.
  - The `hindsight_service` row in the ledger records the venv as `<home>/olo/hindsight-venv`, so the venv path depends on that link.
- (F) The ledger `olo/olo.db`: schema 5, `integrity_check` ok, 37 tables, and an empty `-wal`. Row counts include:
  - 3 contacts and 3 verified identifiers; 12 commitments with 25 versions;
  - 371 signals: 263 `gmail_livetest`, 108 `gcal_livetest`;
  - 100 Gmail message states; 133 Hindsight projections; 2 checkpoints.
- (F) The ledger holds **no pending customer request**.
- (F) The legacy tables `operator_credentials` and `operator_grants` exist, both empty, and there is no `olo_private/`.
  - Sharing will therefore be refused until the owner's scrub has run (ACTION_BOUNDARY §6 step 3).
  - No operator was ever enrolled in M3, so there is no passphrase to carry over or rotate.
- (F) Google: one credential, alias `livetest`, 0600, issued 2026-11-27, publishing status "testing".
  - Granted scopes: `gmail.readonly`, `calendar.events.readonly` and `calendar.calendarlist.readonly` (profile `full_v1`). No write scope.
  - Its account is a gmail.com address. It is read from the credential at cutover and never written into documents.
- (F) Of the 40 received mails in the ledger, 39 are addressed To that account alone. The executor accepts a reply to such a mail (ACTION_BOUNDARY §9.7). The other had several recipients and would be refused, which is correct.
- (F) `plugins/olo` links into the `/mnt/c` checkout.
- (F) Three shims in `scripts/` put the `/mnt/c` checkout first on `sys.path`:
  - `olo_monitor_gmail_livetest.py` and `olo_monitor_gcal_livetest.py` run ingestion with the S5 stages. Their options include commitments and projection, `--extract-max-calls 0`, and `--hindsight-registry` pointing into this home.
  - `olo_hindsight_accept.py` is the Hindsight supervisor.
- (F) `cron/jobs.json` is empty: no job is defined.
- (F) `config.yaml` carries the agent-profile restriction (memory off, `session_search` disabled).

**Other homes** (not migrated; left as evidence)
- (F) `/home/olo_hs/acceptB/home` and `/home/olo_hs/acceptE2/home`: per-run acceptance homes with the same layout.
- (F) `/root/olo_live_home` and `/root/olo_m2b_home` are early M1/M2 test homes.
  - Each defines gmail and gcal `livetest` cron jobs and holds its own credential copy. No scheduler runs them.
  - `olo_m2b_home` has a non-empty 4 MB `-wal`.
- (F) `/home/olo_hs/secure` and `/root` hold environment and client-secret files (names only were read).

**Interpreters**
- (F) `/root/olo_linux_venv` (root's) runs Python 3.14.9 from `/root/.hermes/tools`. `/root` and `/root/.hermes` are 0711.
  - Its only group- or other-writable entry is a root-owned `.lock` file at its top.
  - Its `hermes_agent` is an editable install mapped to `/root/olo-linux`, an 11-17 snapshot that is not a git repository. Under `-I -S` that mapping never runs (ACTION_BOUNDARY §1).
- (A) No other copy of the `livetest` grant is used by a scheduler outside WSL. Check at preflight.

## 2. Target configuration

The migration is **in place**. The M3 home keeps its path, because pg0's `instance.json` and the ingestion shims' options name it. The ledger owner stays `olo_hs`.

| Role | Identity | Home or root | Notes |
|---|---|---|---|
| Ledger owner | `olo_hs` (existing) | `/home/olo_hs/accept/home` (0700) | Runs only `/opt/olo/owner/bin/hermes` and `bin/python3` |
| Business agent | `olo-accept-agent` (new, system, nologin) | `/var/lib/olo/accept/agent` (0700) | Untrusted; reads the ledger through the ledger group |
| Executor | `olo-accept-exec` (new, system, nologin) | `/var/lib/olo/accept/exec` (`install.provision`) | systemd service `olo-exec-accept.service` |
| Operator | the operator's own login | — | In `olo-accept-ops`; runs `/var/lib/olo/accept/exec/bin/olo-operator` |

**Groups**
- `olo-accept-ledger`: `olo-accept-agent` and `olo-accept-exec`.
- `olo-accept-ops`: the operator logins.

**Paths**
- `/opt/olo/owner`: the owner's trusted install (`install.install_app`). Root's, 0755; releases under `releases/`, switched by the `app` link.
- `/var/lib/olo/accept/ledger`: the shared ledger (`install.share_ledger`). Setgid 2750, `olo_hs:olo-accept-ledger`; `olo.db`, `-wal` and `-shm` 0640.
  - The home's `olo/` becomes a link to it.
  - Inside it, `credentials/` (the Google read grant) stays 0700 and the owner's alone.
- `/home/olo_hs/accept/home/olo_private/operators.db` (0600): created by the scrub; holds no operator.
- `/opt/olo/src-<sha>`: the verified source, root's.
- `/var/backups/olo/m3-accept-<date>`: the backup (§3), root's, 0700.

**Code and interpreters**
- Interpreter: `/root/olo_linux_venv/bin/python`, under `-I -S` only (§7 R2).
- Source: a root-owned `git clone` of the approved commit, checked by `git rev-parse HEAD`. Never `/mnt/c`.
- `plugins/olo` points to `/opt/olo/owner/app/olo/hermes_plugin` (§5 step C3). The boot refuses plugin code anyone but root and `olo_hs` could replace (§7 R1).
- Hindsight: venv `/root/olo_m3_hindsight_venv`, recorded directly with `--hindsight-venv`, no longer through the home's link; model cache `/var/cache/huggingface` (offline).

**Executor configuration** (`executor.json`)

```json
{"business_id": "accept",
 "ledger": "/var/lib/olo/accept/ledger/olo.db",
 "outbox": "/var/lib/olo/accept/exec/state/outbox",
 "gmail": {"account": "<the livetest account>", "source": "gmail_livetest"},
 "approval_ttl_seconds": 900}
```

- There is no `draft_writer` key: the default is `local`.
- No `gmail_compose.json` is created.
- `gmail.account` is read from the owner's credential at provisioning time; `gmail.source` is `gmail_livetest`, the source of all 263 Gmail signals.

**Units**
- `olo-exec-accept.service`: `install.systemd_unit`.
- `olo-cron-olo_hs.service` and `.timer`: `install.scheduler_units(/opt/olo/owner, "olo_hs", <home>)`.
- `olo-hindsight-olo_hs.service`: `install.hindsight_unit(/opt/olo/owner, "olo_hs", <home>)`, added 2026-12-04 (EXTRACTION_ACTIVATION.md §7.2). It runs the Hindsight supervisor loop. Installing it pauses the `olo-hindsight-<business>` cron job, so only one supervisor runs. Under the timer, that job's server died with every oneshot tick.

All go in `/etc/systemd/system`. The timer stays **disabled** until the operator authorizes live ingestion (§5 step C9).

## 3. Backup, restore and rollback

**The tool.** `scripts/olo/m4/migration_backup.py` is standard library only, needs Python 3.11 or later, and runs as root under `-I -S` with root's trusted interpreter (`/root/olo_linux_venv/bin/python -I -S`; Ubuntu 22.04's `/usr/bin/python3` is 3.10). Commands: `backup SRC DEST`, `verify BACKUP` and `restore BACKUP TARGET`.

- **SQLite databases** are found by their header and copied with SQLite's online backup API from a read-only connection.
  - Committed transactions still in `-wal` are included.
  - A writer still attached cannot tear the copy. The tool reports any holder: exit 3 with the pids in `held_open_during_backup`.
  - The copy is one self-contained file; `-wal`, `-shm` and `-journal` files are not copied.
  - **Never copy a live `olo.db` by its main file alone.** The tests' control shows such a copy missing committed tables.
- **Everything else** is copied as it is, links included, with each entry's owner, mode and SHA-256 in `MANIFEST.json` (0600).
  - Every directory is recreated, empty ones included: pg0 will not start without its empty `pg_*` directories (found by the real-data dry run, §4.2).
- **Refusals.** A running PostgreSQL data directory (a live `postmaster.pid`) is refused: stop Hindsight first. So is a destination that already exists.
- **`verify`** re-checks every file and every database's integrity, row counts and logical dump against the manifest.
- **`restore`** verifies first. It never writes over anything, rebuilds owners and modes, and checks the result against the manifest.

**What is backed up.** The whole M3 home, about 154 MB, including pg0 and the Google read credential.

- The backup therefore holds a refresh token. It stays on this host in a root-only directory. Never copy it to `/mnt/c` or Windows.
- Delete it when the rollback window closes (§5 step V6).

**Consistency.** The backup is taken with nothing running (§1). The tool also refuses a running pg0, and reports any SQLite holder.

**Tested restore.** Restore was tested three ways:
- In the tool's tests (`test_migration_backup.py`): exact modes, links and rows; a changed backup refused; no overwrite.
- In the rehearsal: the restored home's ledger equals the pre-migration digests.
- On the real data's copy: every authoritative table equal, owner restored, 3,065 entries.

The runbook restores once more on the host before cutover (§5 step P6).

**Hindsight preservation.** pg0 is part of the home and is backed up stopped. On the copy, the restored pg0 came up healthy and Hindsight's `reconcile` confirmed all 133 projected documents: none missing, drifted or unexpected (§4.2). Projection resumes from `hindsight_projection` in the ledger, which the migration leaves unchanged.

**Operator secrets.**
- The scrub moves anything in the legacy tables to the owner's `olo_private/operators.db`. Here both tables are empty.
- Executor operators are enrolled afresh in the executor's store (0700, executor's). No M3 passphrase exists to rotate.
- Rule: never reuse a passphrase that was ever typed on this host for an older Olo; choose new ones at enrolment.

**Google grants.** The existing read grant moves with `olo/` into the ledger directory, where `credentials/` stays 0700 and the owner's.
- The agent's user gets `PermissionError` on it (§4.1, checked twice).
- The executor receives no Google credential.
- Nothing requests, refreshes, revokes or changes a scope.

**One scheduler at a time.** The old layout has no scheduler: there is no job, cron entry, unit or Windows task (§1).
- Before the timer is enabled, preflight proves again that nothing else runs the home's jobs (P2).
- Nothing may run the M3 shims or `hermes cron` for this home from the checkout: after C6 the shims refuse to run anything but the install's code.
- The other homes' `livetest` jobs must never be started. They hold their own credential copies and would ingest the same mailbox into stale ledgers.

**The rollback boundary.**
- **Before C9** (the timer enabled), nothing outside the home and the new identities has changed. Rollback restores the backup and loses nothing.
- **After C9**, the ledger and the Hindsight bank receive new mail and calendar entries, and the operator may approve drafts into the local outbox.
  - A rollback then restores M3 as it was at the backup. Everything recorded after cutover is not in it: the rehearsal shows a post-cutover ledger change absent from the restore.
  - Those messages are re-ingested from Gmail by the restored M3 checkpoints on the next M3 ingestion. Local outbox drafts are not part of M3, and their record stays in `/var/lib/olo/accept/exec` for the operator.

## 4. Rehearsal report

### 4.1 Sanitized rehearsal: `tests/olo/test_migration_rehearsal.py`

The test builds a home shaped like the M3 home from sanitized fixtures (`tests/olo/live_agent/turn.py`):
- a ledger with a pending reschedule in a Gmail thread of the business mailbox;
- empty legacy operator tables and no `olo_private`;
- a Google read credential and a caught-up Gmail checkpoint for a loopback fake;
- `plugins/olo` linked into a world-writable copy of the checkout;
- ingestion shims written from that checkout.

Code planted in that checkout's plugin and runner leaves a marker if it ever runs. Four disposable users run each phase as their own identity under `setpriv`, and the executor runs under systemd.

| Phase | Shown |
|---|---|
| Backup | Taken before any change; verifies. |
| The M3 plugin link | **Refused.** Hermes loads plugins from the home, and M3's link points into the writable checkout. The installed `bin/hermes` refuses to read the plugin there (`olo-boot: refusing to run untrusted code`, naming the checkout), and none of the checkout's code runs. On the baseline `b1a1e00a07`, before the boot judged plugins, the owner ran the checkout's plugin here (§8). |
| Re-point, scrub, share | Sharing is refused before the scrub, and nothing moves. With the link re-pointed, `hermes olo status` scrubs without running checkout code, and sharing succeeds. The legacy tables are gone, `operators.db` is 0600 in a 0700 directory, and the ledger is 2750/0640. Every authoritative table is identical. The agent's user cannot open the credential directory. |
| Executor | `gmail.account` equals the credential's account and `gmail.source` the ingestion source. `draft_writer` is local; no compose credential. Operator enrolled; service started; agent linked. |
| Draft and duplicate | The agent (real `AIAgent`, scripted loopback model) recalls Hindsight and proposes. The operator approves on a pseudo-terminal, giving one local draft. The same ledger state is refused `draft_exists`, before and after a `SIGKILL` and systemd restart; still one draft. |
| Boundaries | The agent and the executor each fail six ways of writing the ledger and can read it. The agent cannot open the executor's state, operator socket directory, configuration or the owner's home, and the operator socket refuses it. |
| Scheduler | `setup --schedule` without `--force` keeps refusing M3's shims. With `--force`, the gmail and gcal jobs pin the trusted interpreter. The systemd timer (`install.scheduler_units`) ingests new fake mail and a calendar entry from the preserved checkpoint. No checkout code ran. |
| Rollback | With a post-cutover ledger change made, the executor is stopped and the backup restored to a new path. Its ledger equals the pre-migration digests, without the change, as the M3 owner, with M3's own plugin link. |

Result: 8 passed (§8).

### 4.2 Real-data dry run on a copy of the M3 home

The aim was to prove the migration on the real ledger, pg0 and shims without touching them. A one-off script (`dry_run_m3.py`, scratch, not committed) ran as root in a root-owned clone of the baseline plus this change, inside a private network namespace:

1. **Preconditions.** No open file in the home, no `olo_hs` process, no pg0 pid file. The home's fingerprint (every entry's path, type, size, mtime, mode, owner and link) was taken.
2. **Copy.** The quiescent home was copied with `tar` into `/var/lib/olo-dryrun-<random>` (0711, contents 0700), **excluding `olo/credentials`**. Output was counts and codes only.
3. **Migration as §5.** The copy was migrated as §5 describes, under four disposable users, with two copy-only adjustments:
   - pg0's `instance.json` was rewritten to the copy's path;
   - the shims' `--hindsight-registry` was pointed at the copy's.

   These are only needed because the copy is not in place. In place, both stay valid.
4. **Cleanup.** The executor unit and pg0 were stopped, the work directory and users deleted, and the home's fingerprint compared.

| Check | Result |
|---|---|
| Backup (`/root/olo_linux_venv/bin/python -I -S`) | 3 databases `ok`, nothing held open, 3,065 entries, 154 MB. **First run: verify failed on 22 empty directories**, among them pg0's `pg_tblspc`, `pg_notify` and `pg_wal/archive_status`. The tool now creates every directory, with a regression test proven red without it. |
| Plugin boundary on M3's real link | Re-run on the guarded boot. The copy's `plugins/olo` still links into the real `/mnt/c` checkout. The installed `bin/hermes olo --help`, as the owner, exits 2 with `olo-boot: refusing to run untrusted code` naming `/mnt/c`. Re-pointed to the install: exit 0, no refusal. |
| Share before scrub | Refused; nothing moved. |
| Scrub and share | Owner's `status` exit 0. Integrity ok, schema 5. The legacy tables were dropped, and every other table kept. All 13 authoritative tables are identical (digests of every row). Modes 2750 / 0640 / 0600. |
| Mailbox | Ingestion sources `gmail_livetest` and `gcal_livetest`. `gmail.account` equals the credential's account. `draft_writer` local, no compose credential. 39 of 40 received mails pass the executor's addressing check. |
| Executor | systemd service active with the real ledger. |
| Hindsight | Configured with the root venv and offline model cache. `start`: healthy after 11 s from the copied pg0. `reconcile`: 133 confirmed, 133 server documents, 0 missing, 0 drifted, 0 unexpected. |
| Agent recall | The agent's own `olo_customer_context` for all 3 customers: identity `verified`, memory `ok` (14 memories for one). |
| Drafts on real data | Not exercised: the ledger holds no pending request. Proposals need one, and none was fabricated. Covered by §4.1. |
| Boundaries | Agent and executor: 6 write paths refused, read ok. Agent: `PermissionError` on the executor's state, operator directory and configuration, and on the owner's home. |
| Shims | Without `--force`: refused. With M3's exact options and `--force`, and a non-secret placeholder credential under the alias (the real one was not copied): all three shims now name the install and not `/mnt/c`. Jobs `olo-gmail-livetest`, `olo-gcal-livetest` and `olo-hindsight-accept` pin the trusted interpreter. All three shims pass the boot's code check as the owner. Not run: no grant on the copy, no network. |
| Rollback | Restore exit 0. Every authoritative table and the table set equal M3's, owned by `olo_hs`. |
| Afterwards | Work directory and units gone. **The M3 home's fingerprint is unchanged.** |

### 4.3 Rehearsal environment and its limits

- **Same host.** The rehearsals ran on the M3 WSL host itself: native ext4 under `/var/lib`, systemd, disposable system users, as root. There was no separate machine.
- **Fakes.** Google was a loopback fake. The agent's model was a scripted loopback fake. In §4.1, Hindsight was the loopback fake; in §4.2 it was the real server on a copy. No live Google call, paid model call or mail was made.
- **Not covered:**
  - live Gmail and Calendar after the migration (the first timer run is the cutover's own check, C10);
  - a reboot of WSL with the units in `/etc/systemd/system` (the tests install runtime units under `/run`);
  - operators' real logins (the tests use system users);
  - long-running behaviour.
- **Network namespace.** The timer's service joins the test's network namespace so the fake is reachable. Production units have no such line.

## 5. Runbook

The executable form of this runbook, with the final preflight and the outstanding authorization inputs, is [CUTOVER_CHECKLIST.md](CUTOVER_CHECKLIST.md).

Commands run as root unless stated. `SRC` is the verified source, `OWN=/opt/olo/owner`, `H=/home/olo_hs/accept/home` and `V=/var/lib/olo/accept`. `PY` stands for:

```
env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin PYTHONPATH=$SRC /root/olo_linux_venv/bin/python
```

`OWNER` stands for the ledger owner's environment:

```
runuser -u olo_hs -- env -i HOME=$H HERMES_HOME=$H PATH=/usr/bin:/bin
```

Every command through `$OWN/bin/hermes` or `$OWN/bin/python3` runs under `OWNER`. Run as root, or without `HERMES_HOME`, it would serve root's own Hermes home and its plugins instead of `$H`.

**IRREVERSIBLE** marks a step that changes something only the backup can undo.

### Preflight (no change)

- **P1** The operator authorizes the cutover, names the approved commit and the operator logins.
- **P2** Prove nothing runs or is scheduled for the home. Each must be empty:
  - `pgrep -af 'hermes|olo|hindsight'`;
  - `find /proc/[0-9]*/fd -lname "$H/*"`;
  - `systemctl list-timers --all | grep -iE 'olo|hermes'`;
  - `crontab -l -u olo_hs`, `crontab -l -u root` and `/etc/cron.d`;
  - Windows: `Get-ScheduledTask` filtered on hermes, olo and wsl;
  - `ls $H/businesses/*/.pg0/instances/*/data/postmaster.pid`.

  Also confirm that no other machine uses the `livetest` grant (A).
- **P3** Clone the approved commit as root and check it: `git clone <origin> /opt/olo/src-<sha>`, then `git -C ... checkout <sha>`. `git rev-parse HEAD` must equal the approved SHA and `git status --porcelain` must be empty.
- **P4** Run the rehearsal and the trusted-runtime tests from that clone: `scripts/run_tests.sh tests/olo/test_migration_rehearsal.py tests/olo/test_migration_backup.py tests/olo/test_trusted_runtime.py`. All must pass. They run in disposable homes and users; none touches `$H`.
- **P5** Back up: `/root/olo_linux_venv/bin/python -I -S $SRC/scripts/olo/m4/migration_backup.py backup $H /var/backups/olo/m3-accept-<date>`.
  - Exit 0 is required. Exit 3 means a process held a database: abort.
  - Then run `verify`.
- **P6** Test the restore: `restore` to `/var/tmp/olo-restore-check-<date>`. It must report `ok` with no problems. Then `rm -rf` that check copy.

### Staging (new identities and code; M3 untouched)

- **S1** Create the identities:
  - `useradd --system --user-group --no-create-home --shell /usr/sbin/nologin` for `olo-accept-agent` and `olo-accept-exec`;
  - `groupadd --system olo-accept-ledger`, then add both users to it;
  - `groupadd --system olo-accept-ops`, then add each operator login to it.
- **S2** `mkdir -p /var/lib/olo/accept /opt/olo`, owned by root, mode 0755.
- **S3** Install the owner's code: `PY -c 'from olo.executor import install; install.install_app(Path("/opt/olo/owner"), source=Path("$SRC"))'`. Refused if the source or interpreter could be changed by anyone but root. Installing runs nothing from any Hermes home.
- **S4** Prove that the installed launcher enforces the plugin boundary, on a scratch home (`$H` untouched). The writable copy is the approved plugin itself, so even a launcher without the check would run nothing untrusted:

  ```
  T=$(mktemp -d /var/tmp/olo-boundary-XXXXXX); chmod 0755 $T
  mkdir -p $T/home/plugins $T/writable
  cp -r $OWN/app/olo/hermes_plugin $T/writable/
  chown -R nobody:nogroup $T/writable; chmod -R a+rwX $T/writable
  ln -s $T/writable/hermes_plugin $T/home/plugins/olo
  printf 'plugins:\n  enabled: [olo]\n' > $T/home/config.yaml
  chown -R olo_hs:olo_hs $T/home; chmod 0700 $T/home
  runuser -u olo_hs -- env -i HOME=$T/home HERMES_HOME=$T/home PATH=/usr/bin:/bin $OWN/bin/hermes olo --help
  ```

  It must exit non-zero, and its error output must hold `olo-boot: refusing to run untrusted code` naming `$T/writable`. Then `ln -sfn $OWN/app/olo/hermes_plugin $T/home/plugins/olo` and `chown -h olo_hs:olo_hs $T/home/plugins/olo`. The same command must now exit 0 with no `olo-boot:` line. Then `rm -rf $T`.

### Cutover

- **C1** Confirm P2 again. From here until C9, nothing may run the M3 shims.
- **C2** Hindsight stays stopped; it is started again at C8.
- **C3** Re-point the plugin link. No step before this one runs anything through `$OWN/bin/hermes` against `$H`. With M3's link into `/mnt/c`, the launcher refuses the Olo plugin (§4.1, §7 R1), so `olo` commands are missing until the link is re-pointed:

  ```
  ln -sfn $OWN/app/olo/hermes_plugin $H/plugins/olo
  chown -h olo_hs:olo_hs $H/plugins/olo
  ```

  Check that `readlink -f $H/plugins/olo` is under `$OWN/`. Then `OWNER $OWN/bin/hermes olo --help` must exit 0 with no `olo-boot:` line. This shows the home's plugin passes the boot's check before C4 changes anything (`--help` opens no ledger).
- **C4** **IRREVERSIBLE.** The scrub: `OWNER $OWN/bin/hermes olo status`. It drops the two empty legacy tables, rewrites `olo.db` and truncates its log. Exit 0 is required.
- **C5** Share the ledger: `install.share_ledger(Path("$H"), Path("$V/ledger"), owner="olo_hs", group="olo-accept-ledger")`. Check:
  - `$H/olo` is a link to `$V/ledger`;
  - the ledger is 2750 and `olo.db*` are 0640;
  - `$V/ledger/credentials` is 0700 and owned by `olo_hs`.
- **C6** Rewrite the shims from the install. Run `OWNER $OWN/bin/hermes olo setup` once per source, with M3's exact options (read them from the old shims' `_r.main([...])` before overwriting; the backup keeps them) and the two Hindsight options:

  ```
  olo setup --source gmail --option account=livetest <M3's S5 options> \
      --hindsight-venv /root/olo_m3_hindsight_venv \
      --hindsight-hf-home /var/cache/huggingface --schedule --force
  olo setup --source gcal --option account=livetest <M3's S5 options> \
      --hindsight-venv /root/olo_m3_hindsight_venv \
      --hindsight-hf-home /var/cache/huggingface --schedule --force
  ```

  Then `OWNER $OWN/bin/python3 -c 'from cron.jobs import list_jobs; ...'` must list the three jobs, each with interpreter `$OWN/bin/python3`, and `grep -L /mnt/c $H/scripts/*.py` must list all three shims. Each shim must pass the boot's check: `OWNER $OWN/bin/python3 -c 'import sys; open(sys.argv[1], "rb").close()' <shim>` exits 0. The jobs exist but nothing runs them until C9.
- **C7** Provision the executor and add its units:
  - `install.provision(Path("$V/exec"), "accept", exec_user="olo-accept-exec", agent_user="olo-accept-agent", operator_users=[...], operator_group="olo-accept-ops", ledger=Path("$V/ledger/olo.db"), outbox=True, source=Path("$SRC"), mailbox=(<the credential's email_address>, "gmail_livetest"))`. Read the account in the same Python process from `$V/ledger/credentials/google/livetest.json`; never type or print it.
  - Write `install.systemd_unit(...)` to `/etc/systemd/system/olo-exec-accept.service`, then `systemctl enable --now olo-exec-accept`.
  - Enrol each operator (ACTION_BOUNDARY §6 step 6): with a new passphrase, or with `--os-auth` so the OS login is the credential and each decision is confirmed on a terminal. On this host `builder` is enrolled with `--os-auth` (CUTOVER_CHECKLIST §7).
  - Set up the agent's home, `hermes olo link-ledger` and `actions connect` (§6 step 7).
- **C8** Start Hindsight: `OWNER $OWN/bin/hermes olo hindsight start`. `status` must probe `healthy`, and `reconcile` must show 133 confirmed with 0 missing and 0 drifted (or the counts at P5).
- **C9** **The point of no clean rollback.** Install the scheduler units (`install.scheduler_units(...)`) to `/etc/systemd/system/`. Only on the operator's explicit go-ahead, given after S4, C3 and C6's boundary checks passed, run `systemctl enable --now olo-cron-olo_hs.timer`. Live ingestion with the existing read grant resumes, as in M3; no scope changes.

### Validation (after C7, again after C9)

- **V1** As the agent: the ledger is read-only. The TAMPER checks of `tests/olo/identities.py` give all writes refused and read ok. `PermissionError` on `$V/exec/state`, `$V/exec/op`, `executor.json`, `$H` and `$V/ledger/credentials`.
- **V2** As the executor: the same ledger checks. `systemctl show olo-exec-accept -p User` gives `olo-accept-exec`.
- **V3** `olo-operator pending` works from an operator login. The agent's `hermes olo actions pending` works too.
- **V4** After the first timer run (C9), all of these hold:
  - `ingest_runs` shows `succeeded` runs for `gmail_livetest` and `gcal_livetest`;
  - the checkpoints advanced from P5's;
  - no new run failed;
  - the projection has no new failures;
  - `hermes olo hindsight status` probes `healthy`.
- **V5** `journalctl -u olo-cron-olo_hs -u olo-exec-accept` shows no traceback and no `olo-boot: refusing to run untrusted code` line. No process runs anything from `/mnt/c`: check `grep -l /mnt/c /proc/*/maps` and `ls -l /proc/*/cwd` for Olo processes.
- **V6** After the rollback window the operator chooses (suggested: 14 days), delete the backup (it holds the refresh token).

### Rollback

Before C9, rollback is lossless. After C9, see the boundary in §3.

1. `systemctl disable --now olo-cron-olo_hs.timer olo-exec-accept`, then `OWNER $OWN/bin/hermes olo hindsight stop`.
2. `mv $H $H.migrated-<date>` and `mv $V/ledger $V/ledger.migrated-<date>`. Both are kept for reconciliation; nothing is deleted.
3. `restore /var/backups/olo/m3-accept-<date> $H`. It must report `ok` with no problems. The M3 home is back exactly, with M3's plugin link and shims, owned by `olo_hs`. With that link, `$OWN/bin/hermes` refuses the home's Olo plugin again; M3's own runtime does not use the boot.
4. Leave the new users, `/opt/olo` and `$V/exec` in place but stopped. They hold no M3 state.
5. A later retry starts again at P2, with a new backup.

### Abort conditions (stop, roll back if past C3)

- Any P2 check is non-empty, or the P4 rehearsal fails.
- The backup exits non-zero, or `verify` or the P6 restore reports a problem.
- In S4, the launcher loads the plugin from the writable copy, or does not load it from `$OWN`. The install does not enforce the boundary: do not start the cutover.
- After C3, `readlink -f $H/plugins/olo` is not under `$OWN/`, or `OWNER $OWN/bin/hermes olo --help` fails or prints an `olo-boot:` line.
- Any trusted command, at any step, prints `olo-boot: refusing to run untrusted code`. Never loosen the owner or mode it names to get past it, and never point a plugin back at `/mnt/c`. Find out what made the path writable.
- C4 exits non-zero, or reports the ledger busy (the move resumes on the next run, but nothing may share it before it completes).
- C5 is refused, or modes differ from §2.
- After C6, any shim still names `/mnt/c` or fails the boot's check, or any job's interpreter is not `$OWN/bin/python3`.
- Any V1 or V2 write succeeds, or any listed path is readable by the agent.
- In C8, Hindsight does not probe `healthy` within 5 minutes, or `reconcile` shows missing or drifted documents.
- After C9, an ingestion run fails with an authorization error. Do not reconnect or refresh the grant; that is the operator's decision.

## 6. Compatibility assessment

| Item | Status |
|---|---|
| Schema | M3 is schema 5, the code's current version. No migration runs; the code adds no table to this ledger. The only schema change is the scrub's removal of two empty legacy tables. |
| Ledger content | Every authoritative table is identical after scrub and share, by row digests on the real copy. |
| Pending commitments | 12 commitments and 25 versions preserved. None has a pending customer request today. |
| Identities | 3 contacts, all verified, preserved. The agent's briefs resolve all 3 as `verified`. |
| Non-Gmail requests | 108 calendar signals preserved. Calendar requests are answered in a new conversation (ACTION_BOUNDARY §9.7). |
| Schema-1 local actions | None on this host: no executor store existed. |
| Mailbox | `mailbox = (credential account, gmail_livetest)` matches ingestion. Neither the identities nor the commitments were changed to satisfy the check. |
| Hindsight | Bank `olo-accept`: 133 of 133 documents confirmed after restore. Recall serves the agent. |
| Google grants | Read-only scopes unchanged. The grant stays with the ledger owner; there is no compose grant and no new consent. |
| Shims and jobs | M3's options are kept. Shims and jobs move to the install and its interpreter. |
| Agent profile | Restricted as in M3: re-applied by `setup`, which offers only `olo_customer_context` until the executor is connected. |
| Plugin and shim code paths | After C3 the home's plugin, and after C6 the three shims, pass the boot's code check on the real copy. Before C3, M3's link is refused (§4.2). |

## 7. Risks and recommendation

| # | Risk | Mitigation | Residual |
|---|---|---|---|
| R1 | **A Hermes home can point the trusted launcher at plugin code others can write.** M3's `plugins/olo` points into `/mnt/c`. On the baseline, the owner's `bin/hermes` ran the checkout's plugin through it (§4.1, §8.1). | **Enforced by the boot.** Before any entry runs, `olo-boot.py` installs an audit hook (`boot._guard_code`). It refuses to read a Python source, bytecode or extension module, or a plugin manifest, that anyone but root and the running identity could replace. It judges every component and every symbolic link on the path, nested links included. Proven through the real launcher: direct, chained and nested links into a writable directory are refused, and the install's link and the owner's own plugin load (`test_trusted_runtime`). M3's real `/mnt/c` link is refused on the copy (§4.2). S4 checks the installed launcher before cutover; C3 and the abort conditions check the home. | The owner and root stay trusted: code the owner puts in its own 0700 home runs. The check covers what Python reads to run. A command a plugin starts as a subprocess (for example a portable plugin's MCP server) is judged only by that command's own launcher. Data a trusted plugin reads (templates, skill text) is not judged. The business agent is outside this policy by design. |
| R2 | The trusted interpreter is a development venv (`/root/olo_linux_venv`) with an editable `hermes_agent` mapping and one world-writable `.lock` file. | `-I -S` never runs its `.pth` files. Boot checks the interpreter, the site directories and their ancestors (ACTION_BOUNDARY §1, §5). | Accepted, as in the audited design. A dedicated root-owned venv is cleaner and can replace it at any upgrade. |
| R3 | The scrub (C4) is irreversible. | The tables are empty. Backup and restore are tested on the real copy. | None beyond restoring from backup. |
| R4 | Rollback after C9 loses post-cutover records. | The boundary is documented. Gmail and Calendar re-ingest from the restored checkpoints. Outbox records stay in the executor's directory. | Manual reconciliation of drafts approved after cutover. |
| R5 | The backup holds the Google refresh token. | Root-only 0700, on this host only; deleted at V6. | The window chosen by the operator. |
| R6 | pg0's binaries are group-writable (775) by group `olo_hs`. | The group has no other member. They run as `olo_hs` only. | Keep `olo_hs` alone in its group. |
| R7 | Another scheduler, or another home's `livetest` jobs, ingesting the same mailbox. | P2 and C1 checks. C6 overwrites the old shims; the new ones refuse to run under any interpreter but the install's. | (A) other machines: checked by the operator at P2. |
| R8 | WSL-specific: a Windows-side reboot or WSL restart. | Units live in `/etc/systemd/system` with `enable`, and the executor has `Restart=on-failure`. | Reboot persistence not rehearsed (§4.3). Check V3 to V5 after the first restart. |
| R9 | No pending request exists on the real ledger, so real-data draft creation is unexercised. | The addressing check passes on 39 of 40 real received mails. Drafts are proven on fixtures, including crash and duplicate. | The first real proposal is the first real-data draft (local outbox only). |

**Recommendation: GO for the operator's authorization decision**, on these conditions:
- P2's assumption about other machines is confirmed;
- the operator logins are named;
- the rollback window is chosen;
- C9 is a separate, explicit go-ahead.

Nothing found blocks the migration. R1 is now enforced by the boot, and S4 and C3 check it. **No live step has been run. The next decision is the operator's.**

## 8. Acceptance evidence

### 8.1 Pre-cutover hardening: the plugin boundary

The rehearsal's control (§4.1, on `b1a1e00a07`) showed the owner's trusted launcher running the checkout's plugin through M3's link. The boot now judges plugin code (§7 R1). All runs used `b1a1e00a07` with this change applied, in a root-owned clone on the WSL host, offline.

| Evidence | Result |
|---|---|
| Through the real launcher (`test_trusted_runtime`, `test_migration_rehearsal`), red on the base boot, green with the guard | With `boot.py` as on `b1a1e00a07`, five cases ran the attacker's code as the owner. `plugins/olo` linked into the writable checkout, directly and through a link of the owner's own: the checkout's plugin ran. A `.py` linked below an owner plugin: the helper ran. An extension module linked the same way: it loaded. The rehearsal's M3 link: the checkout's plugin ran. With the guard, all five run nothing and name the refused path; the install's link and the owner's own plugin still load. The business agent's own Hermes still loads its plugin from the writable checkout: green on both. |
| Real-data dry run (§4.2), re-run on the guarded boot | M3's real `/mnt/c` link refused (exit 2, names `/mnt/c`), re-pointed link loads, and every other check as in §4.2. The three new shims pass the boot's check. The M3 home's fingerprint is unchanged. |
| S4, executed as written | With a disposable owner and install: the writable copy is refused (exit 2, names it); the install's link loads (exit 0, no `olo-boot:` line). Nothing left behind. |
| Full `tests/olo` suite, retries off | 127 files: **2,357 passed, 0 failed, 2 skipped** (the same pre-existing skips). The 5 new tests pass; F1 to F3, the scheduler (`test_installed_schedule`), release pinning and the local outbox tests are unchanged and pass. An earlier run, made while another test run shared the host, failed `live_seed/test_mode_b_acceptance.py::test_b1` once. That file passes alone 3 times with this change and on the bare baseline, and in the clean run. |
| `test_migration_rehearsal.py` | 8 passed, 3 consecutive runs. |
| Ownership tests as `nobody` | 72 passed. `test_trusted_runtime` skips without root, by design. |
| Static checks | ruff `check` and `format --check` clean on the changed Python files. `scripts/check` output is identical to the baseline's (0 differing lines; the same pre-existing failures). Core diff 0 files. The secret and personal-data scan of the diff (patterns as in §8.2) finds nothing. |

ACTION_BOUNDARY.md's audit history is unchanged. Its §1 host facts describe the check, a status line points here, and §6 step 2 says what M3's link now does.

### 8.2 Migration preparation

All runs used the baseline `21e68a9639` with this change applied, in a root-owned clone on the WSL host, offline: a private network namespace with loopback only.

| Evidence | Result |
|---|---|
| Full `tests/olo` suite as root, `HERMES_TEST_FILE_RETRIES=0` | 127 files: **2,352 passed, 0 failed, 2 skipped**. The skips are pre-existing, in `m3/test_m3_gate.py` and `test_gmail_draft_writer.py`. The baseline had 2,340 passed; the 12 new tests pass. |
| Within it | Isolation and Linux-user permissions (`test_executor_isolation`, `test_ledger_secrets`, `test_shared_ledger`). Operator service under systemd and its restart (`test_operator_*`). Trusted runtime and systemd scheduler (`test_trusted_runtime`, `test_installed_schedule`). Local outbox and recovery (`test_local_outbox_refusal`, `test_executor_recovery`, `test_executor_ipc`). Google ingestion with fakes (`test_google_cron_e2e`, `test_s5_cron_e2e`). The core-diff guard (`test_core_guard`). |
| `test_migration_rehearsal.py` (root, systemd) | 8 passed, **6 consecutive runs**. An earlier run failed because of a test bug: the fixture left root's connection to the ledger for the garbage collector, and its late close removed `-wal` and `-shm` (ACTION_BOUNDARY §5 item 5). It is now closed where it is opened. |
| `test_migration_backup.py` | 4 passed as root and as `nobody`. The empty-directory regression fails 3 tests without the fix. |
| Ownership tests as `nobody` | 72 passed (`test_migration_backup`, `test_executor_recovery`, `test_executor_ipc`, `test_operator_command`, `test_draft_action`, `test_local_outbox_refusal`, `test_shared_ledger`). |
| Real-data dry run (§4.2) | Every check as reported, on the final code; the M3 home's fingerprint unchanged. Run five times while it was developed, all read-only on the M3 home. |
| ruff | `check` and `format --check` clean on the three new Python files. |
| `scripts/check` (code health included) | No new finding against the baseline. The checks that fail (footguns, shebangs, no-tmp, lazy-deps, blob-size, ruff, health) fail identically on the baseline; Windows footguns 43 on both. |
| Core diff | 0 files outside `olo/`, `tests/olo/`, `scripts/olo/` and `docs/olo/`. Nothing under `olo/` changed either. |
| Secret and personal-data scan of the diff | 0 matches for the Hindsight LLM key, the acceptance account, gmail and outlook addresses, `sk-` keys, bearer tokens, `ya29.` tokens, `refresh_token`, the Windows user name and the customer account. |

Audit history in ACTION_BOUNDARY.md is unchanged. It gains a status line pointing here, and a sentence in §6 step 2 on re-pointing an existing home's plugin link.
