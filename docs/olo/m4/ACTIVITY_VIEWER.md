# Watching Olo: `olo activity`, and the WSL port leak

## 1. The activity viewer

From ordinary Windows PowerShell on the accept host:

```powershell
wsl -d Ubuntu-22.04 -- olo activity --follow
```

It prints the last 6 hours (`--since 30m`, `--since 2d`), the current state of the
pipeline, then every new record as it is written (polled every 3 s). Ctrl+C stops it. Without
`--follow` it prints the history and exits.

`olo` is `/usr/local/bin/olo`, root-owned and written by
`olo.executor.install.install_activity_command`. It runs only `olo.activity` from the owner
install (`/opt/olo/owner/bin/python3 -m olo.activity --root /var/lib/olo/accept`) and takes no
other subcommand. It runs as WSL's default user (root on this host), because the ledger,
executor and agent databases are readable only by their owners and root. The viewer never
needs another identity, and production permissions are unchanged.

### What it shows

Every line is a record Olo already wrote, with its time in the host's zone and the record it
came from (`<exec#123>` is row 123 of the executor's `events`).

| Lane | Lines | Read from |
|---|---|---|
| GMAIL | ingestion runs that stored something, failed or recovered; each customer email Olo read and what it made of it (request recorded, no request, rejected for review, Olo's own reply); sends and send failures | ledger `audit_events`, `signal_resolution`; executor `events` |
| CALENDAR | Calendar sync; the agent's availability search; the executor's chosen and re-checked slot; real moves | ledger `audit_events`; agent tool results; executor `events` |
| LEDGER | every commitment version: customer requests (never confirmed) and confirmations in force. **The authoritative record.** | ledger `commitment_versions` |
| AGENT | a turn starting on its own and how it ended (requests, tools, tokens); the customer context it read | `agent_trigger.db`; agent `state.db` messages |
| HINDSIGHT | recall the context call actually made, or that it was not consulted; memory updates; the bank checked against the ledger; service starts, restarts, crashloops and health changes. **Derived, never authoritative.** | the context call's `memory.status`; ledger `hindsight_*` |
| EXECUTOR / OPERATOR | proposals (a move together with its confirmation reply), approvals, rejections, claims, dispatches, reconciliation | executor `events`, `requests` |

Hindsight is named only where a record shows it. `olo_customer_context` returns
`memory.status`. The viewer prints its value only: `ok` (recall ran, with the count in each
ledger-checked group), `unavailable: …` (recall failed; the agent had the ledger only) or
`not_configured` (not consulted).

After 10 minutes with no new records it prints one line from the pipeline's own health records:
when Gmail and Calendar were last checked and Hindsight's supervised state.

### What it never does

- **Writes nothing.** Each database is opened `mode=ro` with `query_only`, afresh on each
  poll. A WAL database whose `-wal`/`-shm` files are absent is opened `immutable`, because an
  ordinary read-only open would create those files in the owner's directory. It keeps no
  state on disk and runs no service.
- **Shows no personal content.** It reads only identifiers, states, counts, times and Olo's
  own short reasons. Subjects, bodies, names, recipients, memory texts and customers' words
  are never read into a line. Every line still masks addresses and token-like values and
  strips control characters.
- **Survives database trouble.** A database that is missing, locked or unreadable is
  reported once and picked up again when it returns.

### Limits

- **Gaps in what is recorded.**
  - An ingestion run that found nothing new prints nothing; the quiet line shows the checks.
  - The agent's reasoning and its model calls are not shown, only the tool results Olo
    records.
  - Calendar moves show as the executor's record of Google's answer. The confirmation in
    force is the later LEDGER line.
- **Changes the viewer cannot see.**
  - Hindsight's own access log is not kept, so only the recall a context call recorded is
    shown.
  - A Hindsight health change is seen when the supervisor records it (every minute).
  - A health failure that is fixed within one poll interval may not show.
- **Restarts.** If WSL itself restarts, the PowerShell command ends; run it again (the
  history covers the gap).
- **Where it runs.** It reads one deployment root (`/var/lib/olo/accept` here).

## 2. The WSL port leak and the Hindsight probe (2026-12-09)

**Cause.** WSL 2.7.10 here runs in virtioproxy mode, which relays every loopback TCP
connection inside WSL through a Windows process (`dllhost.exe` hosting `wsldevicehost.dll`),
from a Windows dynamic port. When the Linux server closes the relayed connection first, that
Windows port stays Bound for good.

**Who leaked.** The Hindsight supervisor's probe used a new connection for each of its three
requests a minute, and Hindsight closed each one. Over three minutes this was exactly the 9
connections and 9 held ports observed. The probe was the only steady source. That fills the
16,384 dynamic ports in about 3.8 days. After that:

- Windows connections fail with WSAEADDRINUSE.
- WSL's calls to Google fail (refused or unreachable).
- The probe fails, and the supervisor's restarts crashloop.

**Mitigation, in `olo.hindsight_service.probe`.** The probe now sends its three requests over
one HTTP/1.1 connection and closes that connection itself. Its checks and outcomes are
unchanged: health, unauthenticated 401, authenticated 200/404, misconfigured and down.

**Measured on the host, before deployment:**

| Pattern | Requests | Windows Bound ports |
|---|---|---|
| Old pattern | 15 | +15 |
| One kept-alive connection closed by the client | 90 | +0 |
| The new `probe()` against the live server | 30 passes, all `healthy` | +0 |

**The Hindsight client, in `olo.m3.hindsight.client`.** Agent recall, projection and the
memory list/stats calls opened one connection per request with urllib, which sends
`Connection: close`, so Hindsight closed each one. That was about seven held ports per Gmail
ingestion run, in bursts. Each request is now one HTTP/1.1 connection that the client closes
once it has read the answer. Retries, deadlines, error classification and the tenant key are
unchanged, and no redirect is followed (C2). Measured against the live server, 90 read-only
requests each:

| Client | Windows Bound ports | Connection resets | Failed calls |
|---|---|---|---|
| Old (urllib) | +81 | 9 | 1 |
| New, three runs | +9, -4, -3 | 6, 4, 3 | 0 |

The resets come from the relay reusing ports under rapid churn, with either client. A
retried SYN succeeds 10 ms later.

**The Google HTTP client, in `olo.google.transport`.** Gmail and Calendar ingestion reads,
the owner's token refresh, and the connect flow's profile and revoke calls went through urllib,
so Google closed each connection: about 8 stranded ports per ingestion run. They now share
`olo.google.transport.fetch`: one HTTP/1.1 connection per request, closed by Olo. TLS
verification, redirects (followed by urllib's rules, never carrying credentials to another
origin), error mapping and timeouts are unchanged. The executor's Gmail/Calendar writers and
its token renewal already used `http.client` and closed their connections themselves.
Measured against Google with the same 30 read-only calls and one token refresh:

| Client | Connections | Closed first by | Windows Bound ports |
|---|---|---|---|
| urllib (before) | 31 | Google, all 31 | +31 |
| `fetch` (after) | 31 | Olo, all 31 | +0 |

**Watching it.** Count held ports from Windows with:

```powershell
Get-NetTCPConnection -State Bound | Group-Object OwningProcess | Sort-Object Count -Descending | Select-Object -First 3 Count, Name
```

A restart of WSL or Windows releases them. Changing the WSL networking mode or reporting the
relay's behaviour upstream are separate decisions.
