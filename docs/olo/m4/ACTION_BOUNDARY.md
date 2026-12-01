# M4 action boundary: the operator-approved Gmail draft

**Status, 2026-12-01 (M4 batch 3):**
- The operator workflow (`hermes olo actions`) and the agent's proposal tool (`olo_propose_reply`) are implemented and verified offline. Verification used real OS identities, with the executor running as a systemd service on the WSL test host.
- No Gmail write exists. Olo holds no `gmail.compose` grant, the only draft writer is a local outbox in the executor's own directory, and nothing sends mail.
- **Not ready for Google writes.** Two integrity limits are open, both under the threat model "code execution as the business's OS user" (§5). The executor cannot verify the ledger itself, and the approval command runs as the business's user from a checkout every local user can rewrite.

## 1. Processes, identities and credentials (as traced on the WSL test host)

| Process | OS identity | Credentials it can open |
|---|---|---|
| Hermes business agent (CLI, TUI, gateway, ACP, cron agent jobs) | the business user (`olo_hs` in every M3 run) | everything the business user owns: `olo/olo.db`, `olo/credentials/google/*.json` (read-only Google grant), `businesses/<id>/.env` (Hindsight tenant key), the DeepSeek key file |
| Scheduled ingestion (`hermes cron`, `--no-agent` shims), Hindsight supervisor and its `hindsight-api`/pg0 children | the business user | the same |
| Operator CLI (`hermes olo ...`, including `hermes olo actions`) | the business user | the same; it reaches the executor only through its socket |
| Acceptance seeder (tests only) | root | `/root/.olo_seeder_token*.json` (write grants for the test accounts). Not part of Olo; never an executor credential. |
| **Executor**, a systemd service per business | its own system user, never root | `<root>/credentials/` (the future write credential), `<root>/state/exec.db`, `<root>/state/outbox/` |

Host facts that shape the design:
- `/mnt/c` (the Windows drive, including this checkout and `OloEvidence`) is a 9p mount with mode 777: every WSL user can read and write it. Probed 2026-12-01: `nobody` may write `olo/actions.py`.
- The executor therefore never runs code from the checkout. It runs from a root-owned copy with `python -I`.
- `olo.db` stays mode 0600 in a 0700 directory (`olo.store` enforces this on every connect). The executor cannot read it.

## 2. What the OS enforces

Provisioned by `olo.executor.install.provision` (root), per business:

| Path | Owner, mode | Business user |
|---|---|---|
| `<root>/code/olo/executor/` | root, 0755/0644 | read only; cannot modify the code the executor runs |
| `<root>/state/` (`exec.db`, `outbox/`) | executor, 0700 | no access |
| `<root>/credentials/` | executor, 0700 | no access |
| `<root>/executor.json` | root:executor, 0640 | cannot read it, so cannot start the executor |
| `<root>/run/executor.sock` | dir executor:business-group 0750 | may connect; no other user may |

The executor:
- refuses to start as root, as a business uid, or when its directories are not private to it;
- identifies each client by `SO_PEERCRED` (the uid the kernel supplies) and serves only the business's uid.

`install.systemd_unit` runs it with:
- `User=` set to the executor's user, and `Restart=on-failure`;
- `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict` and `ProtectHome=read-only`;
- write access only to `state/` and `run/`.

The unit was installed and exercised in the batch 3 tests (§7).

## 3. The operator's workflow (`hermes olo actions`)

| Command | What it does |
|---|---|
| `connect --socket PATH` | Records the business's executor in `<olo home>/executor.json` (0600). It refuses a socket whose directory belongs to the business's own user, and requires the executor to answer first. From then on the agent is offered `olo_propose_reply`. |
| `pending` | Lists open requests (proposed, approved or claimed) with recipient, commitment and subject. |
| `inspect ID` | Shows the complete request, as below. |
| `approve ID --operator NAME` | Shows the same as `inspect`, then refuses without asking for the passphrase if the request is not awaiting approval or the ledger changed. Then it asks for the passphrase, approves the hash of the displayed bytes, and runs the execution at once. |
| `reject ID --operator NAME --reason TEXT` | Authenticated rejection; final. |
| `execute ID` | Retries the execution of an approved request whose draft was not created, for example after the executor was down or the write failed. No passphrase: the approval already exists, and the executor rechecks everything. |
| `status ID` | Shows the state, the outcome and the executor's append-only history. |

