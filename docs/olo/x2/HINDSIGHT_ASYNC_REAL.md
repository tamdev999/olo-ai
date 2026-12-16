# X2 Stage 1: asynchronous-operation safety against real Hindsight

**Result: all 20 checks PASS; assumptions 1 and 3 ESTABLISHED (assumption 1 for this deployment shape); assumption 2 REFUTED for a retain's 'failed', which Olo therefore settles only on restart evidence.** Fable's seven scenarios, the delayed mental-model and consolidation operations, and Fable's three server assumptions, against a disposable Hindsight 1.2.1 with a delayed stub model. One further issue is **demonstrated** and left for decision (D below).

**Run identity:**

- **Candidate:** `d56b4a31a3a313fa23633aaf85021d5487afe895`. The code ran from a `git archive` of that commit, not from the working tree.
- **Command:** `OLO_CANDIDATE=d56b4a31a3a313fa23633aaf85021d5487afe895 bash scripts/olo/x2/hindsight_isolation_run.sh async OUT.json`, as root in the WSL distro.
- **Date:** 2026-12-15 (UTC). No model spend: the model is a loopback stub.

## Environment

| | |
|---|---|
| Hindsight | `hindsight-api-slim` 1.2.1, venv `/root/olo_m3_hindsight_venv` (the deployed build used by X1 and the X2 isolation verification) |
| Stack | X1's `scripts/olo/x1/hindsight_probe_stack.sh up --stub-llm`, from the candidate archive: a disposable PostgreSQL 14 role and database on `::1`, the deployed configuration template and overrides (auto-consolidation off, two concurrent extraction calls, one reflect call) |
| Server | The stack's own server is replaced, with its environment, by one Olo's supervisor (`olo.hindsight_service.start`, `supervise_once`) starts, crashes and restarts, so each restart leaves the supervisor's real records; `hindsight-api --host ::1 --port 18931` |
| Model | `scripts/olo/x2/hindsight_delay_stub.py`: X1's loopback stub model with held requests. The probe holds the next extraction, consolidation or reflect call and releases it when it chooses. Mechanism only, not model behaviour; no model key, no spend |
| Olo paths | `run_projection_stage` (counterparty and business roles) over a desired set the probe states, through the real `HindsightClient`; Olo's outbox and operation records; `olo.health.assess`; Olo's supervisor; a second Python process for the Olo restart |
| Banks | `x2acp` (Olo's counterparty bank), `x2abiz` (Olo's business bank), `x2araw` (direct server calls only, for the server's own behaviour) |
| Data | Synthetic one-line documents; no people, no addresses |
| Teardown | Server, stubs, database, role and work directory removed; no probe processes left |
| Production | Untouched. The production Hindsight process on this host was neither read nor signalled; every process the probe stopped was one it or the stack started, by its recorded PID |

**Harness:**

- [`scripts/olo/x2/hindsight_async_probe.py`](../../../scripts/olo/x2/hindsight_async_probe.py): the probe;
- [`scripts/olo/x2/hindsight_delay_stub.py`](../../../scripts/olo/x2/hindsight_delay_stub.py): the delayed stub model;
- [`scripts/olo/x2/hindsight_isolation_run.sh`](../../../scripts/olo/x2/hindsight_isolation_run.sh) `async`: the wrapper.

**Evidence:** [`hindsight_async_stub.json`](hindsight_async_stub.json), every check with what was observed, the supervisor's events and the stub's request counts.

## Results

Each check records what was observed (the JSON); a check is PASS or FAIL, an assumption ESTABLISHED, REFUTED or NOT ESTABLISHED, and D is reported as demonstrated or not — never a pass by default.

### Fable's seven scenarios

| # | Scenario | Result | Observed |
|---|---|---|---|
| 1 | Cancel a retain mid-extraction | PASS | The extraction call held; Olo's timeout cancelled the parent and its child. After release the document's facts appeared, after the acknowledgment; both rows stayed `cancelled` |
| 1b | Cancel only the parent (the id Olo supplies), directly | PASS | The child completed and wrote; the parent stayed `cancelled`. So Olo cancels the children too |
| 2 | Change the rendering with a cancelled retain outstanding | PASS | Olo neither deleted nor retained (`replace_waiting` 1, server fact ids unchanged, no new retain); not confirmed, so recall admits nothing of it; health named the document and the restart that releases it |
| 3 | Restart Hindsight (Olo's supervisor: SIGKILL, then its pass restarts the server) | PASS | The retain Olo cancelled mid-extraction never ran again (child `cancelled`, no extraction after the restart, no facts). One Olo did not cancel ran again and Olo confirmed it. One whose parent alone was cancelled ran again (3c). Olo then replaced the waiting document: deleted, confirmed absent, retained with one extraction and no surviving fact id |
| 4 | Lose a retain reply | PASS | Sent, reply lost: tracked as submitted, polled to completed, confirmed. Never received: still submitted after its own run (`not_found`); settled lost in the next run and retried |
| 5 | Budget stop with a retain in flight | PASS | Neither parent nor child cancelled; it completed and was confirmed; the second document was not submitted |
| 6 | Retire a document with a cancelled retain outstanding | PASS | Counterparty bank: deleted at once, held open; the late write landed and the next run waited; after the restart, deleted again, confirmed absent, final. Business bank (its documents are stored as chunks, with no model call to hold, so the retain was cancelled while queued behind eight held retains): held open, refresh owed and not requested; after the restart, final, the refresh requested and settled |
| 7 | Restart Olo while documents are waiting | PASS | A second Python process reading olo.db found the document waiting; the next stage still waited |

### Delayed mental-model and consolidation operations

| Check | Result | Observed |
|---|---|---|
| M1 | PASS | Directly on the server: a refresh held at its final model call was cancelled; a newer refresh then ran and wrote content including a new fact; the cancelled refresh, released, finished last and overwrote it without that fact |
| M2 | PASS | Olo's own refresh, cancelled on timeout while held, still wrote after the acknowledgment; Olo requested no other while it was unsettled |
| M3 | PASS | After a restart Olo requested the owed refresh and it settled |
| C1 | PASS | A consolidation Olo triggered, cancelled on timeout while held, wrote its observation after the acknowledgment; with new memories pending, Olo triggered no other |
| C2 | PASS | After the restart Olo triggered the next consolidation |

### D: deletion while a consolidation over its facts is in flight — demonstrated

Two documents were confirmed and their facts held in one consolidation's model call. The stub was set to write, for each fact, an observation stating every fact of the request, as a model may. One document was then replaced with changed text (Olo deleted it and retained it anew). Released, the consolidation kept, for the surviving document's fact, the observation stating the replaced wording ("10 April"), citing only that surviving fact. Every cited document is confirmed, so Olo's recall would admit it. This is not specific to cancellation: any consolidation in flight at a deletion can do it, and a cancelled one extends the window until a restart. Section 5 does not cover it; see the report's open items.

### Fable's three server assumptions

| Assumption | Status | Evidence |
|---|---|---|
| 1. One supervised writer, and restart evidence that proves the earlier worker stopped | **ESTABLISHED** for this deployment shape | The server is one `hindsight-api` process with its worker in-process (default; `HINDSIGHT_API_WORKERS` unset), no child process, the only listener on its port. The database had 10 connections while it ran and none once Olo's supervisor stopped it. A supervised restart: the earlier process gone, a different one healthy. Olo's evidence (`olo.hindsight_service.restart_evidence`) was false before the restart and true after it for the cancellation's time. Not established by anything Olo reads: Hindsight names its worker by the host name, so a second Hindsight process on the same host or database (`--workers N`, a separate `hindsight-worker`, a server Olo did not start) would defeat it. The deployment must run one supervised `hindsight-api`; a server Olo did not start (`adopted`) is never evidence |
| 2. A worker's terminal status means the operation writes nothing more | **REFUTED for a retain's 'failed'** (source); holds for 'completed' | 'completed' is written after the handler returns, every write done; a completed document's facts were unchanged five seconds later. A retain's 'failed' follows cancelling its unfinished sub-batches and waiting at most 30 seconds for them; one that outlives the wait is only logged. Olo fails closed: a retain the worker reported failed is settled only by restart evidence, like a cancelled one |
| 3. An operation the server does not know on a later poll was never accepted | **ESTABLISHED**, with the source's condition | An unknown id answers `not_found`. A request whose reply was lost was found and completed (4a). One that never arrived answered `not_found` and was settled lost only in a later run (4b). In the source, an operation's rows commit in the request's transaction before the reply. A request dropped by its client is dropped only while still queued for admission, and terminal rows are pruned only when operation retention is configured: off by default and in Olo's template |

## Open items, for decision

- **D, a deletion while a consolidation over its facts is in flight** (demonstrated above). Holding a document's deletion (replacement or retirement) while a consolidation of its bank is unsettled would close it. Replacements and retirements would then wait on consolidations, and on a restart for a consolidation a budget stop cancelled. That is a rule section 5 does not state, so it was not invented here.
- **Restart dependence.** What waits for evidence from a restart:
  - a retain cancelled on timeout, or reported failed;
  - a consolidation or refresh cancelled at a budget stop.

  Olo restarts nothing itself (the owner's choice, in Fable's decision). A server Olo's supervisor does not run never yields that evidence.
- **Cancelling a refresh in progress stops nothing** (it has no checkpoint): at a budget stop it only makes that refresh unsettled. Whether to keep cancelling refreshes there is Fable's.
- **An intermittent cancellation miss** in two earlier runs, not reproduced since:
  - in iteration 4 (check 6a), and in the first pinned run, of `1a518f23da` (check 3a), Olo's first timeout cancellation did not reach a held retain;
  - Olo kept the retain tracked as in flight, so nothing was deleted, replaced or retained beside it, and it settled normally when it completed;
  - the cause was not captured: those runs did not log cancellation requests.

  The probe now logs every cancellation request with its outcome: in the evidence run all 14 succeeded. It also stages again until Olo records the cancellation, as the scheduler's next run would; every cancellation took one run.

## Provenance and harness iterations

Five iteration runs against copies of the working tree preceded the evidence. Each fixed the probe, not the product:

- a path type in check 7;
- the probe's own budget bucket persisting into later scenarios;
- the business strategy making no model call to hold;
- the deployed template's limit of two concurrent extraction calls (holds that never engaged);
- a stale connection after check 7;
- checks that sampled too early or expected the wrong label.

The first pinned run, of `1a518f23da`, passed every check but 3a (above). The evidence is the run of `d56b4a31a3`: that commit's code is `1a518f23da`'s, plus the probe's cancellation log, the repeated cancelling run, and lint fixes. The earlier isolation evidence (`HINDSIGHT_ISOLATION_REAL.md` and its JSON) is unchanged.

The isolation probe's stub run, pinned to the same commit, did not complete. Its legacy phase ran. Its main phase stopped at the first Calendar fetch with `google network: URLError`: the probe's fake Google server listens on IPv4 loopback, and inside this WSL distro IPv4 loopback connections were refused at the time (1 of 20 requests to a local test server succeeded; 20 of 20 on `::1`). The same fault fails nine loopback-dependent test files identically on 508262803f. WSL networking is out of bounds, so the rerun is left for a host where loopback works. The positive controls themselves are unchanged in the probe. Later the same day, once WSL was updated to 3.0.5, that rerun passed 12 of 12 ([`VERIFICATION_RERUN_f3ad8e925b.md`](VERIFICATION_RERUN_f3ad8e925b.md)).

**Sanitization:** the evidence was checked for home paths, keys, tokens, passwords and addresses; none occur. No model key was read: the model is the stub.
