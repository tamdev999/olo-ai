# M4 action boundary: the operator-approved Gmail draft

**Status, 2026-12-01 (M4 batch 4):**
- The approval and ledger-integrity gap found in batch 3 (§5) is closed in code and verified offline under real, separate Linux identities, with the executor running as a systemd service on the WSL test host.
- The business agent, the ledger owner, the executor and each operator are now distinct OS identities.
  - The executor reads the ledger itself, read-only, and takes no ledger fact from a client.
  - Approvals are accepted only on an operator socket, from operator uids, through a root-owned command.
- No Gmail write is made. Olo holds no `gmail.compose` grant, and the local outbox in the executor's own directory is still the default draft writer. Nothing sends mail.
- **M4 batch 5 (2026-12-03):** a Gmail draft writer exists, offline only (§9). It creates drafts and never sends. It is verified against a strict loopback fake and selected only by an explicit `draft_writer: gmail`; no installed executor selects it.
- **M4 batches 6 and 7 (2026-12-03):** as part of our continuing use of independent models from multiple vendors to find model-specific blind spots, external reviews identified issues in authorization, recovery and Gmail draft handling. These findings informed targeted corrections and regression coverage: the eight Gmail draft findings (G1–G8) were addressed in batch 6, and the follow-up review's findings on batch 6 (B1–B11) in batch 7, each verified offline (§9.11, §9.12). What only a live mailbox can confirm is listed in §9.10.
- Before any Google write, the layout in §6 must be installed on the real host (§8). It is not installed there yet: the M3 profile still runs as one user from the `/mnt/c` checkout.
- **Migration preparation (2026-12-03):** the M3 host's migration to this layout is inventoried, planned and rehearsed, on sanitized fixtures and on a copy of the real data, but **not executed**: [MIGRATION_RUNBOOK.md](MIGRATION_RUNBOOK.md). Running it is the operator's decision.
- **Gmail activation, offline part (2026-12-05):**
  - An operator's reach is recorded at enrolment, action by action, and enforced by the executor (§3). An operator without the `gmail.draft` grant can neither approve nor execute a draft the Gmail writer would make. A delegated operator (one deciding for the owner, such as `dev-operator`) holds a grant only on an executor configured as a test executor.
  - The executor's own grant is obtained and kept current by `gmail-consent` and `gmail-refresh` (§9.3).
  - Both are verified offline (§9.11). No grant exists yet.
- **Pre-cutover hardening (2026-12-03):** the boot now refuses plugin code anyone but root and the running identity could replace (§1 host facts; runbook R1, S4). The rehearsal showed the owner's launcher ran the checkout's plugin through M3's `/mnt/c` link; it is now refused.

## 1. Identities, processes and what each can open