`inspect` shows:
- the banner **CREATE GMAIL DRAFT — DO NOT SEND**;
- the request id and state, and the business;
- the customer's contact id;
- the commitment's key, type and id;
- the pending reschedule: who asked, from which date to which, and when;
- the ledger version (latest, and latest confirmed), and whether it is unchanged since the proposal;
- the recipient, the subject and the thread;
- the body, every line verbatim between bars;
- the action hash.

The action, its hash and its state come from the executor. The context and "unchanged since the proposal" come from the ledger, read now. Invisible or formatting characters (Unicode Cc/Cf/Co/Cn/Zl/Zp, such as a right-to-left override or a zero-width space) are shown escaped, with a warning.

**Passphrases.** They are read only from an interactive terminal (`getpass`): a pipe is refused, and there is no argument for one. They are sent only to the executor, which checks them against its own PBKDF2 verifier. Nothing records them: the tests search the journal, `exec.db`, the outbox and the business's Hermes home for the passphrase and find nothing.

**Outcomes.** The exit status is 0 when the command succeeded, 1 when it was refused, and 3 when the executor is unavailable. Each refusal prints a label naming its reason:

| Label | When |
|---|---|
| `STALE` | The ledger changed since the proposal (before approval), or since the approval (at execution; final). |
| `EXPIRED` | The approval expired before the draft was created. Final. |
| `SUPERSEDED` | A newer proposal for the same commitment replaced this one before approval. |
| `REJECTED` | The operator rejected it. |
| `EXECUTED` | It was already executed. `execute` reports "Already executed" and writes nothing. |
| `DENIED` | Wrong passphrase, unknown or revoked operator, or locked out (5 failures in 15 minutes). |
| `NOT APPROVED` | Execution was asked for a request that is not approved. |
| `WRITE FAILED` | The draft could not be written. The approval stands and `execute` can retry until it expires. |
| `EXECUTOR UNAVAILABLE` | The executor is not running or unreachable. The command decided and wrote nothing. After an approval, the message says the draft is not created yet and how to retry. |

## 4. The draft lifecycle

| Step | Who | What is checked, by whom |
|---|---|---|
| **Propose** | the agent's `olo_propose_reply`, or any process of the business's user | The business side (`olo.draft_action.draft_proposal`, on a read-only ledger connection) checks the ledger precondition: a pending **customer** reschedule, and exactly one undisputed, unrevoked email address. The recipient, customer, ledger fingerprint and Gmail thread (only when the ledger holds a Gmail thread id) come from the ledger. The agent chooses only the commitment and the text. The executor validates the shape, assigns `request_id` (the idempotency key), hashes the complete action and records it `proposed`. Any earlier *proposed* request for the same commitment becomes `superseded`. Proposing authorizes nothing. |
| **Approve** | the operator | The executor verifies the passphrase against **its own** verifier, enrolled by the executor's identity. The approval must name the exact action hash, and the request must be `proposed`; the approval expires after `approval_ttl_seconds` (default 900). |
| **Reject** | the operator | Authenticated like an approval. Allowed from `proposed` or `approved`; final, with the reason recorded. |
| **Execute** | the business side, giving the ledger fingerprint read **now** | The executor refuses unless the request is `approved` or `claimed`, the approval is unexpired and the fingerprint equals the approved one. Expiry and a stale fingerprint are final (`refused`). The claim is committed before the write. The draft is written under the idempotency key with `sent: false`. A write failure is recorded (`write_failed`) and leaves the request `claimed`, so it can be retried. |
| **Duplicate / retry** | anyone | `executed` returns the recorded draft id and writes nothing. A request left `claimed` is completed by the next execute, adopting a draft already written under its key. |
| **Audit** | executor | Append-only `events` table: proposed, superseded, approval_denied, approved, rejected, claimed, write_failed, executed, duplicate_execute, refused, peer_refused, cross_business_refused, request_refused. |

`refused`, `rejected`, `superseded` and `executed` are final, so an approval never applies to another revision, another recipient or a later ledger state.

## 5. Ledger integrity: what the design withstands

**Can the executor verify the ledger itself? No.**
- The ledger (`olo.db`) belongs to the business's user, and the executor cannot read it.
- Reading it would not help: the business's user can write it. Every ledger event in the tests is written by the business's user with no operator or executor involved.
- At execution, the executor compares the fingerprint the business side sends with the approved one. The approved fingerprint is in the action itself, and every `status` reply returns it.

