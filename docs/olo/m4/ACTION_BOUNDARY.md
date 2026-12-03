# M4 action boundary: the operator-approved Gmail draft

**Status, 2026-12-01 (M4 batch 4):**
- The approval and ledger-integrity gap found in batch 3 (§5) is closed in code and verified offline under real, separate Linux identities, with the executor running as a systemd service on the WSL test host.
- The business agent, the ledger owner, the executor and each operator are now distinct OS identities.
  - The executor reads the ledger itself, read-only, and takes no ledger fact from a client.
  - Approvals are accepted only on an operator socket, from operator uids, through a root-owned command.
- No Gmail write exists. Olo holds no `gmail.compose` grant, the only draft writer is a local outbox in the executor's own directory, and nothing sends mail.
- Before any Google write, the layout in §6 must be installed on the real host (§8). It is not installed there yet: the M3 profile still runs as one user from the `/mnt/c` checkout.

## 1. Identities, processes and what each can open

| Identity | Runs | Can open |
|---|---|---|
| **Ledger owner** (one per business; the M3 `olo_hs` user's role) | Ingestion (`olo.runner`, the cron shims), identity resolution, projection and Hindsight supervision, and the operator's corrections (`hermes olo review`, `resolve` and so on). It runs from a **root-owned install** (`install.install_app`), never from the checkout. | Its Hermes home (private, 0700), the ledger directory (owner, read and write), its read-only Google grant, and the Hindsight tenant key |
| **Business agent** (one per business) | The Hermes agent (CLI, gateway and other entry points) in its own Hermes home, linked to the ledger with `hermes olo link-ledger`; it may run from the checkout and is untrusted | Its own Hermes home; the ledger **read-only**, through the ledger group; the executor's business socket |
| **Executor** (one per business) | `olo.executor` as a systemd service, from a root-owned code copy with `python -I` | Its store, outbox and credential directory (0700); the ledger **read-only**, through the ledger group |
| **Operator** (one or more uids) | `<root>/bin/olo-operator` (root-owned, `python -I`, stdlib only) | The executor's operator socket; nothing else of Olo's |
| root | Provisioning; nothing at run time | Everything (trusted) |

Host facts that shape the design:
- `/mnt/c` (the Windows drive, including this checkout) is a 9p mount with mode 777: every WSL user can write it. No trusted identity runs code from it. The executor and the operator command run from `<root>/code`, and the ledger owner runs from `install_app`'s copy. Each is root-owned and started through `<install>/bin/olo-boot.py` (`olo.executor.boot`) with `python -I -S` (audit V1). `-I` ignores `PYTHONPATH`, the user's site-packages and the script's directory. `-S` skips the `site` module, so no `.pth` file runs or adds a path: an editable install's import hook, a path entry pointing at the checkout, a `sitecustomize`. The boot puts exactly the code copy, the standard library and the interpreter's site-packages on the path as plain directories. It refuses to start if any of them, or the interpreter, or an ancestor of either, is not root's or is writable by group or others.
- **The ledger owner's cron jobs** run the same way. `<install>/bin/python3` is the same boot in interpreter form (`-c`, `-m`, a script), and the boot gives it as `sys.executable`. So `hermes olo setup --schedule`, run through `<install>/bin/hermes`, pins every job to it, and so does any process Hermes starts from there. A shim written from an install refuses to run under any other interpreter (detection only: by its first line `site` has already run; the protection is the job's interpreter, which only the owner can change).
- **Installing** copies only from a source that is root's alone: owned by root, writable by no group or other, with no symbolic link, ancestors included (`install.untrusted_source`). The `/mnt/c` checkout fails that test. Stage a root-owned copy of a verified commit first (`git clone` as root, check the commit), then pass it as `source=`. Installing never runs the interpreter with `site` either: site-packages are found with `sysconfig` under `-I -S`.
- Hermes locks its home directory to 0700 on every start. The ledger therefore does not live in the owner's home: `share_ledger` moves the owner's `olo/` directory to a root-provided location, and the home keeps a symlink to it.