| Identity | Runs | Can open |
|---|---|---|
| **Ledger owner** (one per business; the M3 `olo_hs` user's role) | Ingestion (`olo.runner`, the cron shims), identity resolution, projection and Hindsight supervision, and the operator's corrections (`hermes olo review`, `resolve` and so on). It runs from a **root-owned install** (`install.install_app`), never from the checkout. | Its Hermes home (private, 0700), the ledger directory (owner, read and write), its read-only Google grant, and the Hindsight tenant key |
| **Business agent** (one per business) | The Hermes agent (CLI, gateway and other entry points) in its own Hermes home, linked to the ledger with `hermes olo link-ledger`; it may run from the checkout and is untrusted | Its own Hermes home; the ledger **read-only**, through the ledger group; the executor's business socket |
| **Executor** (one per business) | `olo.executor` as a systemd service, from a root-owned code copy with `python -I` | Its store, outbox and credential directory (0700); the ledger **read-only**, through the ledger group |
| **Operator** (one or more uids) | `<root>/bin/olo-operator` (root-owned, `python -I`, stdlib only) | The executor's operator socket; nothing else of Olo's |
| root | Provisioning; nothing at run time | Everything (trusted) |

Host facts that shape the design:
- `/mnt/c` (the Windows drive, including this checkout) is a 9p mount with mode 777: every WSL user can write it. No trusted identity runs code from it. The executor and the operator command run from `<root>/code`, and the ledger owner runs from `install_app`'s copy. Each is root-owned and started through `<install>/bin/olo-boot.py` (`olo.executor.boot`) with `python -I -S` (audit V1). `-I` ignores `PYTHONPATH`, the user's site-packages and the script's directory. `-S` skips the `site` module, so no `.pth` file runs or adds a path: an editable install's import hook, a path entry pointing at the checkout, a `sitecustomize`. The boot puts exactly the code copy, the standard library and the interpreter's site-packages on the path as plain directories. It refuses to start if any of them, or the interpreter, or an ancestor of either, is not root's or is writable by group or others. Hermes also runs code from outside that path: the plugins of the home it serves and whatever they import. So, before any entry runs, the boot installs an audit hook that refuses to read a Python file (source, bytecode, extension module) or a plugin manifest that anyone but root and the identity running the process could replace. It judges the whole path the same way, through every symbolic link on it, so a plugin link into `/mnt/c`, directly, through another link or nested below a trusted plugin, is refused where it is opened (`boot._guard_code`; MIGRATION_RUNBOOK.md §7 R1). The business agent runs its own Hermes, not the boot, and is not held to this.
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
| `pending` | Lists open requests (proposed, approved, claimed or reconciliation_required): recipient, commitment, subject, and `LEDGER CHANGED` where it applies. It reads only the executor's store; with the Gmail writer it never calls Gmail. |
| `inspect ID` | Shows the complete request, as below. |
| `approve ID --operator NAME` | Shows the same as `inspect`. If the request is not awaiting approval or the ledger has moved, it refuses without asking for the passphrase. Otherwise it asks for the passphrase, approves the hash of the displayed bytes, and executes at once. |
| `reject ID --operator NAME --reason TEXT` | Authenticated and final. |
| `execute ID` | Retries an approved request whose draft was not created (executor down, or the write failed). No passphrase: the executor rechecks everything, and a draft already created is checked and recorded, never written twice. |
| `reconcile ID --operator NAME` | For a request in `reconciliation_required` or `closed_unresolved`: shows the approved action, the reason and what the writer holds now, then, with the passphrase, records only what it verifies. The approved draft, complete: `executed`. Nothing under the request in the local outbox: `refused`, and the approval does not carry over (a new proposal is needed). Nothing found at Gmail proves nothing (§9.4), so the request stays as it is, as with anything else (`UNRESOLVED`). Nothing is ever written or retried. |
| `reconcile-sent ID --operator NAME --message MSG --thread THREAD --reason TEXT` | For a confirming reply in `reconciliation_required` or `closed_unresolved`, which the executor cannot read back: records it `executed` from what the operator saw in the mailbox's Sent folder, only for the message Gmail answered the request's own send with, in the customer's thread (§11.4). Anything else is refused. Nothing is ever sent. |
| `close ID --operator NAME --reason TEXT` | For a request in `reconciliation_required` that cannot be settled. Authenticated, it ends the workflow as `closed_unresolved`, and its result keeps what is known (audit B2): the draft Gmail made for it, by id, not verified as the approved draft now; that no create made a draft; or that whether a draft exists is not known. It keeps the earlier result ("it was: …") and the last lookup's evidence (`gone` included), and never records that no draft exists (§9.4). |
| `status ID` | State, outcome, the writer's evidence for a request whose outcome is open, and the executor's append-only history. For Gmail it shows the remote outcome and the last recorded lookup with its time, and never calls Gmail. It lists every other request for the commitment that made, may have made or is approved to make a draft: its state, outcome, draft id, whether it verified, and whether it was for the same ledger state. It names each whose outcome was ever unknown, even after it settled (§9.4). |

Every line `olo-operator` prints goes through one function that escapes every control, invisible and formatting character (ANSI escapes, carriage returns, bidirectional overrides and isolates, zero-width and separator characters, tabs) and every backslash, so nothing a customer, the ledger or the executor put in a field can recolour, clear, reorder or forge a line on the operator's terminal (audit V8). A draft body keeps its line breaks, one printed line per body line.

Every piece of information `inspect` and `approve` show comes from the executor, over the operator socket:
- the banner **CREATE GMAIL DRAFT — DO NOT SEND**;
- the request id and state, and the business;
- the customer's contact id;
- the commitment's key, type and id;
- the pending reschedule: who asked, from which date to which, and when;
- the ledger version (latest, and latest confirmed) and whether it is unchanged since the proposal: the fingerprint, the verified address and the customer email the reply answers (§9.7);
- a warning if the customer's verified address has changed, or if that email has (trashed, spammed, deleted, or a newer request elsewhere);
- a warning for each earlier request for the commitment that made or may have made a draft;
- the recipient, the subject, and the thread: the customer message it replies to, or a new thread and why (§9.7);
- the body, every line verbatim between bars;
- the action hash.

The ledger context is read by the executor from the ledger at that moment. The command recomputes the action hash from the displayed bytes, and the approval names that hash. Invisible or formatting characters (Unicode Cc, Cf, Co, Cn, Zl and Zp) are shown escaped, with a warning.

Passphrases are read only from an interactive terminal (`getpass`). A pipe is refused and there is no argument for one. The passphrase is sent only over the operator socket and is checked against the executor's own PBKDF2 verifier, enrolled by the executor's identity. Nothing records it.

**An operator authenticated by its OS user** (`enroll ... --os-auth`, chosen per operator at enrolment) has no passphrase: none is read, sent or kept. The executor accepts its decisions only from the uid it is bound to, as the kernel reports it on the operator socket, and only with no passphrase. `olo-operator` then asks for the decision's word (`approve`, `reject`, `reconcile` or `close`), typed on an interactive terminal; a pipe is refused, a different word decides nothing, and there is no argument or flag that skips it. A passphrase operator is never approved without its passphrase. Use it only where the operator's login runs nothing but deciding (§5, trust assumption 2).

**An operator's reach** is recorded at enrolment, one action at a time, and enforced by the executor itself, whatever client sends the decision:
- **Local only** is the default (`enroll ...` with no grant), and what every operator enrolled before reach was recorded keeps until it is enrolled again (fail closed). Its approvals and executions reach the local outbox only.
- **A grant** (`enroll ... --may=<grant>`) lets the operator also approve and execute that one action outside the host. The executor knows one grant, `gmail.draft`: with `draft_writer: gmail`, create a draft in the business's mailbox. It never covers sending, and no writer sends. An action added later (a send, a Calendar change) gets a grant of its own, which no existing operator holds. The enrol command refuses an unknown grant. An operator enrolled with the earlier `--external` flag holds `gmail.draft`, the one action that flag allowed; the store records the move as an `operator_reach` event when it is first opened.
- **A delegated operator** (`enroll ... --delegated`) decides for the business's owner: Claude during development (`dev-operator`), or the approving process of a live demonstration. Its grants count only on an executor whose configuration sets `"test_executor": true` (a development or demonstration mailbox). On any other executor it is local only, and the enrol command refuses to give it a grant there. In production the business's owner, enrolled without `--delegated`, authorises consequential actions. The business agent's user is never an operator (§2).

With the Gmail writer, the executor refuses (`LOCAL ONLY`, not final, recorded with the operator and uid):
- an approval by an operator without `gmail.draft` here;
- an execution from a uid with no operator holding `gmail.draft` here;
- an execution of an approval given by an operator without `gmail.draft` here: one enrolled for local drafts (even when the executor was switched to Gmail after it), or a delegated one once the executor is no longer a test executor.

`reject`, `reconcile` (a lookup, never a write), `close`, `status` and `pending` are open to every operator.

Exit status: 0 done, 1 refused, 3 executor unavailable. Each refusal is labelled:

| Label | Meaning |
|---|---|
| `STALE` | The ledger changed: it no longer has this fingerprint, or the customer's verified address changed. Final at approval and at execution. |
| `EXPIRED` | The approval expired. Final. |
| `SUPERSEDED` | A newer proposal replaced this one. |
| `OUTCOME UNKNOWN` | Another request for the commitment is being executed or awaits reconciliation, or may have made a draft for the same ledger state (§9.4, rule 6). Final at approval and at execution. |
| `APPROVAL PENDING` | Another request for the commitment is approved and not executed. Final at approval and at execution. |
| `DRAFT EXISTS` | Another request made a draft for the commitment as the ledger stands. Final at approval and at execution. |
| `REJECTED` | An operator rejected it. |
| `EXECUTED` | Already done. |
| `DENIED` | Wrong passphrase, or an unknown or revoked operator. |
| `LOCAL ONLY` | The operator, the executing uid or the approval's operator does not hold `gmail.draft` on this executor, and it writes to Gmail. Not final: an operator holding it decides. |
| `NOT APPROVED` | It cannot execute in its state. |
| `WRITE FAILED` | The write failed; retry with `execute` before the approval expires. For Gmail, only after a definite refusal, and at most three creates in all (§9.4). |
| `WRITER BUSY` | Another Gmail operation is running; try again shortly. Not final. |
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
| **Propose** | The agent's `olo_propose_reply`, or any process of the agent's identity, on the business socket | The request names only `commitment_id`, `subject` and `body`. The executor reads the ledger: there must be a pending customer reschedule, exactly one verified, unrevoked and undisputed address, and a matching business binding. It takes the customer, recipient, the reply's thread and source message (§9.7) and fingerprint from the ledger and validates them (`protocol.draft`). A request the configured writer cannot carry is refused here, before anyone approves it. It assigns `request_id`, hashes the complete action and records it `proposed`. Any earlier *proposed* request for the same commitment becomes `superseded`. Nothing else is superseded: the proposal is refused while another request for the commitment is `claimed` or `reconciliation_required` (`outcome_unknown`) or approved and unexpired (`approval_pending`), or when one made a draft (`draft_exists`) or may have made one (`outcome_unknown`) for the same ledger fingerprint (§9.4, rule 6). |
| **Approve** | An operator, on the operator socket | The executor checks the passphrase against its own verifier, that the request is `proposed`, the exact hash, and **the ledger now**: the same fingerprint, the same verified address, the same source email (§9.7), and no conflicting request for the commitment (§9.4, rule 6). Otherwise the request is refused, finally. The approval expires after `approval_ttl_seconds` (default 900). |
| **Reject** | An operator, on the operator socket | Authenticated, from `proposed` or `approved`; final, with the reason recorded. |
| **Execute** | An operator, on the operator socket (`approve` runs it at once) | The request must be `approved` or `claimed`. A `claimed` request is reconciled first (below). Otherwise the approval must be unexpired, and the executor reads **the ledger now** (same fingerprint, same verified address, same source email) and applies the conflict rule again (§9.4, rule 6), in the same transaction as the claim. The request carries no ledger state; a `basis` field is refused as malformed. The claim is committed before the write. The draft is written complete to a private temporary file, fsynced, then hard-linked to its final name (which never replaces an existing draft), and the directory is fsynced: the final name holds the whole draft or nothing. A failed write is recorded and leaves the request `claimed`. |
| **Reconcile** | The executor, on `execute` of a `claimed` request and at every start | `claimed` means a draft may exist. (This row describes the local outbox; for Gmail, where absence proves nothing, see §9.4.) The outbox is read first: a draft counts only if it is a regular file whose complete JSON names the request and the action hash and hashes to it. The approved draft is recorded `executed` (recovered) whatever the approval's expiry or the ledger now say, since it exists. Something else under its name, or an outbox that cannot be read, makes the request `reconciliation_required`: nothing is written, adopted or refused, and an operator must inspect the outbox. Only a draft that definitely does not exist leads on to the expiry and ledger checks and a write; its earlier create is first recorded `not_created`, so a request refused then (expired, stale) does not block its commitment (§9.4, rule 4). |
| **Duplicate or retry** | Anyone | `executed` returns the recorded draft id and writes nothing. Two executions racing for one request publish one draft: the second adopts the first's only if it is the same action. |
| **Audit** | The executor | Append-only `events`: proposed, superseded, approval_denied, approved, rejected, claimed, dispatched, outcome_unknown, not_created, draft_created, looked_up, write_failed, executed (created, adopted or recovered), reconciliation_required, reconcile_unresolved, closed_unresolved, duplicate_execute, refused, peer_refused, cross_business_refused, request_refused, proposal_limit, ledger_unavailable. Refusals on the business socket are logged once a minute per peer, so the agent cannot fill the log. |
| **Limits** | The executor | Both sockets are served by one loop that blocks on none of them. A request is handled only when its newline arrives; one that ends first is dropped with nothing done. A connection has 2 s (business) or 10 s (operator) to send its request; each socket holds at most 8 connections; frames over 64 KiB are refused; a reply that cannot be sent within 2 s is dropped, and the outcome stays in the store. A failure on one connection closes only that connection. At most 50 proposals await a decision (a revision replaces its own) and 200 are made per hour. |

`refused`, `rejected`, `superseded` and `executed` are final. `reconciliation_required` and `closed_unresolved` never write again: only `reconcile` may record what it finds. An approval therefore never applies to another revision, another recipient or a later ledger state.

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
2. **Operators are trusted** with their accounts and terminals. An approval needs an operator uid *and* a passphrase; a captured passphrase alone is useless to the agent's identity. For an operator enrolled with `--os-auth` the uid alone suffices: the agent, the executor and every other user are still refused by the socket directories, `SO_PEERCRED` and the uid binding, but **any code running as that operator's login can decide**, typing the word on a pseudo-terminal of its own. The passphrase was the only defence against that, and only against code without root: root, and so on WSL any Windows process able to run `wsl -u root`, can enrol a new operator or passphrase in any case (recorded as `operator_enrolled`).
3. **Root and the root-owned interpreter**, `/root/olo_linux_venv` and the Python under `/root/.hermes/tools`, are trusted. Other identities can only traverse `/root/.hermes` (mode 0711).
4. **The business agent can read the whole ledger**, for every customer of its business, and holds the business's Hindsight tenant key for recall. It could write misleading memories. Memories are never authoritative: they are labelled against the ledger, and no executor decision reads them.
5. **SQLite's read-only WAL access.** Readers never write the database or its `-shm`. A writer that bypasses `olo.store.connect`, such as the M3 benchmark feeder, deletes the `-wal` and `-shm` files on its last close. Readers then fail closed (`LEDGER UNAVAILABLE`, no tools for the agent) until the owner's next connection.
6. **Execute time.** The executor re-reads the ledger immediately before the write, not during it.

## 6. Installation and operations

As root, once per business:
1. **Create the identities.** `useradd --system --user-group --no-create-home --shell /usr/sbin/nologin` for the executor and the agent; the ledger owner is the existing business user. Create a ledger group containing the agent and the executor, and an operator group containing each operator's login.
2. **Install the trusted code** for the ledger owner with `install.install_app(<dir>, source=<root-owned clone of a verified commit>)`. Run every one of the owner's commands through `<dir>/bin/hermes`, and re-run `hermes olo setup ... --schedule` through it, so the cron jobs pin `<dir>/bin/python3` and the shims pin the root-owned install, not the checkout. Upgrades repeat this from a new verified clone; nothing is copied from `/mnt/c`. Each install is staged in `<dir>/releases/` and switched in by replacing the `<dir>/app` link, so a process starting during an upgrade imports one complete release; the previous release is kept for processes already running, and older ones are removed. Restart the owner's long-running services after an upgrade. A scheduled job keeps the release it started on: its shim imports only from the release `olo-boot.py` resolved for the process, never through the `app` link. Shims written before that (Neon F2) put the link first, so re-run `hermes olo setup ... --schedule --force` through `<dir>/bin/hermes` once after upgrading to this version. The installer refuses an interpreter or site directory that anyone but root could change, or that a missing path could later be created in. It judges the interpreter, its symbolic links and the `pyvenv.cfg` it reads before it runs it to find its site-packages (Neon F1), and refuses a path that is not an executable file. For the unattended scheduler, write `install.scheduler_units(<dir>, <owner>, <owner's Hermes home>)` to `/etc/systemd/system/` and `systemctl enable --now` its timer: it runs `<dir>/bin/hermes cron tick` as the owner every minute. In an existing home, first point `plugins/olo` at `<dir>/app/olo/hermes_plugin`. Hermes loads the profile's plugins from the home, and the boot refuses plugin code that anyone but root and the owner could replace: with the M3 home's link into `/mnt/c`, `<dir>/bin/hermes` refuses the Olo plugin, and its commands are missing until the link is re-pointed (MIGRATION_RUNBOOK.md §4.1, R1).
3. **Share the ledger** with `install.share_ledger(<owner home>, <ledger dir>, owner=..., group=<ledger group>)`. `<ledger dir>` must be new, in a directory only root can write (for example `/var/lib/olo/<business>/ledger`). Sharing is refused while operator secrets an older Olo kept in the ledger may still be in its files: first run `hermes olo status` as the owner while nothing reads the ledger, which moves them to `olo_private/operators.db` and checkpoints the log. Until that completes, the ledger and its `-wal`, `-shm` and `-journal` files stay owner-only. Those older versions kept passphrase verifiers in a file the ledger group could read, so operators enrolled before this move should choose new passphrases.
4. **Provision the executor** with `install.provision(<root>, <business>, exec_user=..., agent_user=..., operator_users=[...], operator_group=..., ledger=<ledger dir>/olo.db, outbox=..., mailbox=(<business mailbox address>, gmail_<alias>))`. `<root>` goes under `/var/lib`, because the unit's `PrivateTmp` hides the temporary directory. `mailbox` is optional: `(address, source)` names the business mailbox and its ingestion source, and is written as `gmail.account` and `gmail.source` (§9.1). Pass it whenever customers write to the business through Gmail, **even with `draft_writer: local`**. A reply to a Gmail-originated request (source `gmail:<id>`) is checked against that mailbox and source before it is proposed (§9.7), with either writer, and is refused (`ledger_refused`) without them. It grants no Google access: with `draft_writer: local` the local outbox is still the only writer. Without `mailbox`, requests that did not come through Gmail (a calendar entry, a phone call) and schema-1 local actions persisted by an earlier executor keep working unchanged. An executor provisioned before batch 7 gains it by adding `"gmail": {"account": ..., "source": ...}` to its configuration.
5. **Install the service.** Write `install.systemd_unit(...)` to `/etc/systemd/system/`, then run `systemctl enable --now`.
6. **Enrol each operator** as the executor's user: `runuser -u <exec user> -- <launch_argv> enroll <config> <operator> <operator's login>`, with the passphrase on stdin, or with `--os-auth` and no passphrase (§3; §5, trust assumption 2). The operator name is bound to that login's uid: a decision in its name is accepted only from that uid, and lockout counts failures per name and uid, so one operator cannot lock out another (audit P3). Operators enrolled before the binding are refused until enrolled again. Add `--may=gmail.draft` only for an operator who may authorise drafts written in the business's Gmail (§3, an operator's reach); without a grant, its decisions reach the local outbox only. Add `--delegated` for an operator deciding for the owner; it holds a grant only where the configuration sets `test_executor`, which a production executor never does.
7. **Set up the agent** in its own Hermes home, as the agent's user: `hermes olo link-ledger <ledger dir>/olo.db`, then `hermes olo actions connect --socket <root>/run/executor.sock`. For recall, root copies `hindsight_port_registry.json` and `businesses/<id>/.env` from the owner's home into the agent's, owned by the agent with mode 0600.
8. **Operators** run `<root>/bin/olo-operator` from their own logins.

Shown in `test_operator_service.py`, on the WSL host, with a non-secret placeholder credential:
- **Identity and access.** The service runs as the executor's uid with the ledger group. The agent's user gets `PermissionError` on the credential, the store, the outbox and the configuration.
- **Finding proposals.** `olo-operator pending` lists them; so does the agent's `hermes olo actions pending`.
- **No automatic approval.** Nothing is approved without an operator uid and its passphrase, or, for an operator enrolled with `--os-auth`, the word typed on a terminal; `approve` reads neither from a pipe, and nothing approves on its own.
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
| Revision, recipient | A revision supersedes, and the inspected hash is refused on it (`different_action`). The agent cannot name a recipient (`bad_request`). When the owner replaces the customer's address, the inspected draft becomes `STALE`. The next proposal is refused (`ledger_refused`): the customer's email came from the old address, and the reply in that thread would go to the new one (§9.7). |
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
2. **A Gmail draft writer.** Built offline in batch 5 and corrected in batch 6 (§9). The remaining prerequisites before its first live draft are listed in §9.10.
3. **A separate OAuth grant for the executor only**, stored under `<root>/credentials/`: not the seeder's token, and not the `gmail.readonly` file. This needs a Google consent with `gmail.compose`, which is a separate approval. The credential's form is in §9.3.

## 9. The Gmail draft writer (offline; batches 5 to 7)

`olo/executor/gmail_drafts.py`. It runs inside the executor process only, which is still the only privileged boundary. The business agent has no Gmail tool, no route to the writer and no credential; its profile offers the same two tools as before. Recipient, business, customer, subject, body, the reply's threading and the action hash still come from the ledger and the approved action (§4), and the writer adds nothing to them.

Batch 6 (2026-12-03) remediates an independent audit of batch 5 (findings G1–G8). The settle window is gone (§9.4), lookups are bounded and run off the socket loop (§9.6), read-back is semantic (§9.2), and a reply goes in the customer's thread (§9.7).

Batch 7 (2026-12-03) closes the follow-up audit of batch 6 (findings B1–B11): one draft per commitment and ledger state (§9.4), the source email's provenance (§9.7), the credential's path walked before every read (§9.3), routing headers and exact text (§9.2), what a closed request says (§3), and paced lookups cut at their deadline (§9.6).

### 9.1 Selection and endpoint

The executor's configuration chooses the writer explicitly:
- `draft_writer: local` is the default. The local outbox works exactly as in §4, and a configuration without the key is unchanged.
- `draft_writer: gmail` needs these, or the executor refuses to start:
  - `credential`, the path of the executor's own Gmail credential (§9.3);
  - `gmail.account`, the business mailbox's address.
- `gmail.account` and `gmail.source` (the ingestion source of that mailbox, `gmail_<alias>`) name the business mailbox for **either** writer (batch 7). A reply goes in a customer's thread only when their email came from that source and was addressed To that account alone (§9.7). Without both, a request that answers a Gmail message is refused at proposal, with the local outbox too; requests from outside Gmail are unaffected. `install.provision(..., mailbox=(account, source))` writes them.

`test_executor: true` marks a development or demonstration executor, where a delegated operator's grants count (§3). It is false by default, must be a JSON boolean, and is never set for a business's production executor.

`gmail` takes no other key. The API is Google's, `https://gmail.googleapis.com`, and cannot be configured (audit G8). An offline fake is named under a separate top-level key, `test_only_gmail_api`, which accepts only `http://127.0.0.1:<port>` and is refused for the local writer. `self_check` reports a missing credential. No installed executor selects `gmail`, and none should until §9.10 is done.

### 9.2 The draft API contract

The writer can address four Gmail API calls and nothing else. A fixed table maps each `(method, route)` pair to a path, so no other path can be built.

| Call | Use |
|---|---|
| `GET /gmail/v1/users/me/profile` (`users.getProfile`) | Before every create and every lookup: `emailAddress` must be `gmail.account`. A credential for another mailbox writes nothing and finds nothing. |
| `POST /gmail/v1/users/me/drafts` (`users.drafts.create`) | Body `{"message": {"raw": <base64url RFC 5322>, "threadId"?}}`. `threadId` only for a reply in the customer's thread (§9.7). |
| `GET /gmail/v1/users/me/drafts` (`users.drafts.list`) | `maxResults=25` and `pageToken` only, never `q`. |
| `GET /gmail/v1/users/me/drafts/{id}` (`users.drafts.get`) | `format=raw`, to find a request's draft among those listed and to check it in full. A 404 means it is gone. |

The draft is exactly one MIME part:
- `MIME-Version: 1.0`;
- `Message-ID:` an opaque token at the mailbox's own domain, `<sha256(request id, action hash)[:40]@domain>`. Gmail replaces it with its own (§9.10), so after a lost answer the draft is found by its content (§9.6);
- `To:` the approved recipient, and only that one. There is no `Cc` or `Bcc`;
- `Subject:` the approved subject, encoded per RFC 2047 when needed;
- for a reply in the customer's thread, `In-Reply-To:` and `References:` exactly as approved;
- `Content-Type: text/plain; charset="utf-8"` and `Content-Transfer-Encoding: base64`. The body is the approved body, with line ends written as CRLF.

No other header of Olo's is added (G7, §9.8); in particular Olo never writes `Reply-To`. Gmail adds `From`.

**The subject is checked at proposal (B7D).** `protocol` refuses (`bad_request`), before anyone approves it, a subject with a control character or line break (U+2028 included), with leading or trailing whitespace, or with an `=?…?=` encoded-word: a header parser drops the whitespace and decodes the encoded-word, so the subject a reader sees would not be the approved one. Nothing approved is ever changed to fit.

**What "verified" means (G3).** A draft counts as the approved one only after `drafts.get format=raw` shows all of the following, compared as a provider may store it, not byte for byte:
- one `text/plain` part, whatever transfer encoding it is stored in;
- exactly one `To` and one `Subject`, and no `Cc` or `Bcc`;
- the one `To` address is the approved one: the local part exactly, the domain case-insensitively;
- one `From` and at most one `Sender`, each the business mailbox (B7);
- no header that sends the draft, or the customer's answer, anywhere else: `Reply-To` (even naming the mailbox), `Mail-Reply-To`, `Mail-Followup-To`, `Disposition-Notification-To`, `Return-Receipt-To`, `Errors-To`, `Apparently-To`, or any `Resent-*` (B7);
- the decoded subject is the approved subject exactly;
- the `In-Reply-To` and `References` tokens are the approved ones, in order (none for a new thread);
- the decoded body is the approved body, with CRLF read as LF, plus at most the one final line break a MIME encoder adds to a text without one. Every other character counts, trailing blank lines and whitespace included (B7);
- for a reply, Gmail's `threadId` is the approved thread.

The Message-ID is not compared: Gmail writes its own.

Extra headers a provider adds (`Date`, display names, folding) do not matter. Anything else is `invalid`, and so is anything the parser cannot read.

**Failures (G6).**
- **Definitely not created:** the request never left the host (no connection, the credential or mailbox check failed, the budget was spent), or `drafts.create` answered 400, 401, 403 or 429. These are the statuses Google documents as "not processed". The outcome is `not_created`.
- **Unknown:** everything else that is not a draft id. That includes no answer, an unreadable or oversized answer, 408 (a timeout can follow processing), any other 4xx, and 5xx. The create may have made a draft.

Error text records the HTTP status and Google's error status and message, never the token.

### 9.3 The executor-only credential

The writer reads one JSON file, the `credential` path in the executor's configuration:

```
{"account": "<business mailbox>", "scopes": ["https://www.googleapis.com/auth/gmail.compose"],
 "access_token": "<token>", "expires_at": "<ISO 8601 with offset>"}
```

**What the writer and the start require of it:**
- It is owned by the executor's user, mode 0600, in `<root>/credentials/` (mode 0700).
- Its path is absolute, without `..`, and is walked as written, one component at a time with `lstat`, before **every** read of the file, not only at start (G8, B11). No component is a symbolic link: a link anywhere above it, or a chain of links, is refused, never resolved. Every directory above the credential's own belongs to root or the executor and is writable by no group or other unless it is sticky. Its directory and the file belong to the executor and are closed to group and others. `self_check` refuses to start otherwise, and a create or lookup reads nothing from the file.
- `account` is the configured mailbox.
- `scopes` is exactly `[gmail.compose]`, never `gmail.readonly`, `gmail.modify`, `gmail.send` or `mail.google.com`, and never a set that includes one of them.
- The token has not expired.

A file that fails any of these writes nothing (`not_created`) and finds nothing (`unknown`).

**Consent and refresh (`olo/executor/gmail_token.py`).** Both run as the executor's user, never as root, through the executor's launcher (`<launch_argv> gmail-consent <config> <client.json>`, `<launch_argv> gmail-refresh <config>`).

- **`gmail-consent`** reads the OAuth client from a file (Google's download, or `client_id` and `client_secret`) and prints the consent URL.
  - It asks for `gmail.compose` alone, with PKCE, `access_type=offline`, `prompt=consent`, the business mailbox as `login_hint`, and no `include_granted_scopes`.
  - It waits for Google's redirect on a loopback port, or, on a terminal, for the redirect's address pasted by the person (a Windows browser cannot reach WSL's loopback here, docs/olo/GOOGLE.md). Either must carry its state; anything else is ignored. The one-time code goes from the browser to the command, through no one else.
  - It keeps the grant only when Google granted exactly `gmail.compose`, returned a refresh token, and the token opens `gmail.account` (`users.getProfile`). Otherwise nothing is written.
  - It writes `gmail_compose_grant.json` (mailbox, scope, client, refresh token, when granted) and the writer's `credential`, both 0600, each whole.
- **`gmail-refresh`** renews the access token when it ends within 35 minutes.
  - It keeps a rotated refresh token and reports a grant older than 5 days.
  - On `invalid_grant` it exits 4 and leaves the file alone; the writer refuses once the token ends.
  - `install.token_units` gives its systemd service and timer, every 15 minutes. The service runs as the executor's user with the executor's hardening and can write only `<root>/credentials/`. Enable the timer only after a grant is kept.

Both walk each file's path as the writer does before any read or write. Neither prints a token, the client secret or the full address. Exit status: 0 done, 1 refused, 3 Google unavailable, 4 consent needed again.

**The OAuth client.** The executor may use the same Google OAuth client as ingestion; its grant is separate (its own consent, scope and refresh token). Two consequences, both for the business to accept:
- Revoking either grant may end both: Google may treat a revocation as the user's grant to the client. Olo never revokes; to end the executor's grant alone, delete its two files, and it then lapses.
- While the Google app is in Testing, each grant ends after 7 days; consent is then given again.

**This is not the ingestion grant.** It is not the M3 seeder's token, and not the `gmail.readonly` file. No other identity can read it (§2).

### 9.4 Workflow state and the remote outcome (G1)

The audit showed that elapsed time turned an ambiguous create into "refused: no draft exists". A draft that appeared later, or one a person edited, sent, deleted or stripped of its headers, was then recorded as never made, and the operator was told to propose again: a duplicate. Batch 6 keeps two things apart.

**The workflow state** (`requests.state`) is what the executor may still do. **The remote outcome** is what is known about Gmail. It is derived from the append-only journal, never from the clock:
- `dispatched`: a create was sent, and may have made a draft;
- `not_created`: that create definitely did not (the provider refused it, or the local outbox, read directly, holds no draft under the request);
- `draft_created`: Gmail answered with this draft id;
- `looked_up`: what a lookup found, and when.

`status` reports it as `remote`, one of four outcomes:
- `none`: no create was sent;
- `not_created`: every create was definitely refused;
- `unknown`: a create was sent and its result is not known, so a draft may exist;
- `created`: a draft id is known, and whether it verified.

The rules:
1. **The dispatch is journaled first.** The request is already `claimed`. A `dispatched` event is committed before the create. A dispatch is *open* while there are more `dispatched` events than `not_created` ones.
2. **An open dispatch is only ever looked up, never re-sent**, on `execute`, at start and on `reconcile`, however long ago it was. Nothing retries on its own.
3. **A lookup that finds the approved draft records it `executed`**, even if the approval has expired or the ledger has changed since, because the draft exists.
4. **Anything else leads to `reconciliation_required`.** That covers `absent`, `invalid` (two drafts, or one that differs), `gone` (a draft id Gmail gave is no longer in Drafts: sent, deleted or replaced) and `unknown`. At a remote provider "not found" is never "not made": an operator's `reconcile` that finds nothing records `reconcile_unresolved` and changes nothing, now or after any wait. Only the local outbox, read directly, can prove absence and record `refused`. It records that proof as `not_created` for each open create first (appended; the dispatch stays in the history), so the refused request's outcome is `not_created` and rule 6 lets a replacement be proposed. Batch 7 at first recorded only the refusal, and the commitment then stayed blocked as `outcome_unknown` for good (the batch-7 closure review, §9.12). An executor started on a store left that way reads the outbox again for each such request and records the absence only if it sees it now; anything under the request's name keeps the commitment blocked. A partial, foreign or linked draft, or an outbox that cannot be read, is never absence; nor is a draft published before its write reported an error, which is recovered.
5. **An operator may `close` a request** (`olo-operator close ID --operator NAME --reason TEXT`, authenticated) when it cannot be settled. The state becomes `closed_unresolved`. Its result keeps what is known (B2): the draft Gmail named for it (not verified as approved now), that no create made a draft, or that whether a draft exists is not known; never "no draft exists". It ends the workflow and leaves the remote outcome as it was. A later `reconcile` that finds the approved draft still records `executed` ("found after the request was closed"), with the closure kept in the history.
6. **One draft per commitment and ledger state (B1).** At proposal, at approval, and at execution in the same transaction as the claim (so two approvals, or two executors on one store, cannot both pass), a request is refused while another request for its commitment:
   - is `claimed` or `reconciliation_required` (`outcome_unknown`), or approved and unexpired (`approval_pending`), whatever the ledger says;
   - made a draft (`draft_exists`) or may have made one (`outcome_unknown`: `executed`, `closed_unresolved`, or a remote outcome `created` or `unknown`) for the same ledger fingerprint.

   Nothing supersedes an approved or executed request, and `close` does not free the commitment. A request for an earlier ledger state does not block: the customer has asked again. Every proposal, `status` and the operator's view list it (`earlier_drafts`: state, outcome, draft id, verified, `same_ledger`), and `earlier_unknown` names every request whose outcome was ever unknown, even after it settled.

   **The restriction.** There is no override. If the current request's draft was deleted in Gmail without being sent, or a closed request's draft never appears, Olo makes no other draft for that ledger state: a person answers the customer in the mailbox, or the customer's next message (a new ledger state) allows a new proposal. The local outbox follows the same rule.
7. **Definite refusals are bounded.** A create refused definitely may be tried again, only on an operator's `execute`, only while the approval stands and the ledger is unchanged. That allows `MAX_CREATE_ATTEMPTS` = 3 creates in all; the third refusal records `refused` (`write_refused`). A refusal that is not definite is never retried.

**What is guaranteed.** Per approval:
- at most one `drafts.create` whose outcome is uncertain is ever sent;
- per commitment and ledger fingerprint, at most one request reaches a create, and none does while another request for the commitment may hold a draft for that state;
- a request is recorded `executed` only with a draft id whose content was read back and matched the whole approved action;
- nothing is adopted from another request, action, recipient, thread or mailbox, and nothing from Gmail's search index. A draft already recorded for another request is never this one's by its content, and two drafts that could each be this one's are `invalid`, never a choice;
- no outcome, at any age, is recorded as "no draft exists" at Gmail.

**What is not guaranteed** is exactly-once at Gmail. These cases end in `reconciliation_required`, or `closed_unresolved`, possibly with a draft Olo has not recorded:
- the answer is lost and the draft never lists;
- a person edited, sent or deleted the draft first;
- the lookup budget was spent.

The operator then looks in the mailbox's Drafts by hand. `status` and `inspect` say so.

### 9.5 Crash and lost-response behaviour

| Where it stops | What is recorded | Next `execute`, or the restart's reconcile |
|---|---|---|
| Before `dispatched` is committed | `claimed`, no open dispatch | One create, after the expiry and ledger checks |
| After `dispatched`, before or during the create (process killed) | Open dispatch | Lookup only. `valid` is recovered; anything else is `reconciliation_required`. Never a second create. |
| Create sent, answer lost (reset, timeout, 408, malformed, other 4xx, 5xx) | `outcome_unknown`, open dispatch | Looked up at once. A listed draft is recovered; otherwise `reconciliation_required` |
| Create answered, read-back failed | `draft_created` with Gmail's id, open dispatch | `reconciliation_required`. Later lookups read that draft by its id (`drafts.get`), with no listing. |
| Create answered, then killed before the record | Open dispatch | Recovered at the restart, before anyone is served, whatever the approval's expiry |
| Create definitely refused (unreachable, 400, 401, 403, 429, credential or mailbox) | `not_created`, dispatch closed | `write_failed` with the attempts left. A restart sends nothing. |

### 9.6 Lookups: bounded, off the loop (G2, G5)

- **`status`, `pending` and `inspect` never call Gmail.** They report the last recorded `looked_up` evidence and when it was taken. Only an operator's `execute` and `reconcile`, and the start, call Gmail.
- **One remote operation at a time, off the socket loop.** The executor hands the provider I/O of an `execute` or `reconcile` to one worker thread and answers the request when it ends. Meanwhile the loop serves every other request; the store is touched only from the loop. A second `execute` or `reconcile` while one is running gets `writer_busy`.
- **Budgets (B4).** A create, with its checks and read-back, may take 12 s and 6 calls. A lookup may take 15 s and 60 calls. The calls of one operation are at least 0.1 s apart: about 50 quota units a second, a fifth of Gmail's per-user rate. Each call has at most 8 s, and a watchdog shuts its socket at the operation's deadline, so an answer that trickles in a byte at a time still ends there. Both together stay under the operator client's 30 s.
- **Shared quota.** Gmail's per-user quota is shared with everything else that uses the mailbox, ingestion included. Olo does not control it: a 429 is a definite refusal for a create, and `unknown` for a lookup.
- **Listing.** A known draft id is read directly with `drafts.get` and is never searched for. Otherwise the writer lists drafts, at most 10 pages of 25, and reads each one with `format=raw`. The request's draft is the one draft that is exactly the approved action (in the customer's thread, for a reply) and is not recorded for another request, or that carries the request's Message-ID; it is then checked in full (§9.2). Two such drafts are `invalid`. Within 60 calls that is about 55 drafts: in a larger Drafts folder a draft whose id Gmail never gave stays `unknown`, and the operator looks by hand. It reads an id listed twice once and treats a repeated page token as unreadable. A spent budget, more pages, a repeated token, 429 or any unreadable answer is `unknown`, never `absent`.
- **No search.** Gmail's `q` searches an index that is not documented to cover headers and lags behind writes.
- **A job that fails (B5).** If the worker's job raises, the executor logs it, answers (`write_failed` for a create, `unknown` for a lookup) and is no longer busy. A create's dispatch stays open, so the next `execute` only looks for the draft.

### 9.7 A reply in the customer's thread (G4)

The proposal answers the customer email behind the *pending* reschedule, never the latest or the confirmed version's thread. `olo.draft_action.reply_target` reads the pending version's source document, then takes one of three paths.

**A Gmail message (`gmail:<id>`).** The executor reads that message's `email.content` signal, which ingestion stores with its headers. The draft goes in its thread only if all of these hold:
- the Gmail id and thread id are Gmail-format;
- exactly one signal holds the message: one ingested from two mailboxes is ambiguous;
- the message was received from the customer's one verified address, and only that one;
- it was addressed To the business mailbox (`gmail.account`) alone: one To, no Cc (B8). An email to someone else that the business was blind-copied on, one where the business was only copied, or one to several people is answered by the operator in Gmail;
- it came from the business mailbox's source (`gmail.source`);
- the labels it was fetched with include none of TRASH, SPAM or DRAFT, even with no later mailbox-state record (B9). This fails closed: a message restored after ingestion stays refused;
- the signal's identity is resolved to this customer;
- the message is still `active` in the mailbox, not trashed, spammed or deleted;
- its thread is the version's thread;
- its `Message-ID` and every `References` token is one well-formed `<…@…>` with no space or control character;
- the proposed subject keeps the thread's subject, ignoring `Re:` or `Fwd:` prefixes, case and spacing. Gmail threads by subject too.

The reply is then bound in the action, and therefore in the hash and the operator's view, as `{"mode": "thread", "source", "message_id", "thread_id", "in_reply_to", "references"}`:
- `in_reply_to` is the customer's `Message-ID`;
- `references` is their `References` chain, each token once, newest 19, followed by that `Message-ID`.

Nothing is invented: what the signal lacks or holds malformed is refused at proposal (`ledger_refused`).

**A request that did not come through Gmail, or a calendar move.** The action carries `{"mode": "new_thread", "why": …}`, and the operator sees "(new thread: …)". A version that names a Gmail thread with no Gmail message behind it is refused, never answered in a guessed thread.

**The writer's own checks.** At proposal and again before the claim, the writer refuses:
- a thread reply from another mailbox's source;
- any reply when the executor has no `gmail.source`;
- an action without `reply` (a schema-1 action).

The operator therefore never approves what cannot be written. At approval and execution `reply_drift` rebuilds the target from the ledger: a trashed source, a revoked or changed address, or a newer request in another thread makes the request `STALE`. `status`, and so `inspect` and `approve`, apply the same check (B10): `ledger_current` is false and `source_drift` says why, so the approval command refuses before it asks for the passphrase. On create the writer sends `threadId`, and on read-back requires Gmail's `threadId` to be the approved one: a draft Gmail put elsewhere is `invalid`, never recorded.

**Schema.** `protocol.SCHEMA_VERSION` is 2. Stored schema-1 rows stay readable. The local outbox still writes them, and the Gmail writer refuses them, asking for a new proposal. The store gains `closed_unresolved` by the same deterministic table rebuild as before, with rows unchanged.

### 9.8 What a sent draft shows the customer (G7)

Batch 5's `X-Olo-Request-Id` and `X-Olo-Action-Hash` headers would have reached the customer if a person sent the draft. Custom headers also may not survive an edit in Gmail. They are gone. Olo writes only the Message-ID (§9.2), which every mail client writes. It is an opaque hash, it names neither Olo, the request nor the action, and it sits at the business's own domain. Once Gmail has given a draft id, that id is the key. Without one, the draft is found by its approved content (§9.6).

The limits are documented, not hidden:
- **Gmail replaces a client-supplied Message-ID on `drafts.create`** (seen live, §9.10). A draft whose create answer was lost is found by its content instead: exactly the approved action, in the customer's thread, recorded for no other request, and the only such draft.
- **An edit in Gmail changes the draft.** A draft found by its id is still read by its id. One edited before any id was known no longer matches the approved action: it is reported absent, never refused, and the request stays `reconciliation_required`.

No other channel carries Olo's identifiers. Nothing sends.

### 9.9 The draft writer never sends

`gmail.compose` lets its holder send (`drafts.send`, `messages.send`), so the scope alone does not enforce "never send"; the code does:
- The draft writer's route table has no send path, and a call outside the table raises before any connection.
- No Olo command, operator command or agent tool asks it for a send.
- The offline tests fail if the fake records any request to a `/send` path, any create in another mailbox, or any route outside the four.

A draft reaches the customer only if a person sends it from Gmail. The one thing Olo itself sends is the reply confirming a move, approved together with that move (§11). A separate writer sends it, only on an executor configured with `send_confirmations`.

### 9.10 Before the first live draft

Steps 1–3 are done on the `accept` test executor, in a test mailbox (EXTRACTION_ACTIVATION §7.10–§7.12). Nothing is done on a production host. Each step there is a separate approval:
1. **The executor's own `gmail.compose` grant** (§8.3). The consent and the refresher are built and verified offline (§9.3, §9.11). Granting the scope is the business mailbox owner's consent.
2. **Install §6 on the real host** (§8.1), with `draft_writer: gmail` and `gmail.source` in that executor's configuration only.
3. **One supervised live check against a test mailbox.** This would establish what the fake can only assume:
   - that Gmail keeps the client's `Message-ID` and the `text/plain` single part;
   - how it re-encodes and folds what it stores;
   - that `drafts.list` shows a new draft, and how soon;
   - that a reply with `threadId`, `In-Reply-To`, `References` and the kept subject lands in the customer's thread;
   - that nothing is sent.

   - whether a draft keeps meaningful trailing blank lines, and the final line break, as stored;
   - what a lookup costs in quota alongside ingestion.

   Every mismatch fails safe (`invalid` or `unknown`, then `reconciliation_required`), but a systematic one would block every write.

   **Result of the live check (2026-12-05, one draft):**
   - **Message-ID:** Gmail **replaces** the client's Message-ID. A draft found by the id Gmail returned verifies `valid`. A create whose answer is lost is found by its approved content since EXTRACTION_ACTIVATION §7.13; before, it stayed `reconciliation_required`. It is never retried.
   - **Encoding:** the single `text/plain` part is kept, UTF-8, base64. The body is stored with CRLF line ends and is otherwise exact. Gmail adds `Date` and a `From` display name.
   - **Listing:** `drafts.list` showed the new draft within a minute.
   - **Threading:** the reply landed in the customer's thread, with `In-Reply-To`, `References` and the subject as approved.
   - **Not sent:** the message carries `DRAFT` only, and ingestion recorded no sent message.
   - **Not yet observed:** trailing blank lines, and lookup quota alongside ingestion.
4. **Ingestion caps `References` at the first 50 tokens.** A longer chain loses its newest entries before the executor sees it. The reply still names the customer's message (`In-Reply-To`), so Gmail threads it, but its `References` would omit those entries. Keeping the newest would be a change to ingestion.
5. **A Drafts folder over about 55 drafts** cannot be searched in one lookup (§9.6): a lost create's draft there stays `unknown`. If the business's Drafts folder is large, the operator must expect to settle such requests by hand.
6. **No override for a lost draft (§9.4, rule 6).** The business must accept that a deleted or never-found draft is answered in the mailbox, not by a second Olo draft for the same ledger state.

### 9.11 Verification (offline)

`tests/olo/fake_gmail.py` is a strict loopback fake of the four calls:
- **Authentication.** Bearer tokens, a 401 for an unknown token and a 403 without a drafts scope. A token for another mailbox is served as that mailbox, as Gmail does.
- **Strict requests.** Parameters and JSON bodies are checked, `q` is refused, `metadataHeaders` only with `format=metadata`, page tokens are opaque, and any send path is recorded and refused.
- **Provider-style storage.** `From` with a display name and `Date` are added, recipient domains lower-cased, the body re-encoded quoted-printable with CRLF and a final line break, and headers re-folded. Optionally, the provider's own Message-ID replaces the client's, as Gmail does.
- **Gmail's threading rule.** A draft joins a `threadId` only when its `In-Reply-To` names a message of that thread, it has `References`, and the subject matches. A test can also make the fake put every draft in a new thread.
- **A person in Gmail.** Edit (a new message id), strip headers, send (the draft leaves Drafts) and delete.
- **Faults.** These are:
  - a status code, a dropped connection or a non-JSON answer, each before or after the change;
  - a draft hidden from list and get;
  - duplicate ids across pages, an endless run of empty pages, and a repeated page token;
  - a quota (429 when spent);
  - a held call (a slow provider), released by the test.

`tests/olo/test_gmail_draft_writer.py` has 101 cases. It runs the real executor, which drives the writer over a socket to the fake, and for the remote lane the real `Server` loop:

| Area | Cases |
|---|---|
| Selection and endpoint (G8) | Local is the default. The API is not settable, and the fake is reachable only through `test_only_gmail_api` on 127.0.0.1. A send path cannot be addressed. A symlinked credential or a group-writable ancestor stops the start (run as a non-root user). On real paths (B11): a link two levels above, a chain of links, a linked file, a world- or group-writable ancestor, an ancestor of another uid (as root), a group-readable file or directory: each stops the start, and a create reads nothing from the file and makes no Gmail call. A sticky shared ancestor is trusted and writes. A request the writer cannot carry is refused at proposal. |
| The draft (G3, G7) | One draft, exactly as approved, as Gmail stores it. No internal identifier in its headers. Text matches in 6 cases after provider re-encoding, trailing blank lines included. A changed character, an exact-case local part or another mailbox is a mismatch. An added To, Cc, Bcc or Subject is never the approved draft, nor a second From, a foreign Sender, Resent-To, Resent-Bcc, Resent-From, Reply-To (even the mailbox's), Mail-Followup-To or Disposition-Notification-To (B7). A Sender that is the mailbox, and headers that route nothing, are still the approved draft. Blank lines added or removed at the end are a change. Five subjects a header would trim, decode or split are refused at proposal (B7D). | With the Message-ID replaced as Gmail does, an answered create is recorded by its draft id, and a lost one is found by its content, also when it lists late, and is never repeated. |
| Unknown outcomes (G1, G6) | A lost answer is recovered. A draft appearing after 16 minutes and after 30 days is still recorded. A closed request records its draft when it is found later. One that never appears is never recorded as not made; another proposal for the same ledger state is refused, before and after `close`, and allowed only after the ledger moves, with the earlier request shown. A draft edited, sent or deleted, after a day: never recorded as never created; stripped of its Message-ID but otherwise exact: recorded. A draft id Gmail gave is read by id (unchanged and stripped: recorded; edited: `invalid`; sent or deleted: `gone`), with no listing. 500, 503, 408, 404, 409, malformed and dropped answers: never retried. After an unknown outcome, neither expiry nor a ledger change refuses it or retries. |
| Definite refusals (G6) | Unreachable, unauthenticated, insufficient scope, a broader grant (compose and send), rate limited, bad request and an expired token: each retried while approved. At most 3 creates in all. After a refusal, expiry or a stale ledger stops the retry. |
| Not this request's | A duplicate, another action's or another recipient's draft carrying the Message-ID: never adopted. With the Message-ID replaced: two exact drafts are `invalid`; an edited copy beside the request's draft is no second candidate; a draft recorded for another request with the same text is never adopted; the same text outside the customer's thread is not the reply (`test_reply_threading.py`). Another mailbox's credential: never written through. A schema-1 action: refused before any call. |
| Lookup (G2, G5) | `status` and `pending` make no Gmail call. Duplicate ids across pages are one draft. An endless listing or a repeated token is `unknown` within 10 pages. A lookup over its call or time budget is `unknown`. A lookup's calls are paced (B4). An answer trickling in a byte at a time forever is cut at the deadline and is `unknown`. Quota exhaustion is a refusal for a create and `unknown` for a lookup. While a create waits 20 s at Gmail, the real `Server` answers `status` and `pending` at once, refuses a second `execute` with `writer_busy`, then answers the first. |
| Crashes and restarts | Killed between the draft and its record: recovered at start. Killed after the dispatch: never re-created, never refused, closable. After definite refusals a restart sends nothing. An older store gains `closed_unresolved`. |

`tests/olo/test_draft_conflicts.py` (12 cases, B1, B2, B5) drives the same executor and fake:
- **B1A.** R1 lost and closed: a same-ledger proposal is refused; R1 found and recorded: still refused (`draft_exists`); the ledger moves: R2 is proposed with R1 listed (executed, verified) and named in `earlier_unknown`. On a store batch 6 left behind (R2 accepted, one approved, before the check): approval and execution are refused, with nothing written.
- **B1B.** An executed request blocks a second, across a restart; an approved one blocks any other proposal until its approval lapses; one killed after its dispatch blocks before and after the restart. Four executors on one store, each proposing, approving and executing for one commitment: one draft. The local outbox: the same rule, and a new ledger state still writes.
- **B2.** Closing a request whose draft Gmail named and a person sent: the result names the draft, keeps the earlier result and the `gone` evidence, and never says "not known"; an unknown outcome still says so. The operator command shows `gone`.
- **B5.** A create job that raises, through the real `Server` completion: answered `write_failed`, not busy, the dispatch kept open, and the next `execute` only looks. A lookup job that raises: `unresolved`, not busy.

`tests/olo/test_local_outbox_refusal.py` (15 cases, the batch-7 closure review's local-outbox regression) drives the same executor with the local outbox:
- **The two cases.** A corrupted draft under the request's name (`OutboxConflict`) that the operator removes before `reconcile`; and an `ENOSPC` write whose approval then expires, with and without a restart in between. Each request ends `refused` with outcome `not_created`, its `dispatched`, `not_created` and `refused` events in that order, and a replacement for the same ledger state is proposed, approved and written: the one draft, which then blocks a third (`draft_exists`). Against a869e7d0 each replacement was refused `outcome_unknown`.
- **Not absence.** A partial draft, another action's draft, a symbolic link, or an outbox that cannot be read, left at `reconcile`: `unresolved`, outcome `unknown`, no `not_created`, and replacements refused, before and after a restart. A draft linked into place before the directory sync failed: recovered `executed` after its approval expired, never `not_created` or refused. A successful draft blocks a second across a restart.
- **Upgrade.** A store as a869e7d0 left both cases (deadlocked), and one also rebuilt without the newer states: the restarted executor migrates it, records the absence once (`absent_recorded`), and a replacement is written. Something under the refused request's name at the restart keeps it blocked.
- **Races and Gmail.** After case B, four executors on one store each propose, approve and execute a replacement: one draft. With Gmail, a create that made nothing and is never found stays `unknown` through `reconcile`, restarts and `close`, with no `not_created` recorded, and the same ledger state takes no replacement.

`tests/olo/test_reply_threading.py` (43 cases, G4, B8–B10) builds the ledger as ingestion does. It uses `email.content` signals from Gmail API messages, their identity resolution, the mailbox state, and versions whose source is `gmail:<id>`, and drives the executor to the fake.
- **Threading.** The pending request's thread, with `In-Reply-To` and `References`, and Gmail threads the draft. Confirmed in thread A and asked in thread B: answered in B. Calendar-confirmed then a Gmail reschedule: answered in the email's thread. A request from outside Gmail, and a calendar move: a new thread, with the reason shown. A 33-token `References` chain: the newest 19, each once.
- **Refused at proposal.** 7 missing, malformed or injected Message-IDs. Malformed `References`. A subject with a line break. A dropped subject. A Cc, a second To, another sender, two senders, an unresolved identity, a message the business sent. To a third party with the business blind-copied, Cc-only (to the business or not), two third-party To (B8). Stored with TRASH, SPAM or DRAFT and no mailbox-state record (B9). An executor without the business mailbox configured. The one recipient may be the mailbox in any case. A trashed, spammed or deleted source. Another mailbox's source, or a message ingested twice. A Gmail thread with no message, or a message with no stored headers.
- **After approval.** A trashed source, a revoked address or a newer request in another thread: `STALE`, with no Gmail call. A draft Gmail put in another thread: `reconciliation_required`, never retried. The operator sees the thread, the message and the source it answers. A trashed source makes `status` not current, with the reason, and the approval command refuses before the passphrase (B10).

`tests/olo/test_gmail_token.py` (14 cases) runs consent and refresh against a loopback fake of Google's token endpoint (PKCE checked, the client checked, refresh tokens tracked) and the strict fake Gmail:
- a compose-only grant for the mailbox is kept, 0600, and the writer makes a draft with its token;
- a broader grant, another mailbox, no refresh token and a denial each keep nothing;
- a redirect or pasted address with another state is not the answer, and a pasted address alone completes consent;
- refresh renews only near the end, keeps a rotated token and reports an old grant;
- a revoked grant exits 4 and leaves the file;
- a group-readable or symlinked grant is not read and nothing is sent;
- the endpoint is Google's or loopback, the commands refuse root, and the refresh unit writes only the credentials.

`tests/olo/test_operator_reach.py` (10 cases), with the same fake:
- an operator without `gmail.draft` has its approval and execution of a Gmail draft refused, and the one holding it does not;
- a local approval is not executed after a switch to Gmail;
- an operator without a grant still writes local drafts;
- a delegated operator holding `gmail.draft` is refused on an executor that is not a test executor, approves and executes on a test executor, and its approval is not executed (even by the business's operator) once the executor is no longer one;
- `test_executor` must be a boolean and is false by default;
- operators from before reach was recorded are local-only; one enrolled with the earlier `--external` flag holds `gmail.draft` only, recorded once as an event;
- a grant must name a known action (`gmail.send` is refused);
- the enrol command records only the grants it is given, refuses an unknown grant, the earlier flag, a repeated flag, and a delegated grant outside a test executor, and records a delegated operator on a test executor.

Every test's teardown asserts that no send was attempted, nothing was created in another mailbox, and only the four routes were called. The four files, with the executor recovery, IPC, operator command and draft-action tests, pass as root and as an unprivileged user (`nobody`) on the WSL host (214 passed; the foreign-owner row needs root). The audit's own script is in §9.12.

### 9.12 The independent audit's script

Neon's `reverify_gmail_draft.py` was run unchanged against batch 5 (every finding CONFIRMED) and against batch 6. Batch 6 runs it through a wrapper that translates only what has an equivalent: the old `gmail.api` key, and the old call shapes of `message_bytes` and `mismatch`. Each sub-scenario runs from the script's own lines.

| Scenario | Outcome |
|---|---|
| FALSE-REFUSAL-DELAYED | not reproduced: reconcile at t+16 min is `unresolved`, not `refused` |
| FALSE-REFUSAL-HEADER-STRIP | not reproduced: with no Olo headers to strip, the draft is still the approved one and is recorded `executed` |
| TO-CASE-SENSITIVE | not reproduced: no mismatch |
| BODY-TRAILING-NEWLINE | not reproduced: no mismatch |
| STATUS-NPLUS1-BLOCKING | not reproduced: `status` makes no Gmail call |
| 4XX-UNLIMITED-RETRIES-AND-408 | not reproduced: the third refusal ends the request (`write_refused`) |
| LATE-REFUSAL-AFTER-APPROVAL | not reproduced: refused at proposal, before approval |
| WRONG-THREAD-SOURCE | not reproduced: a thread with no Gmail message behind it is refused at proposal |
| PAGINATION-DUP-ID, PAGINATION-EMPTY-LOOP | not runnable: they mock `GmailDrafts._get` with batch 5's signature and its `X-Olo` header. The same faults run over HTTP in `test_gmail_draft_writer.py`. |
| POSITIVE-BOUNDARY-CONTROLS | not runnable: `_call` now needs a budget, and `api_allowed` is gone. The same controls are in the tests. |

Batch 7: Neon's `reverify_batch6.py` was run unchanged, on Linux (the executor's platform; the script's own platform, Windows, has no `os.geteuid`) with `umask 077`, so that its fixture writes a private credential. Batch 7 refuses the 0644 credential its fixture otherwise writes, before reading it (§9.3). Each of its six scenario groups ran on its own: an assertion that a batch-6 defect path is still open stops only its group. Against 6835b50f every B finding was CONFIRMED and every G scenario passed, as in Neon's report.

| Scenario | Batch 7 |
|---|---|
| G1-reverify-delayed, G2-status-zero-calls, G4-pending-thread-selection, G6-ambiguous-never-retried, G6-max3-across-restarts, G8-config-isolation, G3-core-semantic-checks | PASS |
| NEW-B1A-WARNING-VANISHES, NEW-B1B-…, NEW-B2-… | not reproduced: the group stops where the script asserts R2's same-ledger proposal after R1's close is accepted; it is refused (`outcome_unknown`). B1A, B1B and B2 run in `test_draft_conflicts.py`. |
| G5-paging-guards, G2-server-off-loop | the group stops first at its dup-ids reconcile over 121 drafts: within 60 calls that lookup is `unknown` (fail-closed, §9.6). Rerun as a diagnostic with batch 6's 150 calls, both PASS. |
| NEW-B5-BUSY-LEAK-ON-JOB-EXCEPTION | not runnable: the probe calls the private `_defer` with batch 6's signature, which now takes the reply for a failed job. Covered through the real `Server` in `test_draft_conflicts.py`. |
| NEW-B7-MISMATCH-HEADER-GAPS | not reproduced: the group stops where the script asserts a second From is accepted; it is a mismatch. The rest of its probes, B7D and G7-message-id-rewrite-check (not reached) are covered in `test_gmail_draft_writer.py`. |
| NEW-B8-THIRD-PARTY-TO-OR-CC-ACCEPTED | not reproduced: the group stops where the script asserts a third-party To is accepted; it is refused (`ledger_refused`). B9, B10 and G4-schema1-compat (not reached) are covered in `test_reply_threading.py` and `test_gmail_draft_writer.py`. |
| NEW-B11-CRED-ANCESTOR-SYMLINK-RESOLVE | not runnable: it mocks `Path.resolve` against `server._credential_problems`, which is gone. `google_api.credential_problems` resolves nothing, and is tested on real Linux paths. |

The batch-7 closure review: Neon's `reverify_batch7.py` was run unchanged on Linux with `umask 077`, against a869e7d0 and with the correction (§9.4, rule 4), each of its five priority groups on its own.

| Scenario | a869e7d0 | Corrected |
|---|---|---|
| REG-LOCAL-OUTBOX-RECONCILE-DEADLOCK, REG-LOCAL-OUTBOX-EXPIRED-DEADLOCK | CONFIRMED | PASS: the replacement is proposed |
| P1-B1A-B1B-gmail, P1-approved-conflict, P1-concurrent-atomicity, P2-B8-B9-provenance, P3-B11-credential-walk, P3-B7-B7D-mime-subject, P4-B2-truthful-close, P4-B10-source-drift-pre-passphrase, P4-B4-pacing-and-cap, P5-compatibility | PASS | PASS |
| P4-B4-slow-drip-watchdog, and P4-B5-worker-exception-releases-busy after it (covered in `test_draft_conflicts.py`) | stops: on Linux the cut socket ends the body short, and `http.client` returns the short read instead of raising, so `_call` gives a 200 whose JSON does not parse rather than `_NoAnswer` | the same. Both callers fail closed on it: a create's outcome is `unknown`, a lookup is `unknown`. The deadline itself holds (`test_gmail_draft_writer.py`). |

## 10. Moving a Calendar event

The second external action. When the business accepts a customer's pending reschedule, the executor moves the Calendar event that holds the commitment to the slot the customer asked for. Nothing is moved until an operator approves exactly that move.

**Status, 2026-12-06:** steps 1–6 of §10.5 are done. On the accept test executor, the owner consented to `calendar.events` and let `dev-operator` approve moves there (never in production). The first live move, from the agent's proposal to the ledger's new version, is recorded in EXTRACTION_ACTIVATION.md §7.14. The reply confirming it (§10.7) became a Gmail draft in the customer's thread, approved by dev-operator and not sent (EXTRACTION_ACTIVATION.md §7.16).

### 10.1 The action

`calendar.move_event` is a proposal of its own, separate from the reply draft. Each action has one effect, one grant and one recovery rule. A reschedule the business accepts is therefore two proposals, two approvals and two effects: the reply draft and the move.

The agent names the commitment, and nothing else. When the request came by email and the email gives no time with the new date, the event keeps its own time: a start time from the agent that differs is refused ("ask them before proposing …"), so a time no one wrote never reaches the customer (M4 review F3). The executor reads everything else from the ledger and records it in the action, which the operator approves:
- the event: `calendar_id`, `event_id` (from the commitment's provider key, `gcal:<calendar>:<event>`), and its `time_zone`;
- `from`: the event's current start and end, exact instants with offsets, which must be the ledger's confirmed slot;
- `to`: the new start and end. The start is the pending request's date at its start time: the ledger's for a request made in Calendar; for one made by email, the time the customer wrote with that date in the request's own email ("Friday, December 18, 2026 at 10:00 AM"), on the event's own clock. The email's time is read deterministically from the customer's own unquoted words, only when written right at the date; two times, or "10 or 11am", give no time and the proposal is refused. An agent's time must agree with the ledger's or the email's. The end keeps the event's duration;
- the ledger fingerprint (`basis`), as for a draft. A ledger change after approval stops the move (`stale`).

It is refused at proposal when:
- the commitment is not a Calendar event;
- there is no pending request by the customer;
- the event is recurring, is an occurrence of a series, or is cancelled;
- the business does not organise it (only the organiser moves an event for everyone);
- a start time named by the agent contradicts the ledger's.

### 10.2 The calls, and nothing else

| Call | Use |
|---|---|
| `GET calendars/{calendar_id}/events/{event_id}` | Before the move: the event must still be at `from`, organised by the business, not recurring, not cancelled. Its `etag` is kept. Afterwards: the read-back, and the lookup after a lost answer |
| `GET calendars/{calendar}/events?timeMin=<to.start>&timeMax=<to.end>&singleEvents=true&showDeleted=false&maxResults=50`, on each calendar the writer moves events on | Just before the PATCH: the approved slot must be free. Any other event that overlaps it (all-day included; cancelled and `transparent` ones not) refuses the move, `not_created`; so does an unreadable answer or a second page (M4 review F2). The same read is made once when the move is proposed: its answer (`free`, why not, or `unknown: ...`) is told to the agent, recorded as `availability_checked` on the move, and shown with it in `olo-operator inspect` and `pending`. It informs the decision; the read before the PATCH decides |
| `PATCH calendars/{calendar_id}/events/{event_id}?sendUpdates=none`, `If-Match: <etag>` | Body `{"start", "end"}` only, each `{"dateTime", "timeZone"}` |

No insert, delete, invitation send or attendee change.

`sendUpdates=none`: Google sends no email about the move. The customer learns of it from the approved reply, and the executor never sends mail. Their own calendar copy still shows the new time.

### 10.3 At most once, without a correlation token

`If-Match` makes the move conditional on the event being exactly as read before it. A PATCH that applied changes the `etag`, so any repeat fails with 412 and changes nothing. That is why a create here may be retried, unlike a Gmail draft:
- **2xx:** read back. At `to`, the move is executed.
- **412:** the event changed since it was read. Read again: at `to`, executed; otherwise refused (`NotWritten`). Someone else moved or edited it, and the approval was for moving it from `from`.
- **400, 401, 403, 404, 429, or never sent:** `NotWritten`.
- **Anything else, or no answer:** the outcome is unknown, and the event is read:
  - at `to`: executed;
  - at `from` with the same `etag`: not moved (`absent`). A retry under the same `If-Match` is safe, so absence is final for this writer;
  - anything else: `invalid`, `reconciliation_required`, for an operator.

### 10.4 Who may approve it

- A new grant, `calendar.move`. A delegated operator holds it only if enrolled with it, and only on a test executor (§3). Outside a test executor a delegated operator decides nothing at all: no approval, rejection, `reconcile`, `reconcile_sent` or `close` (M4 review F4).
- The executor's own Calendar credential is a separate file and a separate consent from the compose grant: `https://www.googleapis.com/auth/calendar.events`, for the business's calendar. That is the mailbox owner's consent. The ingestion grant stays read-only.

### 10.5 Build order

1. The writer, with a strict fake of the two calls: `from` and `to` checks, `If-Match`, 412, lost answers, read-back, time zones and DST, and no other call ever made.
2. The ledger side: the action from the commitment, the provider key, the latest event revision and the pending request.
3. Protocol and executor: requests carry their operation. The writer and grant are chosen per operation, and the per-commitment conflict rules apply per operation.
4. The operator's `inspect`: `MOVE CALENDAR EVENT — NO EMAIL`, with from and to in the event's time zone.
5. The agent's `olo_propose_calendar_move` tool, offered only where the executor has the writer.
6. The credential's consent and refresher, provisioning, and a supervised live move on the test calendar. A live move needs the owner's Google consent for `calendar.events`, and the owner's decision whether `dev-operator` may approve Calendar moves on the test executor.

### 10.6 What is built (offline)

- **The writer**, `olo/executor/calendar_move.py` (`CalendarMoves`, name `gcal`, grant `calendar.move`, `absence_is_final`, remote). It moves events only on the calendars the configuration names. The Google wire it shares with the Gmail writer is `olo/executor/google_api.py`.
- **The ledger side**, `olo/calendar_action.py` (`move_proposal`): the action's fields from the ledger alone, refused as §10.1 says. The time zone is the event's own, from its stored resource. For a request made by email, the start time is the one the customer wrote with the date (§10.1); only where the email gives none must it be named, as HH:MM. Where the ledger or the email holds the time, a named one must agree.
- **The protocol**, `olo/executor/protocol.py`: `propose_move` (`commitment_id`, `start_time`, which is `""` or HH:MM), and the `calendar.move_event` action (`Move`, schema 1). The business socket accepts `propose_move`; approval, execution, reconciliation and closing are the same operator requests as for a draft.
- **The executor** chooses the writer by the action's operation (`config.writers`). The per-commitment rules of §9.4 apply within one operation. A move and a reply for the same request never block or supersede each other, and a move never joins another move. A move's drift check is its ledger fingerprint alone: any new revision of the event changes it. `pending` names the operations the executor makes.
- **The configuration** (`executor.json`):
  - `calendar`: `account` (the address whose consent the credential holds), `credential` (an absolute path, its own file beside the Gmail one), and optionally `calendars` (the calendar ids moves are made on; the account's own by default). Without `calendar`, a move is refused at proposal.
  - `test_only_calendar_api`: only `http://127.0.0.1:<port>`, and only with `calendar`.
  - `self_check` holds the Calendar credential to the same rules as the Gmail one (§9.3), and reports it missing.
- **The operator's `inspect`** shows `MOVE CALENDAR EVENT — NO EMAIL`, the calendar, the event, its time zone, and from and to as the event's own wall-clock times with their offsets. It asks "Approve this move exactly as shown?". `pending` lists a move by its event and new start.
- **The agent's tool**, `olo_propose_calendar_move` (`commitment_id`, `start_time`). It is offered only when the connected executor said, at `hermes olo actions connect`, that it makes moves. Its answer says the event has not moved. The customer brief's guidance says a move happens only once an operator approves it and it is made.
- **The grant**, `calendar-consent <config> <client.json>` and `calendar-refresh <config>` (`olo/executor/gmail_token.py`, shared with the Gmail grant as `Target`s). Consent asks for `calendar.events` alone, with the calendar's account as the hint. The grant is kept only when Google granted exactly that scope and the token's holder **owns** the account's calendar: `events.list` with `maxResults=1` on it must answer `accessRole: owner`. A calendar merely shared with the person who consented is refused. The grant is `credentials/calendar_events_grant.json`, beside the writer's credential, and never touches the Gmail grant's files. `install.token_units(..., which="calendar")` gives its refresh timer, `<unit>-calendar-token`.
- **Tests:** `test_calendar_move_writer.py` (the writer against the fake), `test_calendar_action.py` (the ledger side), `test_calendar_move_executor.py` (proposal, approval by grant, execution, lost answers, ledger changes, the operator's view, moves beside replies, the reply confirming a move (§10.7), over a real ledger, and the configuration), `test_calendar_token.py` (consent, the owner check, refresh).

On the accept test host the Calendar commitments' calendar is the business account's own (the same address as the Gmail mailbox), so `calendar.calendars` needs no value there.


### 10.7 The reply confirming a move

A customer's request can need two replies: an acknowledgement while it is pending (§9.7), and a confirmation once the business has made the change. The move resolves the pending request, so the precondition of §9.7 alone left no way to confirm it (EXTRACTION_ACTIVATION.md §7.15).

`olo.draft_action.completed_request` is the second thing a reply may answer. It is read from the ledger alone, never from the agent or from an executed move request. All of these must hold:
- the latest confirmed version is the business's `confirm_change`, recorded from a Calendar revision (a provider source kind);
- the customer's latest request (`request_change`) came before it, with no other confirmed version in between. So it was pending when the change was made, and nothing else answered it;
- the event is now on the date that request asked for. When the request carries a start (a Calendar request), the event starts there. When it was made by email, it starts at the time the email wrote with the date (§10.1). If the email gives two times or an unclear one, the confirmation is refused. If it gives the date alone, only the date is checked.

A change that does not match the request is refused (`ledger_refused`) and says what differs. The confirmation then gets the same checks as any reply:
- **threading:** it goes in the request's own email thread, with the checks of §9.7 on recipient, sender, mailbox and subject;
- **operator view:** `inspect` shows `Reschedule DONE: the customer asked for <date> …; the business moved it in Calendar, ledger version N`;
- **stale and duplicate checks:** `reply_drift` runs at approval and execution, and the per-commitment rule of §9.4 still allows one draft per ledger state. The acknowledgement and the confirmation are made at different ledger states, so each is allowed once. A second confirmation is refused with `draft_exists`, and so is any confirmation proposed before Calendar ingestion has recorded the move, because the ledger state has not changed.

**Toward a single approval.** In production the owner is to approve one reschedule proposal, holding both the Calendar change and the confirmation, with one decision. Olo then makes the move, verifies it and sends the confirmation. `completed_request` is the gate that such a combined action applies before its email step. The confirmation's text is fixed at approval. It is sent only once the ledger shows the change made, as asked, and never otherwise. A move that fails or does not match leaves the email unsent. A send whose outcome is lost is never repeated (§9.4). The single decision is built: see §11. The two separate requests remain for an executor that does not send.


## 11. A reschedule approved once: the move, then the confirmation sent

The production workflow: the owner approves one reschedule proposal with one decision. It holds the Calendar change and the reply confirming it. Olo then makes the move, checks it, and sends the reply. **Status, 2026-12-07: built, configured on the accept test executor (`send_confirmations`), and run live once, as the user authorised: the December 21 → 23 pair, approved by `dev-operator` under one hash, the move made at 08:07 UTC and the reply sent exactly once at 08:19 UTC, after Calendar ingestion recorded the move. Not configured on any production executor. The M4 review's fixes to this workflow are in §13.**

### 11.1 The proposal

The agent's `olo_propose_reschedule` (`commitment_id`, `start_time`, `subject`, `body`) sends `propose_reschedule`. From one ledger read (`olo.calendar_action.reschedule_proposal`), the executor records two requests, or neither:
- **the move** (`calendar.move_event`), exactly as `propose_move` builds it (§10.1), naming its reply in `confirmation`;
- **the reply** (`gmail.send_reply`), with a draft reply's fields and checks (§9.7: recipient, the request's own email thread, sender, mailbox, subject). It names its move in `after`, the request it answers (`answers`: the request's source document; `asked`: its date), and the slot the ledger must show afterwards (`slot`: the move's `to`). A reply that would start a new thread is refused: a confirmation goes only in the customer's thread. Its text must confirm the move it is approved with (M4 review F3 and its recheck): it writes the new date; every date it writes is the new slot's or the old one's, with the right weekday if it writes one; it writes the new start time; and every clock time it writes, anywhere in the text, is the new slot's start or end, read exactly (am/pm and 24-hour: "10:00 PM" never confirms 10:00, "3:00-4:00 PM" is 15:00 to 16:00). A time it writes that is not one exact clock time ("at 10", "10 or 11am", "noon") refuses it.

The reply may also promise nothing the approval does not do. Approving the pair does exactly two things: the move, which Google announces to no one (`sendUpdates=none`), and this one reply. One statement of that, `protocol.RESCHEDULE_EFFECTS`, is what the agent's `olo_propose_reschedule` description and its context brief say, and what a refusal quotes. A reply that announces anything further is refused: an invitation or calendar update "on its way", a reminder, text, call or follow-up, "will be sent" or "you'll receive". A clause that denies it ("no separate invitation will be sent") and an instruction to the customer ("just reply to this email", "call us if…") are accepted. This is a word-pattern check for the common false promises, not a reading of the reply's meaning; the operator still reviews every reply. It was added after the live reschedule of 2026-12-08, whose proposed reply said the Google Calendar invitation was "on its way" and was stopped only by that review.

Each half gets the same conflict and supersede rules as a single request of its operation (§9.4 rule 6). A replaced move takes its unapproved reply with it.

### 11.2 One decision

`status` of the move shows both halves. `olo-operator inspect` shows `RESCHEDULE — MOVE THE CALENDAR EVENT, THEN SEND THE REPLY BELOW`: the move, then the reply verbatim, with a note that it is sent only once the move is made and the ledger shows it. The approval names `approval_hash` = SHA-256 of `<move hash>:<reply hash>`. `olo-operator` recomputes both action hashes and the pair hash before it asks for a decision.

`approve` on the move, with the pair hash:
- needs an operator whose reach holds **both** grants, `calendar.move` and the new `gmail.send`;
- checks both halves against the ledger and the conflict rules;
- approves both, or neither. The move's approval lasts `approval_ttl_seconds`. The reply's lasts `CONFIRM_WINDOW` (2 hours), long enough for Calendar ingestion to record the move.

Approving the reply alone, or the move with its own hash, is refused. There is no other approval step. Rejecting either half rejects the other too while it is still `proposed` or `approved` (`also_rejected`); a half already made stays as it is (M4 review F7).

### 11.3 After the approval

`olo-operator approve` executes the move at once (§10.3). The reply is never sent by a client request. The executor sends it itself (`Executor.advance`, every 30 seconds between requests), only when all of these hold:
- its move is `executed`;
- Calendar ingestion has recorded, since the move was approved, a revision of the event that no longer has it at the move's `from` (whatever else the ledger records meanwhile: M4 review F6). The approval's time is fixed, so a move the executor records `executed` only later, by reconciliation or by a few milliseconds, still counts (the recheck). Then `olo.calendar_action.move_confirmed` must show the change made as asked:
  - the business's Calendar change (`completed_request`, §10.7) answered exactly the request in `answers`;
  - the event starts at the approved `slot`;
- the customer's verified address and the reply's thread still hold (`reply_drift`);
- no other reply for the commitment is in flight (§9.4 rule 6);
- the approving operator still holds `gmail.send` here.

Until then it waits (`execute` answers `waiting`, without refusing it). Some outcomes refuse it for good, and nothing is sent:
- a move that was rejected, refused, superseded or closed;
- a ledger that shows any other change (another slot, a newer request from the customer);
- an approval older than `CONFIRM_WINDOW`.

The ledger is the authority throughout. The writer's own read-back of the event is not enough to send the reply, and neither is the agent's word.

### 11.4 The send, at most once

`olo.executor.gmail_send.GmailSends` (name `gmail_send`, grant `gmail.send`) is the draft writer with one more call, `messages.send` with `threadId`. It makes no other call.

Its credential is the executor's `gmail.compose` grant, which may send but never read a sent message: `messages.get` and `threads.get` need a read scope. (Live on 2026-12-06 the first version read the sent reply back, got 403 "insufficient authentication scopes", and left a correctly sent reply `reconciliation_required`.) Gmail's answer to the send is therefore the evidence. The message Gmail accepted is the approved bytes Olo built from the action.

| Outcome of `messages.send` | What is recorded |
|---|---|
| A message id, in the customer's thread, not labelled `DRAFT` (and `SENT` when labels are given) | `executed`, result `gmail:<message id>`; the `executed` event records the message and thread Gmail answered |
| A message id in another thread, or labelled as not sent | `reconciliation_required` (`invalid`): sent, but not as approved. Never sent again; an operator can only close it |
| A message id with no thread | `reconciliation_required` (`unknown`): sent, where not known. Never sent again |
| Not processed (no connection, the credential or mailbox check failing first, 400, 401, 403, 429) | `not_created`: nothing was sent. Retried only by an operator's `execute`, while the approval stands, at most 3 times in all (§9.4 rule 7) |
| Anything else, or no answer | `outcome_unknown`, then `reconciliation_required`: the executor cannot look in the mailbox, not found is never "not sent", and nothing sends it again. An operator looks in the mailbox's Sent folder |

An operator settles a reply left `reconciliation_required` from what they see in Sent, never by sending: `olo-operator reconcile-sent ID --operator NAME --message MSG --thread THREAD --reason TEXT` (op `reconcile_sent`). The executor records it `executed` only when:
- Gmail answered this request's own send with that message id (its `draft_created` event);
- the thread is the customer's;
- the executor did not record that answer as not the approved reply (`invalid`);
- the message is recorded for no other request.

Anything else is refused and changes nothing. A reply whose answer was lost has no message id from Gmail, so it is never reconciled this way: it can only be closed. The earlier events stay; `looked_up` and `executed`, by the operator, record what they saw.

Per approval, at most one send whose outcome is uncertain is ever made. A sent reply cannot be recalled. Once it is sent (or approved, or in flight), a draft reply for the same completed change is refused (`confirmation_exists`), so the customer is not answered twice.

### 11.5 Configuration and roles

- `executor.json`: `send_confirmations: true` adds the sender. It needs `draft_writer: gmail`, `gmail.source` and `calendar`; otherwise the configuration is refused. Without it, `propose_reschedule` is refused (`cannot_write`) and the agent is not offered the tool.
- The sender uses the executor's existing `gmail.compose` credential. No new Google consent is needed.
- Operators: `gmail.send` is a new grant. In production only the owner, who is not delegated, holds it. On the accept test executor `dev-operator` holds it since 2026-12-07, a separately authorised change as `calendar.move` was, used only for a pair the user authorises (§3). No production executor has a delegated operator.
- The agent proposes and never approves. The executor acts only on an approval recorded with both hashes.

### 11.6 Tests

`tests/olo/test_reschedule_executor.py`, over a real ledger with the fake Calendar and a fake Gmail that is allowed to send:
- one approval makes the move, sends nothing until Calendar ingestion records it, then sends exactly once in the customer's thread, and never again;
- neither half is approved alone, and one decision needs both grants;
- a rejected move, a ledger showing another slot, or an expired window: nothing is ever sent;
- the fake refuses a `gmail.compose` token `messages.get` and `threads.get` (403), as Gmail does, and the sender never makes either call; Gmail's answer to the send is recorded as the evidence;
- a send whose answer is lost (before or after Gmail had it), or that fails after Gmail sent it, is `reconciliation_required` and never repeated; a reply Gmail put in another thread is never recorded as approved; a definite refusal (400, 403, 429) is retried only by an operator;
- the live reply of 2026-12-06 is reconciled from the Sent folder once, only with the message Gmail answered its send with, in the customer's thread, keeping the audit trail;
- a later draft reply for the same change is refused;
- an executor without `send_confirmations` proposes no reschedule, and the configuration rules are enforced.

`tests/olo/fake_gmail.py` sends only when a test sets `allow_send`. Every other Gmail test still fails on any `/send` call.

## 12. The business agent, started on a customer's new request

Until now a person started each agent turn (`hermes chat -q` as the agent). `olo.agent_trigger` starts it when ingestion records a customer's new request. It adds no service: it is a no-agent Hermes cron job in the business agent's own profile, ticked by the same scheduler unit the ledger owner uses (`install.scheduler_units(<install>, <agent user>, <agent home>)`), and the turn is the real agent's, `hermes chat -q` in that profile, with its own restricted tools.

### 12.1 What starts a turn

Each run reads the ledger, read-only, for what customers asked since the trigger was enabled (`setup` records the moment; earlier requests are never started):

| Found | Route |
|---|---|
| A customer's email the ledger recorded as a pending `request_change` or `cancel`, still the commitment's pending request, on a scheduled commitment, naming a date when it is a change (or a period Olo schedules by itself, §14), recorded on this one commitment, with no action on the commitment past the operator's approval | **agent**: one turn |
| The same, but no longer the pending request (replaced by a later one, or settled) | **skipped** |
| Any other such request: no date and no period (or a period Olo cannot schedule by itself, with why), several commitments, a commitment not scheduled, an approved or claimed action (or one awaiting reconciliation) on it | **review** |
| A customer's email Olo recorded nothing from (extraction `rejected`, `ledger_unresolved`, `ledger_invalid`) | **review** |

Model and content errors are not routed: the extraction stage retries them, and a request it then records is considered then. A request routed to review starts no turn; it waits for a person in `hermes olo agent-trigger status`, and the run that routes it exits 1, so Hermes records the job as failed (as ingestion does when items need an operator).

### 12.2 One turn per request

- The claim (a `triggers` row in state `running`) and its `started` event are committed in one transaction before the turn starts. A request with a row is never considered again, and a SQLite trigger refuses any change back to `running`, so no run, restart or concurrent run starts a second turn for it.
- A run that finds a `running` row whose run is gone, or older than `turn_seconds` plus twice the grace, settles it `interrupted`, with any proposals the executor received for the commitment since it started. It is never started again.
- The scheduler adds its own guards: the tick lock per home, and a oneshot unit that does not start while a tick is running.

### 12.3 The turn

- The turn is scoped to its request (M4 review F3): before it the trigger writes `turn_scope.json` (0600) in the profile's Olo home, in force for `turn_seconds` plus a grace past the gateway's own bound on the turn. Until then `olo_customer_context` answers only that customer (`out_of_scope` for any other, nothing read) and the three proposal tools propose only for that commitment. The trigger removes the scope early only when the turn's stream carries the gateway's result; a client killed or ended before that leaves it in force, since the gateway may still be running the turn. One triggered turn holds the scope at a time (`turn_scope.lock`), and the next waits out one still in force. A scope file that cannot be read refuses every call, whatever customer or commitment it names.
- The prompt names ids only: the customer, the commitment and the message. The agent reads the request through `olo_customer_context`, where the customer's words are labelled as data, and can only propose, through the executor's business socket. The trigger holds no operator credential, writes nothing to the ledger, and never approves, executes, sends or touches Calendar.
- Bounds, each with a fixed ceiling (`Settings`): `--max-turns` (default 6, at most 12) tool-calling iterations, the profile's `agent.run_budget_seconds`, which `setup` pins to `turn_seconds` (default 300) and without which no turn starts (the gateway runs the turn, refuses `--run-budget`, and keeps running a turn whose client is killed), and a group kill of the client at `turn_seconds` plus a 60 s grace, `runs_per_tick` (1) turns per run and `runs_per_day` (12) in any 24 hours, counted from the `started` events. A request over a bound waits, unrecorded, for a later run.
- Before any turn, the run refuses a profile that owns the ledger, has no linked ledger or no connected executor, or whose agent restriction is not in force (`olo.agent_profile.violations()`).

### 12.4 What a turn leaves

From the turn's `stream-json` events, checked against the executor's open requests:

| State | When | Waits for a person |
|---|---|---|
| `proposed` | The agent proposed for this commitment. The proposals are already in the operator's queue (`olo-operator pending`) | No: the operator decides there |
| `no_proposal` | It proposed nothing, or the executor refused its proposal | Yes |
| `failed` | The turn ended with an error, was killed at its time limit, or could not start | Yes |
| `review` | It proposed for another commitment, or named a request the executor does not hold open | Yes |
| `interrupted` | §12.2 | Yes |

Audit, all private to the agent's OS user:
- `olo/agent_trigger.db`: `triggers` holds one row per request (outcome, session id, exit code, tokens, request ids); `trigger_events` is append-only, and a row there is never removed.
- `olo/agent_turns/` keeps each turn's event stream and stderr.
- The Hermes session id ties the turn to its transcript.

### 12.5 Commands

As the agent's OS user, through the install's `bin/hermes`, so the job pins the install's interpreter:

| Command | Does |
|---|---|
| `hermes olo agent-trigger setup [--every 2m] [--max-turns N] [--runs-per-tick N] [--runs-per-day N] [--turn-seconds N]` | Enables the trigger from now (an earlier start is kept), writes the shim, and creates or updates the `olo-agent-trigger` no-agent job |
| `hermes olo agent-trigger plan [--since ISO]` | How each request not yet considered would be routed. Records nothing, starts nothing |
| `hermes olo agent-trigger run` | One run now, as the job runs it |
| `hermes olo agent-trigger status` | The requests considered, newest first, and what came of them |

Then, as root, install and enable the agent's scheduler units: `install.scheduler_units(<install>, "<agent user>", <agent home>)` (`olo-cron-<agent user>.timer`).

### 12.6 Tests

`tests/olo/test_agent_trigger.py` runs over a real ledger and a real executor in process. Only the agent's turn is replaced, by the real tools' effect, reported through Hermes's own `StreamJsonEmitter`. It checks:
- one turn per new request, its proposal in the operator's queue, and a prompt that names ids only;
- no second turn across runs, restarts, concurrent runs or a crash mid-turn;
- requests from before enabling are never started; a replaced request is skipped;
- an undated change, a rejected extraction and an approved action in flight each go to review;
- every turn outcome is classified, and none starts again;
- the daily bound, the settings' ceilings, and the append-only audit hold;
- the argv parses with Hermes's own `chat` parser;
- a turn past its time is killed with its process group;
- `setup` installs one no-agent job, idempotently, and refuses the ledger owner's profile.


## 13. The M4 review's fixes, 2026-12-07

An independent review of the live Dec 21 → 23 reschedule (Neon) found these, fixed as follows. The live repair is in EXTRACTION_ACTIVATION.md §7.17.

| Finding | Fix |
|---|---|
| **F1** Olo's own sent confirmation was read back from Sent mail as the business confirming the change: ledger v9 (`email.content`, no start time) replaced the Calendar's v8, and `scheduled_start` became NULL | A commitment that is a Calendar event (`calendar_identified`) takes its confirmed date and time from the event's revisions only. A confirmed state from any other source is not applied: `calendar_authoritative`, recorded and settled, no version (`olo.ledger._calendar_held`). A customer's unconfirmed request still applies. `hermes olo retry --calendar-slot COMMITMENT` restores a commitment such a version already overrode: it reads the event live (read-only), requires it to be exactly the revision the ledger last applied, appends that revision as a new version, keeps the overriding one in history, and records `ledger.calendar_slot_restored` in `audit_events` |
| **F2** no availability check | The Calendar writer reads the approved slot on every calendar it moves events on just before the PATCH and refuses an occupied one; the same read at the proposal is shown to the agent and the operator (§10.2) |
| **F3** a triggered turn could read and propose for any customer; reply text and start time unchecked | The turn's scope (§12.3); the reply's text (§11.1); the start time an email leaves out (§10.1) |
| **F4** a delegated operator's restriction held for approvals only | No decision of any kind outside a test executor (§10.4) |
| **F5** a year-less date over 183 days ahead resolved into the past | The window is 92 days back to 240 ahead, weekday-checked, unique or unresolved; `EXTRACTION_VERSION` 7 |
| **F6** any ledger change before Calendar ingestion refused an approved reply for good | The reply waits for Calendar ingestion to record a revision since the move (§11.3). A customer who writes again in that gap still stops it: the reply answers a message that is no longer their latest, and the new one gets its own turn |
| **F7** rejecting one half split or orphaned the pair | One rejection ends both while open (§11.2) |
| **F9** stale status line in §11 | Updated |

Not changed: Calendar ingestion still runs every 15 minutes, so a reply can wait up to about that long; F8 (a cancel starts a turn that proposes nothing; a turn's late proposal after its runner died is not noticed).

Tests: `tests/olo/test_calendar_authority.py` (the exact v8 → v9 failure, and the restore), `tests/olo/test_m4_review_fixes.py` (F3, F4, F6, F7), the availability cases in `tests/olo/test_calendar_move_writer.py`, the year-less cases in `tests/olo/test_write_safety.py`.

### 13.1 The recheck of 6078e5f2d4, 2026-12-07

Neon's read-only recheck confirmed F1, F4, F5 and F7, and found F2, F3 and F6 partly fixed:

| Finding | Fix |
|---|---|
| **F3** a reply could write "10:00 PM" for a 10:00 AM move (hours compared modulo 12), no time at all, a wrong time away from the date, or "10 or 11am" | Every clock time in the reply is read and compared exactly, and the new start must be written (§11.1) |
| **F3** a scope file that could not be read matched an empty customer or commitment id | It refuses every call (§12.3) |
| **F3** the scope was removed when the turn's client returned, while the gateway may still run the turn | It stays in force unless the gateway's result was seen, and turns hold it one at a time (§12.3) |
| **F6** the reply waited for a Calendar revision recorded after the move's `updated_at`, which a later reconciliation moves past the ingestion: the reply starved until it expired | It waits for a revision recorded since the approval that no longer shows the event at `from` (§11.3) |
| **F2** availability was not shown at proposal or review | The read at the proposal is shown to the agent and the operator (§10.2) |

Tests: `tests/olo/test_m4_recheck_fixes.py`, each case as Neon reproduced it.

Remaining: the availability shown is as Calendar answered at the proposal, not at the moment of review; a reply that writes a time in words ("ten thirty") is not read as a time; the move tool's schema still invites a start time the email does not give (`move_proposal` refuses any other than the event's own).

## 14. A customer who asks for a period, not a date (M4 Resolution Hardening)

The live request of 2026-12-08, "Hey, can I reschedule my appointment? Any day any time next week is good.", named no appointment and no date. Olo now handles it, under rules decided by the user that day. **Status: built and tested offline; not deployed, and no executor has scheduling rules configured, so every executor still refuses it (below).**

### 14.1 Which appointment (the ledger)

A customer's `request_change` for an appointment (a `meeting`) that names no appointment, no key and no date (`olo.ledger._find_matches` step 4, `_sole_appointment`) matches their only eligible upcoming appointment, as the user authorised on 2026-12-08. Eligible means: any type (an upcoming delivery too, so it makes the request ambiguous), `scheduled`, not a recurring series or one of its occurrences, starting after the email was sent. It matches only when exactly one is eligible, it is of the request's type, and no commitment of the customer awaits an operator. Otherwise the request is unresolved, with the count, and goes to review. The version records "matched as the customer's only upcoming appointment". The sender must be verified: an email whose sender is ambiguous records nothing, as before. A `cancel`, or a change to a delivery, naming nothing still matches nothing (S1–S4 hardening, L3).

### 14.2 Which period (the customer's own words)

The request records no date. The period is read from the request's own email, at the trigger and again at every proposal, by a closed grammar in Olo code (`olo.request_window.read_period`), never by a model. The extraction contract is unchanged.
- **Read:** `next week` (Monday to Sunday of the following week), `this week` (the rest of it), `tomorrow`, optionally with `morning`, `afternoon` or `evening`. The days are counted in the business's time zone from the instant the email was sent (`olo.executor.scheduling.window_days`), across week and year boundaries.
- **Allowed:** the customer may name their current appointment (its date, weekday or time). A greeting ("Good morning") is not a part of the day, and "any day", "any time" constrain nothing.
- **Not read, so it goes to review with why, never ignored:**
  - a narrowed period ("early next week");
  - a period set aside ("next week doesn't work");
  - several periods, or several parts of the day;
  - any other date, day of the month, weekday or clock time;
  - a bound ("after 3pm");
  - "noon", "lunch", "weekend", "today" or "in two weeks".

### 14.3 Which slot (the executor's rules)

The executor's `executor.json` holds the business's scheduling rules (`scheduling`, which needs the `calendar` writer). Every field is required, with no default:
- `time_zone` (IANA);
- `hours` per weekday (`{"mon": [["09:00", "17:00"]], …}`; a day not listed is closed; spans never run overnight or overlap);
- `min_notice_minutes`;
- `buffer_before_minutes` and `buffer_after_minutes`;
- `slot_step_minutes` (dividing the day).

`day_parts` is optional and redefines `morning`, `afternoon` or `evening` (by default 00:00–12:00, 12:00–17:00, 17:00–24:00), always cut to the working hours. Invalid rules refuse the executor's configuration. With no `scheduling` block, Olo chooses no slot: `reschedule_slot` and a period's `propose_reschedule` are refused (`no_scheduling_rules`) and the request is left to a person.

The slot is the earliest start on the grid (`olo.executor.scheduling.earliest_slot`) that:
- lies inside the period's days, the working hours and the part of the day asked for;
- is at least the notice after now;
- keeps the appointment's length;
- is clear of every other event on the executor's calendars by the buffers. An all-day event fills its day. A time a DST change skips is never chosen.

Calendar is read over the whole period for this: a read that cannot be complete refuses. The choice is deterministic and says why.

### 14.4 One approval for exactly that slot

- **The slot:** `olo_reschedule_slot` (business socket `reschedule_slot`, read-only, logged as `slot_chosen`) tells the agent the slot Olo would choose, the period and the rules applied.
- **The pair:** the agent then calls `olo_propose_reschedule` with no start time and a reply confirming exactly that slot. A start time is refused. The executor chooses the slot again from Calendar at that moment and records the §11 pair:
  - the move's `to` is that slot;
  - its `clear` is the slot widened by the buffers, part of the action and its hash;
  - the reply's `asked` is the slot's date;
  - availability is recorded as `free`;
  - the reply passes every §11.1 check against that slot.
- **No slot:** nothing is proposed, and the agent proposes with `olo_propose_reply` a reply asking the customer for other days.
- **Approval:** the operator sees the move, "Kept clear …", the reply, and approves once (§11.2).
- **The Calendar check:** before the PATCH, the Calendar writer checks that `clear` is still free, so an event added since, even inside a buffer, stops the move.
- **The rules check:** before the move, the executor checks the slot against its rules as they stand then (`SchedulingRules.refuses`): the notice counted to the moment of the move, the grid and the working hours of its day. A late approval, or rules changed or removed since the proposal, refuses it for good (`outside_rules`), and its reply is never sent.
- **The reply:** it is sent as in §11.3, only after Calendar ingestion records the move. `completed_request` accepts a change for a request that named no date only when the event now starts within the period the email asked for. The same check refuses a confirming draft for a slot the business chose outside the period. The confirmation is sent at most once.

### 14.5 What a business must supply before Olo schedules for it

The owner states these, and nothing is assumed. Zero is a valid value but must be stated.

| Field | Mandatory | Meaning |
|---|---|---|
| `time_zone` | yes | The business's IANA zone: its week, its hours and "next week" are counted in it |
| `hours` | yes | Each open weekday's working spans (`mon` … `sun`, `[["HH:MM","HH:MM"], …]`); a day not listed is closed; a break is two spans |
| `min_notice_minutes` | yes | How long before a new slot it may be booked |
| `buffer_before_minutes`, `buffer_after_minutes` | yes | Time kept clear of other Calendar events before and after a moved appointment |
| `slot_step_minutes` | yes | The grid slots start on (e.g. 15, 30, 60; must divide the day) |
| `day_parts` | no | What `morning`, `afternoon`, `evening` mean for this business; by default 00:00–12:00, 12:00–17:00, 17:00–24:00, always cut to `hours` |

The executor must also have the `calendar` writer and `send_confirmations` (§11.5); the
accept release guard (the root-run deploy script, kept on the test host) keeps the block across
deploys, refuses it without `calendar`, and validates the configuration with the new build
before stopping anything. How rules should
later come from the owner's own words, without JSON, is in BUSINESS_CONTEXT.md.

### 14.6 Tests

Each was proven red on `93002646df` (the base) and passes now:
- `tests/olo/test_m4_scheduling_rules.py`: rules refused when missing or unsafe; periods across weeks, a Sunday, the year and the time zone; notice, buffers, conflicts, parts of the day (default and business-defined), no slot, DST.
- `tests/olo/test_m4_request_period.py`: the grammar, the live phrase and 20 constraints it must not ignore.
- `tests/olo/test_m4_sole_appointment.py`: one, zero and several eligible; date only; past, cancelled and recurring; another type; one awaiting an operator; a delivery never matched; a replay. The S1–S4 guard `test_ledger_hardening` L3 (a delivery change naming nothing is unresolved) passes unchanged.
- `tests/olo/test_m4_period_reschedule.py`, end to end over the real ledger, executor and the Calendar and Gmail fakes:
  - the live email recorded and routed to the agent; three unreadable periods routed to review;
  - the earliest slot; conflicts moving it later; no slot; missing rules;
  - a start time refused, and replies that confirm another time, date or an invitation refused;
  - one approval moving the event and confirming it once;
  - a conflict inside the buffer stopping the PATCH;
  - a slot the rules no longer allow at the move (notice passed, hours changed, rules removed) never moved to;
  - an acknowledgement while pending;
  - a business change confirmed only inside the period;
  - an ambiguous sender recording nothing.

### 14.7 A request that names no date (extraction version 8)

The first live acceptance (2026-12-09 01:02 UTC, `78618840af`) stopped at extraction. The
verified customer wrote "can I reschedule my appointment? Any day any time next week is
good." The live model answered correctly (a meeting `request_change`, the sentence quoted,
every date null) but scored it 0.60, and the 0.7 threshold rejected it; Olo recorded nothing
and the trigger sent the email to review. The prompt defined a commitment by its date and never
said a change request may name none. Version 8 says it: such a request is `request_change`
with null for every date and key the text does not state, a missing date is not doubt about
the request, and wording that only might mean a change is uncertain. The threshold, the
passage rule, source attribution and reject-not-guess are unchanged.

`tests/olo/test_dateless_request_extraction.py` runs the production extraction on the real
model (`-m live`, the S4 key file): four clear date-less requests (the live email among them),
two ambiguous and two unrelated emails. On version 7, three of the four clear requests are
rejected at 0.60; on version 8 all nine cases pass (two runs). The ambiguous and unrelated
emails are not extracted under either.

**Re-processing a rejected email.** A rejection is final for the worker; the operator's
controlled path is `hermes olo retry --rejected <signal>` (`olo.requeue`): one named signal,
once per extraction version, audited, nothing deleted. A re-queued email that then applies
is recorded as a new request, which the trigger would route to the agent (`request:` key); this
has not been exercised live. The 2026-12-09 01:02 email was left rejected (an open review
item): re-queuing it alongside the second live test would have made two requests for one
appointment. Future reliability work: exercise this path live, and let the operator see,
from the review item itself, that a newer extraction version could answer it.

## 15. The final M4 audit's fixes, 2026-12-09

Neon's final independent audit of `a4a81190da` found M4 genuine and complete for controlled test use. Its correctness findings are fixed as follows.

| Finding | Fix |
|---|---|
| **M1** a period slot search or proposal held the executor's one provider slot under an empty tag, which every `_busy` guard reads as free; its completion cleared any operation started meanwhile | Each holds it under its own tag (`slot:` / `period:` and the commitment), and an empty tag is refused. A completion frees the slot only if it still holds it. Searches, proposals and an operator's execute wait their turn (`writer_busy`), as for every other provider call |
| **M2** `window_search` read Calendar with `buffer_before` and `buffer_after` swapped | Calendar is read from `buffer_before` ahead of the first day to `buffer_after` past the last, the span `earliest_slot` keeps clear |
| **L1** a standalone reply confirming the business's own Calendar change checked only the days of a period, not its part of the day | Its proposal is refused unless the event starts in the part asked for, as the business defines it (`scheduling.day_parts`), or as usual when it has no rules (`olo.calendar_action.part_kept`). A reply recorded with its move is bound to the slot Olo chose inside the part |
| **L3** the buffers were re-checked at execution only through the proposal's `clear` span | A move is refused for good (`outside_rules`, propose again) when the business's buffers now are wider than its approved `clear` span. Narrower buffers keep it |

Tests: `tests/olo/test_m4_closure_fixes.py`, each case as Neon described it, failing on `a4a81190da`.

**Non-blocking follow-ups (recorded, not changed):**
- **L2:** the Hindsight health probe (`olo/hindsight_service.py`, `probe()`) counts a single connection reset as unhealthy. On WSL, the Windows relay resets a share of loopback connections while the ports stranded before `d95b282434`/`a4a81190da` stay held, about 3–4 checks an hour. The supervisor once restarted Hindsight for it. A restart of WSL or Windows clears the stranded ports. No WSL networking change is planned.
- **L4, viewer:** `olo activity` labels every `calendar_authoritative` signal "Olo's own reply to …", including an owner's manual reply or a customer's invitation.
- **L4, docs:** §14's status line still says period scheduling is not deployed and no executor has scheduling rules; the accept executor has them.
- **Tests:** the keep-alive fixtures of `test_google_transport.py` and `test_hindsight_service.py` connect the instant their server is bound. Under the same WSL relay that can fail as `ConnectionRefusedError` until the port is ready.
