# M4 action boundary: the operator-approved Gmail draft

**Status, 2026-12-01 (M4 batch 2):**
- The executor boundary is implemented and verified offline under real OS identities.
- No Gmail write exists. Olo holds no `gmail.compose` grant, and the only draft writer is a local outbox in the executor's own directory.
- No action tool is exposed to the business agent, and nothing sends mail.

## 1. Processes, identities and credentials (as traced on the WSL test host)

| Process | OS identity | Credentials it can open |
|---|---|---|
| Hermes business agent (CLI, TUI, gateway, ACP, cron agent jobs) | the business user (`olo_hs` in every M3 run) | everything the business user owns: `olo/olo.db`, `olo/credentials/google/*.json` (read-only Google grant), `businesses/<id>/.env` (Hindsight tenant key), the DeepSeek key file |
| Scheduled ingestion (`hermes cron`, `--no-agent` shims), Hindsight supervisor and its `hindsight-api`/pg0 children | the business user | the same |
| Operator CLI (`hermes olo ...`) | the business user | the same |
| Acceptance seeder (tests only) | root | `/root/.olo_seeder_token*.json` (write grants for the test accounts). Not part of Olo; never an executor credential. |
| **Executor** (new) | its own system user per business, never root | `<root>/credentials/` (the future write credential), `<root>/state/exec.db`, `<root>/state/outbox/` |

Before this batch, everything that held a credential ran as one OS user. Batch 1 removed the agent's *tool* routes to those files. It did not change the OS identity, and it did not need to for read-only work.

Host facts that shape the design:
- `/mnt/c` (the Windows drive, including this checkout and `OloEvidence`) is mounted mode 777: every WSL user can read and write it. The executor therefore never runs code from the checkout. It runs from a root-owned copy with `python -I`.
- `olo.db` stays mode 0600 in a 0700 directory (`olo.store` enforces this on every connect), so the executor does not read it.

## 2. What the OS enforces

Provisioned by `olo.executor.install.provision` (root), per business:

| Path | Owner, mode | Business user |
|---|---|---|
| `<root>/code/olo/executor/` | root, 0755/0644 | read only; cannot modify the code the executor runs |
| `<root>/state/` (`exec.db`, `outbox/`) | executor, 0700 | no access |
| `<root>/credentials/` | executor, 0700 | no access |
| `<root>/executor.json` | root:executor, 0640 | cannot read it, so cannot start the executor |
| `<root>/run/executor.sock` | dir executor:business-group 0750 | may connect; no other user may |

The executor refuses to start as root or as a business uid, or when its directories are not private to it. It identifies each client by `SO_PEERCRED` (kernel-supplied uid) and serves only the business's uid. `systemd_unit` gives the same command to systemd with `Restart=on-failure`, `NoNewPrivileges`, `ProtectSystem=strict` and write access only to `state/` and `run/`. That unit was generated but not installed or exercised in the tests.

## 3. The draft lifecycle

| Step | Who | What is checked, by whom |
|---|---|---|
| **Propose** | business side (`olo.draft_action.draft_proposal`, run as the business user) | The ledger precondition: the commitment has a pending **customer** reschedule (`reschedule_pending`, or a customer `request_change` newer than the last confirmed version). The customer has exactly one undisputed email address. The business is the profile's bound business. The request carries `business_id`, `contact_id`, `commitment_id`, `basis` (SHA-256 of the commitment's latest version number and its whole current state), recipient, subject, body and thread id. The executor validates the shape, assigns `request_id` (the idempotency key), hashes the complete action and records it `proposed`. Proposing authorizes nothing. |
| **Approve** | the operator, with a passphrase | The executor verifies the passphrase against **its own** verifier (PBKDF2-SHA256, 600,000 iterations), enrolled by the executor's identity. There are no verifiers in `olo.db`. It locks out after 5 failures in 15 minutes. The approval must name the exact action hash. One approval per request; it is refused if the request is not `proposed`. The approval records the operator and expires after `approval_ttl_seconds` (default 900). |
| **Execute** | business side, giving the basis read **now** | The executor refuses unless the request is `approved` or `claimed`, the approval is unexpired, the given basis equals the approved one, and a writer is configured. Expiry and stale basis are final (`refused`). The claim is committed before the write. The draft is written under the idempotency key with `sent: false`, then the request is `executed` with the draft id. |
| **Duplicate / retry** | anyone | `executed` returns the recorded draft id and writes nothing. |
| **Interrupted** | next execute | A request left `claimed` is completed. The outbox is searched for its key first, and a draft found there is **adopted**, not written again. |
| **Audit** | executor | Append-only `events` table (UPDATE and DELETE abort): proposed, approval_denied, approved, claimed, executed, duplicate_execute, refused, peer_refused, cross_business_refused, request_refused. Each event records the actor and peer uid. `status` returns the request and its history. |

**What the executor cannot check itself.** The ledger is the business user's. A business user with code execution could change `olo.db`, or report a stale basis as current. It cannot create a draft the operator did not approve, change its recipient or text, use an approval twice or after expiry, or enrol an operator. Separating the agent's OS identity from the ledger owner's would close the stale-basis gap. That is not done: the agent, ingestion and operator CLI still share the business user.

## 4. Verification (offline, WSL, real OS identities: `tests/olo/test_executor_isolation.py`)

The module creates two business users and two executor users, provisions both executors as root, and switches identity with `setpriv` for every step. It needs root and is skipped elsewhere.

| Scenario | Shown |
|---|---|
| Business user reads the credential, `exec.db`, outbox, configuration; writes the executor's code copy | `PermissionError` for each; Hermes's own `read_file`, run as the business user, returns no content |
| Business user enrols an operator | refused (cannot open the store); only the enrolled operator exists |
| Executor started as root or as the business user | refuses to serve |
| Execute before approval; wrong passphrase; approval naming another hash | refused, recorded |
| Approved, executed | one draft, field-for-field the approved action, `sent: false`; a second execute writes nothing; a replayed approval is refused; events are append-only |
| Ledger changed after approval (business confirms the change) | refused as stale, final; nothing written |
| Approval expired | refused, final |
| Other business's socket; request naming another business; other business's operator; root as peer | refused by the kernel (socket directory), the business check, the verifier and `SO_PEERCRED` |
| Unknown op, extra `path` key, NUL in body, two recipients, header injection in subject, path as request id, oversized frame | refused; no request created |
| Interrupted after claim, before or after the write | completed once; an existing draft is adopted, not rewritten. The interruption is constructed in the store, not produced by killing the process mid-write. |
| Executor killed (`SIGKILL`) | the client gets "unavailable" and nothing is written; after restart the approved request executes from the store |

## 5. Before requesting `gmail.compose`

1. **A Gmail draft writer** behind the `LocalOutbox` interface. `find` by idempotency key: a custom header or `X-Olo-Request` on the draft, looked up with `drafts.list`, then `create` once. It must be tested against a recorded-shape fake first.
2. **A separate OAuth grant for the executor only**, stored under `<root>/credentials/`. It must not be the seeder's token, and not `gmail.readonly`'s file. This needs a Google consent with `gmail.compose`, which is a separate approval.
3. **Installation on the operator's host:** create the executor user, run `provision`, install and enable the systemd unit, and enrol the operator as the executor user. Then a live check that systemd restarts it.
4. **An operator approval surface:** a `hermes olo` command that shows the complete action (recipient, text, basis, commitment) and prompts for the passphrase. Not built; tests talk to the socket directly.
5. **Optionally**, before any action beyond drafts: run the agent under its own OS identity, apart from the ledger owner (§3).

Nothing in steps 1–4 has started.