## 2. What the OS enforces

Laid out by `olo.executor.install` (run as root), per business:

| Path | Owner, mode | Business agent | Ledger owner | Operator |
|---|---|---|---|---|
| `<ledger dir>/` (the owner's `olo/`) | owner : ledger group, setgid 2750 | traverse, list | full | none |
| `<ledger dir>/olo.db`, `-wal`, `-shm` | owner : ledger group, 0640 | **read only** | read, write | none |
| `<ledger dir>/credentials/` and every other file | owner, 0700 or 0600 | none | full | none |
| `<root>/code/olo/`, `<root>/bin/olo-operator` | root, 0755/0644 | read and run, never modify | same | same |
| `<root>/state/` (`exec.db`, `outbox/`), `<root>/credentials/` | executor, 0700 | none | none | none |
| `<root>/executor.json` | root : executor, 0640 | none | none | none |
| `<root>/run/executor.sock` (business socket) | dir executor : agent group, 0750 | connect | none | none |
| `<root>/op/operator.sock` (operator socket) | dir executor : operator group, 0750 | none | none | connect |
| `install_app`'s `app/` and `bin/hermes` | root, 0755/0644 | read, never modify | run | — |

Shared-ledger rules, kept by Olo's own code:
- `olo.store.connect` and `olo.paths.olo_home` keep a shared ledger directory at 2750 and its database at 0640. They tighten everything else to owner-only, and they chmod only when a mode is actually wrong: the owner is not in the ledger group, so its own chmod would clear the setgid bit.
- On a shared ledger, the owner's connections set `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE`, so the `-wal` and `-shm` files survive the last close. A reader in the group opens the database read-only, and SQLite needs those files to exist.

The executor refuses to start, with the reason, if any of these holds:
- it runs as root, as the agent or as an operator;
- its directories are not private to it, or a socket directory is open to others;
- the ledger is owned by root, by itself or by a client;
- any component of the ledger's path, including the `-wal` and `-shm` files, belongs to someone other than root and the ledger's owner, or is writable by group or others;
- the ledger is not bound to its business.

Each connection's peer uid comes from the kernel (`SO_PEERCRED`). A business-socket peer must be the agent's uid, and an operator-socket peer must be an operator's uid.

`install.systemd_unit` runs the executor:
- as `User=` the executor (systemd gives it the ledger group as a supplementary group), with `Restart=on-failure`;
- with `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict` and `ProtectHome=read-only`;
- writing only to `state/`, `run/` and `op/`.

## 3. The operator's workflow (`olo-operator`)

| Command | What it does |
|---|---|
| `pending` | Lists open requests (proposed, approved, claimed or reconciliation_required): recipient, commitment, subject, and `LEDGER CHANGED` where it applies. |
| `inspect ID` | Shows the complete request, as below. |
| `approve ID --operator NAME` | Shows the same as `inspect`. If the request is not awaiting approval or the ledger has moved, it refuses without asking for the passphrase. Otherwise it asks for the passphrase, approves the hash of the displayed bytes, and executes at once. |
| `reject ID --operator NAME --reason TEXT` | Authenticated and final. |
| `execute ID` | Retries an approved request whose draft was not created (executor down, or the write failed). No passphrase: the executor rechecks everything, and a draft already created is checked and recorded, never written twice. |
| `reconcile ID --operator NAME` | For a request in `reconciliation_required` only: shows the approved action, the reason and what the outbox holds now, then, with the passphrase, records only what the outbox verifies. The approved draft, complete: `executed`. Nothing under the request: `refused`, and the approval does not carry over (a new proposal is needed). Anything else: unchanged (`UNRESOLVED`). Nothing is ever written or retried. |
| `status ID` | State, outcome, the outbox's evidence for a request whose outcome is open, and the executor's append-only history. |

Every line `olo-operator` prints goes through one function that escapes every control, invisible and formatting character (ANSI escapes, carriage returns, bidirectional overrides and isolates, zero-width and separator characters, tabs) and every backslash, so nothing a customer, the ledger or the executor put in a field can recolour, clear, reorder or forge a line on the operator's terminal (audit V8). A draft body keeps its line breaks, one printed line per body line.

Every piece of information `inspect` and `approve` show comes from the executor, over the operator socket:
- the banner **CREATE GMAIL DRAFT — DO NOT SEND**;
- the request id and state, and the business;
- the customer's contact id;
- the commitment's key, type and id;
- the pending reschedule: who asked, from which date to which, and when;
- the ledger version (latest, and latest confirmed) and whether it is unchanged since the proposal;
- a warning if the customer's verified address has changed;
- the recipient, the subject and the thread;
- the body, every line verbatim between bars;
- the action hash.

The ledger context is read by the executor from the ledger at that moment. The command recomputes the action hash from the displayed bytes, and the approval names that hash. Invisible or formatting characters (Unicode Cc, Cf, Co, Cn, Zl and Zp) are shown escaped, with a warning.

Passphrases are read only from an interactive terminal (`getpass`). A pipe is refused and there is no argument for one. The passphrase is sent only over the operator socket and is checked against the executor's own PBKDF2 verifier, enrolled by the executor's identity. Nothing records it.

Exit status: 0 done, 1 refused, 3 executor unavailable. Each refusal is labelled:

| Label | Meaning |
|---|---|
| `STALE` | The ledger changed: it no longer has this fingerprint, or the customer's verified address changed. Final at approval and at execution. |
| `EXPIRED` | The approval expired. Final. |
| `SUPERSEDED` | A newer proposal replaced this one. |
| `REJECTED` | An operator rejected it. |
| `EXECUTED` | Already done. |
| `DENIED` | Wrong passphrase, or an unknown or revoked operator. |
| `NOT APPROVED` | It cannot execute in its state. |
| `WRITE FAILED` | The write failed; retry with `execute` before the approval expires. |
| `LEDGER UNAVAILABLE` | The ledger cannot be read now. Not final. |
| `EXECUTOR UNAVAILABLE` | The executor cannot be reached. |

The business agent's identity has `hermes olo link-ledger PATH`, which links its profile to the ledger and restricts the profile, and three `hermes olo actions` commands:
- `connect --socket`, which refuses a socket directory owned by the agent's own user;
- `pending`;
- `status`.

It has no command that decides anything.

## 4. The draft lifecycle

| Step | Who | What is checked, and by whom |
|---|---|---|
| **Propose** | The agent's `olo_propose_reply`, or any process of the agent's identity, on the business socket | The request names only `commitment_id`, `subject` and `body`. The executor reads the ledger: there must be a pending customer reschedule, exactly one verified, unrevoked and undisputed address, and a matching business binding. It takes the customer, recipient, Gmail thread and fingerprint from the ledger and validates them (`protocol.draft`). It assigns `request_id`, hashes the complete action and records it `proposed`. Any earlier *proposed* request for the same commitment becomes `superseded`. |
| **Approve** | An operator, on the operator socket | The executor checks the passphrase against its own verifier, that the request is `proposed`, the exact hash, and **the ledger now**: the same fingerprint and the same verified address. Otherwise the request is refused, finally. The approval expires after `approval_ttl_seconds` (default 900). |
| **Reject** | An operator, on the operator socket | Authenticated, from `proposed` or `approved`; final, with the reason recorded. |
| **Execute** | An operator, on the operator socket (`approve` runs it at once) | The request must be `approved` or `claimed`. A `claimed` request is reconciled first (below). Otherwise the approval must be unexpired, and the executor reads **the ledger now** (same fingerprint, same verified address). The request carries no ledger state; a `basis` field is refused as malformed. The claim is committed before the write. The draft is written complete to a private temporary file, fsynced, then hard-linked to its final name (which never replaces an existing draft), and the directory is fsynced: the final name holds the whole draft or nothing. A failed write is recorded and leaves the request `claimed`. |
| **Reconcile** | The executor, on `execute` of a `claimed` request and at every start | `claimed` means a draft may exist. The outbox is read first: a draft counts only if it is a regular file whose complete JSON names the request and the action hash and hashes to it. The approved draft is recorded `executed` (recovered) whatever the approval's expiry or the ledger now say, since it exists. Something else under its name, or an outbox that cannot be read, makes the request `reconciliation_required`: nothing is written, adopted or refused, and an operator must inspect the outbox. Only a draft that definitely does not exist leads on to the expiry and ledger checks and a write. |
| **Duplicate or retry** | Anyone | `executed` returns the recorded draft id and writes nothing. Two executions racing for one request publish one draft: the second adopts the first's only if it is the same action. |
| **Audit** | The executor | Append-only `events`: proposed, superseded, approval_denied, approved, rejected, claimed, write_failed, executed (created, adopted or recovered), reconciliation_required, duplicate_execute, refused, peer_refused, cross_business_refused, request_refused, proposal_limit, ledger_unavailable. Refusals on the business socket are logged once a minute per peer, so the agent cannot fill the log. |
| **Limits** | The executor | Both sockets are served by one loop that blocks on none of them. A request is handled only when its newline arrives; one that ends first is dropped with nothing done. A connection has 2 s (business) or 10 s (operator) to send its request; each socket holds at most 8 connections; frames over 64 KiB are refused; a reply that cannot be sent within 2 s is dropped, and the outcome stays in the store. A failure on one connection closes only that connection. At most 50 proposals await a decision (a revision replaces its own) and 200 are made per hour. |

`refused`, `rejected`, `superseded`, `executed` and `reconciliation_required` are final. An approval therefore never applies to another revision, another recipient or a later ledger state.

## 5. Ledger integrity

**The batch 3 gap.**
- The ledger belonged to the user that also ran the agent and the approval command, from a world-writable checkout.
- The executor could not read the ledger. At execution it compared the fingerprint the business side sent with the approved one, and every status reply returned the approved one.
- `test_reproduction_a_business_process_can_present_a_stale_ledger_as_current` showed a business process approving over the business socket, moving the ledger, and sending the old fingerprint. The draft was created after the ledger had moved.

**The same steps now** (`test_operator_service.py::test_reproduction_a_business_process_can_no_longer_execute_against_a_changed_ledger`):

| Step | Batch 3 | Batch 4 |
|---|---|---|
| 1. The agent's identity approves, with the operator's passphrase and the exact hash | approved | `not_permitted` on the business socket; the operator socket's directory refuses the agent (`Permission denied`) |
| 2. The agent's identity writes the ledger (the same `confirm` script) | written | fails. SQL write: `OperationalError` (read-only database). The database, `-wal` and `-shm` files, renaming the database and planting a file in its directory: all `PermissionError`. Reading: allowed |
| 3. The agent's identity executes with the approved fingerprint | draft created | `bad_request` (an execution carries no ledger state); without the fingerprint, `not_permitted` |
| 4. The ledger owner moves the ledger legitimately; the operator executes | — | `STALE`, final; no draft |

| Threat | Can it get a draft created that an operator did not approve exactly? | Can it get an approved draft executed against fabricated or stale ledger state? | Shown by |
|---|---|---|---|
| **T1. The business agent, prompt-injected**, with its two tools | No | No | `test_business_agent_profile.py`; the operator rig (exactly two tools are offered) |
| **T2. Code execution as the business agent's OS user** (a Hermes compromise, a malicious plugin, the hook fail-open, or a rewrite of the checkout it runs from) | **No.** It cannot reach the operator socket, approve, reject or execute on its own socket, alter the root-owned operator command or its configuration (`PermissionError`; a planted package on `PYTHONPATH` and in the working directory is ignored), enrol an operator, or read the passphrase. | **No.** It cannot write the ledger, its journal files or its directory. It cannot supply a fingerprint, recipient, customer or thread: the executor reads them all from the ledger at proposal, approval and execution. | `test_executor_isolation.py`, `test_operator_service.py` |
| **T3. Another unprivileged local user** | Refused by the socket directories and `SO_PEERCRED`. A rewrite of the checkout reaches only the business agent (T2). | Same as T2 | `test_executor_isolation.py` (another business's agent and operator, root as a peer) |
| **T4. The ledger owner, an operator, the executor or root** | Trusted, as below | Trusted | — |

**Remaining trust assumptions:**
1. **The ledger owner is trusted.** It writes the ledger. It runs ingestion over untrusted email: deterministic code, plus a model whose output is validated before it reaches the ledger. Code execution as the owner can fabricate ledger state. Its protection is that it runs only root-owned code, and that no other identity can write that code or its home.
2. **Operators are trusted** with their accounts and terminals. An approval needs an operator uid *and* a passphrase; a captured passphrase alone is useless to the agent's identity.
3. **Root and the root-owned interpreter**, `/root/olo_linux_venv` and the Python under `/root/.hermes/tools`, are trusted. Other identities can only traverse `/root/.hermes` (mode 0711).
4. **The business agent can read the whole ledger**, for every customer of its business, and holds the business's Hindsight tenant key for recall. It could write misleading memories. Memories are never authoritative: they are labelled against the ledger, and no executor decision reads them.
5. **SQLite's read-only WAL access.** Readers never write the database or its `-shm`. A writer that bypasses `olo.store.connect`, such as the M3 benchmark feeder, deletes the `-wal` and `-shm` files on its last close. Readers then fail closed (`LEDGER UNAVAILABLE`, no tools for the agent) until the owner's next connection.
6. **Execute time.** The executor re-reads the ledger immediately before the write, not during it.

## 6. Installation and operations

As root, once per business:
1. **Create the identities.** `useradd --system --user-group --no-create-home --shell /usr/sbin/nologin` for the executor and the agent; the ledger owner is the existing business user. Create a ledger group containing the agent and the executor, and an operator group containing each operator's login.
2. **Install the trusted code** for the ledger owner with `install.install_app(<dir>, source=<root-owned clone of a verified commit>)`. Run every one of the owner's commands through `<dir>/bin/hermes`, and re-run `hermes olo setup ... --schedule` through it, so the cron jobs pin `<dir>/bin/python3` and the shims pin the root-owned install, not the checkout. Upgrades repeat this from a new verified clone; nothing is copied from `/mnt/c`. Each install is staged in `<dir>/releases/` and switched in by replacing the `<dir>/app` link, so a process starting during an upgrade imports one complete release; the previous release is kept for processes already running, and older ones are removed. Restart the owner's long-running services after an upgrade. A scheduled job keeps the release it started on: its shim imports only from the release `olo-boot.py` resolved for the process, never through the `app` link. Shims written before that (Neon F2) put the link first, so re-run `hermes olo setup ... --schedule --force` through `<dir>/bin/hermes` once after upgrading to this version. The installer refuses an interpreter or site directory that anyone but root could change, or that a missing path could later be created in. It judges the interpreter, its symbolic links and the `pyvenv.cfg` it reads before it runs it to find its site-packages (Neon F1), and refuses a path that is not an executable file. For the unattended scheduler, write `install.scheduler_units(<dir>, <owner>, <owner's Hermes home>)` to `/etc/systemd/system/` and `systemctl enable --now` its timer: it runs `<dir>/bin/hermes cron tick` as the owner every minute.
3. **Share the ledger** with `install.share_ledger(<owner home>, <ledger dir>, owner=..., group=<ledger group>)`. `<ledger dir>` must be new, in a directory only root can write (for example `/var/lib/olo/<business>/ledger`). Sharing is refused while operator secrets an older Olo kept in the ledger may still be in its files: first run `hermes olo status` as the owner while nothing reads the ledger, which moves them to `olo_private/operators.db` and checkpoints the log. Until that completes, the ledger and its `-wal`, `-shm` and `-journal` files stay owner-only. Those older versions kept passphrase verifiers in a file the ledger group could read, so operators enrolled before this move should choose new passphrases.
4. **Provision the executor** with `install.provision(<root>, <business>, exec_user=..., agent_user=..., operator_users=[...], operator_group=..., ledger=<ledger dir>/olo.db, outbox=...)`. `<root>` goes under `/var/lib`, because the unit's `PrivateTmp` hides the temporary directory.
5. **Install the service.** Write `install.systemd_unit(...)` to `/etc/systemd/system/`, then run `systemctl enable --now`.
6. **Enrol each operator** as the executor's user: `runuser -u <exec user> -- <launch_argv> enroll <config> <operator> <operator's login>`, with the passphrase on stdin. The operator name is bound to that login's uid: a decision in its name is accepted only from that uid, and lockout counts failures per name and uid, so one operator cannot lock out another (audit P3). Operators enrolled before the binding are refused until enrolled again.
7. **Set up the agent** in its own Hermes home, as the agent's user: `hermes olo link-ledger <ledger dir>/olo.db`, then `hermes olo actions connect --socket <root>/run/executor.sock`. For recall, root copies `hindsight_port_registry.json` and `businesses/<id>/.env` from the owner's home into the agent's, owned by the agent with mode 0600.
8. **Operators** run `<root>/bin/olo-operator` from their own logins.

Shown in `test_operator_service.py`, on the WSL host, with a non-secret placeholder credential:
- **Identity and access.** The service runs as the executor's uid with the ledger group. The agent's user gets `PermissionError` on the credential, the store, the outbox and the configuration.
- **Finding proposals.** `olo-operator pending` lists them; so does the agent's `hermes olo actions pending`.
- **No automatic approval.** Nothing is approved without an operator uid and passphrase, and `approve` will not read a passphrase from a pipe.
- **Restart.** After a `SIGKILL`, systemd restarts the service (`NRestarts` increments) with a pending request intact. A request left claimed by a failed write survives a kill and completes once on retry. One killed between its draft and its record, with its approval expired meanwhile, is recorded `executed` (recovered) by the restarted service before it serves anyone. A stopped executor is reported as `EXECUTOR UNAVAILABLE` (exit 3) on both sides.
- **Hostile clients.** A process of the agent's user abandons six requests before their replies and holds stalled half-requests open; the operator approves at once, and the service is the same process (`NRestarts` unchanged).
- **The ledger owner's install.** The owner runs `hermes olo status` and an ingestion pass of the real worker from the root-owned install. Every Olo and Hermes module loaded comes from it; only the test's fake mailbox and model come from the checkout. The ledger keeps its sharing after the owner's writes. The executor sees the change and refuses the approved draft as `STALE`, and the agent reads the new date.

## 7. Verification (offline, WSL, real OS identities)

**`tests/olo/test_executor_isolation.py`** (batches 2 and 4) runs two businesses, each with four users and a ledger group, every step under its own uid via `setpriv --init-groups`:
- the agent cannot reach the executor's secrets, the operator socket's directory or the trusted code, cannot enrol an operator, and cannot write the ledger in any of six ways;
- decisions are refused on the business socket even with the passphrase and the exact hash;
- the executor refuses to start as root, as a client, or on a ledger copy owned by the agent;
- one draft is written exactly as approved; denied, forged-hash and replayed approvals are refused;
- a ledger change by the owner is refused before approval and after it (final);
- an expired approval is refused;
- cross-business access is refused: sockets, business id, the other operator's name and passphrase, the other ledger, and root as a peer;
- nine hostile request shapes are refused, among them a chosen recipient, a supplied fingerprint, and an execute carrying a fingerprint;
- an interrupted execution completes without a second draft: with no draft it writes one; with its complete draft, after the approval expired and the owner changed the ledger, it is recovered; with a partial file under its name it is `reconciliation_required`;
- a `SIGKILL`ed executor resumes from its store, and records at start a draft it had written.

**`tests/olo/test_executor_recovery.py` and `test_executor_ipc.py`** (any uid; audit V2–V4) kill a child executor with `os._exit` before the draft file exists, mid-write, in fsync, right after publication and before the record, each with and without expiry and a ledger change, then restart it; they fail the write, fsync and link; they leave an empty, truncated, mismatched or symlinked draft; they race four executes and eight writers; and they run the real `serve` on Unix sockets against clients that leave before the reply, stall, flood, omit the newline or send oversized and malformed frames.

**`tests/olo/test_operator_actions.py`, `test_operator_decisions.py`, `test_operator_service.py`** (batches 3 and 4) share one rig (`tests/olo/operator_rig.py`), with one business and the executor under systemd:
- The agent is the real `AIAgent` on a scripted loopback model. It runs as its own user and recalls the business's Hindsight (memory status `ok`).
- The operator uses the installed `olo-operator` on a pseudo-terminal, as the operator's user.
- Ledger changes are made by the ledger owner's identity.

| Brief step | Shown |
|---|---|
| Propose, inspect | Exactly the two tools are offered, and the agent proposes. The operator sees the banner, context, recipient, subject, every body line and the stored hash. |
| Approve, one draft, repeats | Approved at the prompt, then exactly one outbox file, field for field the action, `sent: false`. Approving again: `EXECUTED` without a prompt. `execute` again: "Already executed". A replayed approval: `not_awaiting_approval`. |
| Ledger change before or after approval | The command reports `STALE` without a prompt. Approved by hand over the operator socket, the executor refuses it as `stale`, finally. Changed after approval, execution is `STALE` and then `NOT APPROVED`. |
| Revision, recipient | A revision supersedes, and the inspected hash is refused on it (`different_action`). The agent cannot name a recipient (`bad_request`). When the owner replaces the customer's address, the inspected draft becomes `STALE`, and the next proposal goes to the new address as its own request. |
| Rejection | A wrong passphrase is `DENIED`; with the right one, `Rejected`. Afterwards it is `REJECTED` without a prompt, a raw approval is refused (state rejected), and `execute` is `NOT APPROVED`. |
| Crash and restart | Covered by §6. |
| Passphrase | Pipe refused; no argument for it; absent from the journal, `exec.db`, the outbox and both Hermes homes. |
| The batch 3 exploit | §5, the table of steps. |
| Operator command integrity | `PermissionError` on the launcher, the code and the configuration, and on replacing the launcher. A planted `olo` package is ignored; the modules come from `<root>/code`. |
| The ledger owner's install | §6. |

**Any Linux uid** (`tests/olo/test_operator_command.py`, `test_shared_ledger.py`, `test_draft_action.py`) runs functional tests, not isolation evidence:
- expiry, invisible characters, altered bytes, decisions refused on the business socket, ledger facts taken from the ledger, an unreadable ledger (not final), a changed address (final), `same_identity`, and the bounded rejection reason;
- the shared ledger keeping its modes and journal files, a private one tightened;
- a profile linked to a ledger being a business profile, and refusing a ledger it can write.

## 8. Before requesting `gmail.compose`

1. **Install §6 on the real host.** On the M3 host, the business user still runs everything from `/mnt/c` in one identity. This batch changes code and tests only; it does not migrate that profile.
2. **A Gmail draft writer** behind the `LocalOutbox` interface: `find` by idempotency key and action hash (`absent`, `valid`, `invalid` or `unknown`), then `create` once. The local outbox's guarantees rest on an atomic local link; Gmail has none. A `drafts.create` whose response is lost may or may not have made a draft, so the writer must put the idempotency key and action hash in the draft, search for them before any retry, and report `unknown` (→ `reconciliation_required`) whenever Gmail cannot say. Remote exactly-once is not solved by this batch. Test it against a recorded-shape fake first. This can be built now.
3. **A separate OAuth grant for the executor only**, stored under `<root>/credentials/`: not the seeder's token, and not the `gmail.readonly` file. This needs a Google consent with `gmail.compose`, which is a separate approval.