| Threat | Can it get a draft created that the operator did not approve exactly? | Can it get an approved draft executed against fabricated or stale state? | Shown by |
|---|---|---|---|
| **T1. The business agent, prompt-injected** (for example by a customer's email), with the restricted surface: `olo_customer_context` and `olo_propose_reply` | No. It can only propose. Recipient, customer and fingerprint come from the ledger; the operator sees every byte. | No. It has no ledger write and no route to the socket or the files: its two tools open olo.db read-only, and every other tool is refused by the agent loop's name check. | `test_business_agent_profile.py` (surface, bypass attempts); `test_operator_actions.py` and its siblings (the agent offered exactly the two tools, proposing through the real loop) |
| **T2. Code execution as the business's OS user** (a Hermes compromise, a malicious plugin, the hook fail-open in an unrestricted profile, or any local user rewriting the 777 checkout) | **Yes, through the operator.** The `hermes olo actions` code the operator types into runs as this user from the writable checkout. Altered, it can show one draft and send the approval hash of another, or record the passphrase for later. The executor still requires an operator passphrase and an exact hash. | **Yes.** It can write the ledger the operator is shown: a fabricated pending reschedule, customer or address. It can also send the approved fingerprint after the ledger moved. | `test_reproduction_a_business_process_can_present_a_stale_ledger_as_current` (the draft is created after the ledger moved, still exactly as approved); the 777 probe in §1 |
| **T3. Another local, unprivileged user** | Not through the socket: the kernel and `SO_PEERCRED` refuse it. On this host it can rewrite the checkout, which makes it T2. | Same as T2 on this host. | `test_executor_isolation.py` (other business, root as peer); the 777 probe |
| **T4. The executor's user** | It holds the credential: out of scope; it is the trusted side. | — | — |

T2 is a **blocker before Google writes are enabled**. Every draft created would still be one an operator approved, but under T2 the operator can be misled about what the draft answers and, through the altered command, about which draft is approved.

What closes it, in order:
1. **An approval surface outside the business's identity.** `approve` and `reject` should run from the executor's root-owned code copy under a non-business identity: the executor's user via `runuser`, or the operator's own account through a second, operator-only socket. They would read the action from `exec.db` and the passphrase from the operator's terminal. The business's user could then neither alter what is displayed nor see the passphrase.
2. **Business code that is not world-writable.** Install Hermes and Olo for the business's user from a root-owned location, not `/mnt/c`.
3. **A ledger the agent's process cannot write.** Ingestion would run under its own uid and own `olo.db`, with the agent, the CLI and the executor reading it. The executor could then compute the fingerprint itself. This is the broader filesystem isolation this batch did not attempt.

## 6. Installation and operations

1. Create the executor user: `useradd --system --user-group --no-create-home --shell /usr/sbin/nologin olo-exec-<business>`.
2. As root, run `install.provision(...)`. Use a root under `/var/lib`, not the system's temporary directory, because the unit's `PrivateTmp` would hide it.
3. Write `install.systemd_unit(...)` to `/etc/systemd/system/`, then run `systemctl enable --now`.
4. Enrol the operator as the executor user: `runuser -u olo-exec-<business> -- <launch_argv> enroll <config> <operator>`, with the passphrase on stdin.
5. As the business's user, run `hermes olo actions connect --socket <root>/run/executor.sock`.

Shown in `test_operator_service.py`, on the WSL host, with a non-secret placeholder credential:
- **Credentials:** the service's process runs as the executor's uid. The business user gets `PermissionError` on the credential, the store, the outbox and the configuration.
- **Finding proposals:** `pending` lists open requests from the executor's store, so they survive restarts of the executor and of the business side.
- **No automatic approval:** nothing is approved without an approval request carrying an enrolled operator's passphrase, and `approve` will not read one from a pipe.
- **Restart:** a `SIGKILL` of the service's main process is restarted by systemd (`NRestarts` increments), with the pending request intact. A request left claimed by a failed write survives a kill and completes once on retry.
- **Status:** `status` shows the history, including `write_failed`; `journalctl -u <unit>` shows the serving line. A stopped executor is reported as `EXECUTOR UNAVAILABLE` (exit 3).

## 7. Verification (offline, WSL, real OS identities)

**Batch 2, `tests/olo/test_executor_isolation.py`:** two businesses and two executors, every step under its own uid via `setpriv`. It covers:
- secrets unreachable;
- enrolment and start refused to the business user;
- unapproved, wrong-passphrase and forged-hash approvals refused;
- one draft written exactly as approved, with duplicates, replays, stale fingerprints and expiry refused;
- cross-business refusals;
- seven hostile request shapes;
- interruptions (constructed in the store);
- a `SIGKILL`ed executor resuming.

**Batch 3, `tests/olo/test_operator_actions.py`, `test_operator_decisions.py`, `test_operator_service.py`** (shared rig: `tests/olo/operator_rig.py`; each file builds its own): one business user, one executor user, and the executor as a systemd service from the generated unit (installed under `/run/systemd/system`, removed afterwards). Every business-side step runs as the business's uid:
- the agent is the real `AIAgent` on a scripted loopback model;
- the operator uses the real `hermes` executable on a pseudo-terminal.

| Brief step | Shown |
|---|---|
| 1–2. Pending reschedule; the agent proposes | ORD-2 has a pending customer reschedule. The agent is offered exactly `olo_customer_context` and `olo_propose_reply`, reads the customer and proposes. The proposal carries the ledger's recipient. |
| 3. The operator inspects | Banner, business, customer, commitment, reschedule, ledger version and "unchanged", recipient, subject, every body line verbatim, and an action hash equal to the executor's stored hash. |
| 4–5. Approved through the CLI; one draft | Passphrase typed at the prompt, then "Draft created (not sent)". Exactly one outbox file, field for field the stored action, `sent: false`. |
| 6. Repeated approval and execution | `approve` again: `EXECUTED`, refused before any passphrase prompt. `execute` again: "Already executed". A replayed raw approval: `not_awaiting_approval`. Still one file. |
| 7. Ledger changed before approval | `inspect` shows "CHANGED since the proposal"; `approve` is `STALE` without a prompt. Approved by hand over the socket, the CLI's `execute` is `STALE` (final), then `NOT APPROVED`. Nothing written. |
| 8. Content or recipient changed after inspection | A revision supersedes the inspected request, and approving that request is `SUPERSEDED`. An approval carrying the inspected hash is refused as `different_action` on the revision. A proposal to another recipient is its own request: `NOT APPROVED` until approved, and it supersedes the revision. Nothing written. |
| 9. Rejection | A wrong passphrase is `DENIED`. Rejected with a reason, the request is gone from `pending`. `approve` is `REJECTED`, refused before any prompt. A raw approval with the right passphrase is refused (state rejected), and `execute` is `NOT APPROVED`. Nothing written. |
| 10. Executor killed while pending, and while claimed | Covered by the Restart bullet in §6. After a failed write, the approval reports `WRITE FAILED`; history shows claimed, write_failed and executed. Stopped: `EXECUTOR UNAVAILABLE`, exit 3. |
| Passphrase handling | Piped stdin refused; `--passphrase` is not an argument; the passphrase is absent from the journal, `exec.db`, the outbox and the Hermes home. |
| Integrity limit (§5) | `test_operator_service.py::test_reproduction_a_business_process_can_present_a_stale_ledger_as_current`: approval, ledger moved by the business user, raw execute with the approved fingerprint. The draft is created, still exactly as approved. |

**Batch 3, any Linux uid (`tests/olo/test_actions_cli.py`, `tests/olo/test_draft_action.py`)**, run as functional tests. They are not isolation evidence. They cover:
- an expired approval reported as `EXPIRED` and then final;
- invisible characters escaped with a warning;
- an approval computed over altered bytes refused (`different_action`);
- an executor under the business's own uid not connected (`same_identity`);
- the rejection reason limited to one bounded line;
- revoked addresses excluded;
- a reply going into the customer's thread only when the ledger holds a Gmail thread id.

## 8. Before requesting `gmail.compose`

1. **Close T2 (§5):** move the approval surface out of the business identity (step 1), and install business code outside the world-writable checkout (step 2). Separating the ledger owner (step 3) is needed before any action beyond drafts.
2. **A Gmail draft writer** behind the `LocalOutbox` interface: `find` by idempotency key (stored on the draft and looked up with `drafts.list`), then `create` once, with `write_failed` on API errors. Test it against a recorded-shape fake first.
3. **A separate OAuth grant for the executor only**, stored under `<root>/credentials/`. Not the seeder's token, and not the `gmail.readonly` file. This needs a Google consent with `gmail.compose`, which is a separate approval.
4. **Installation on the operator's host**, as in §6, with `/etc/systemd/system`.

Step 2 can be built and tested offline now. Steps 3 and 4 and any live write wait for step 1.
