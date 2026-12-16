"""olo/hindsight_unsettled.py — a Hindsight operation is settled only by evidence from the server
(§5 "Unsettled operations"; Fable's asynchronous-operation decision, X2 Stage 1).

What Hindsight 1.2.1 does (read in its source; §11 records what was read and what was run):

* A cancellation flips the operation's row and nothing else.  The worker notices at its next
  checkpoint and finishes what it is on, and every later status write is guarded so it cannot
  overwrite 'cancelled': a cancelled operation gives no completion signal.
* The operation id Olo supplies for a retain names a parent row that only aggregates the child
  operations doing the work.  Cancelling it cancels none of them, so Olo cancels a retain by
  cancelling the parent and every child not yet terminal (``stop_children``).
* On start-up a worker resets its own processing operations to pending and runs them again.  It
  never picks up a cancelled one, so after a restart a cancelled operation writes nothing more.
* A worker writes 'completed' after every write of the operation.  It writes a retain's 'failed'
  after cancelling the sub-batches still running and waiting a bounded time for them; one that
  outlives the wait is only logged, so a retain's 'failed' does not prove that nothing more is
  written (fail closed: it is settled like a cancellation).

So an operation is settled only by:

  =====================================================  =========================================
  evidence                                               settles
  =====================================================  =========================================
  the worker's own 'completed'                           that operation
  the server refusing the request (``refused``)          the request: never accepted
  "not found" on a poll in a later stage run             an unknown submission (a lost reply)
  a Hindsight restart after the cancellation or failure  a cancelled operation; a failed retain
  (olo.hindsight_service ``restart_evidence``)
  =====================================================  =========================================

Until then it is unsettled and may still write.  While an unsettled retain names a document, only a
retry of the identical rendering is sent for it: a changed rendering is neither deleted nor
retained (olo.hindsight_replace), and a retirement deletes at once but stays open (``hold_open``)
until the operations are settled and the server confirms the document absent again.  While a
mental-model or consolidation operation of a bank is unsettled, Olo requests no other of either
kind there (``unsettled_operations``).

An identical-rendering retry rests on the outbox's ``server_basis``.  While an unsettled retain
names a document its basis is unknown (NULL) or the fingerprint every such retain carried: nothing
is cleared while one is unsettled, ``admit`` accepts only an absent copy or the same fingerprint,
reconciliation forgets a basis it finds contradicted, and the one-time upgrade started every basis
unknown.  So a basis equal to the fingerprint is the rendering any late write carries.

Nothing new is stored: the waiting state is derived from olo.db's operation records (status, and
the time of the cancellation or failure) and the supervisor's record of Hindsight's lifecycle, so
it survives an Olo restart.  Olo restarts nothing itself (the owner's choice); health reports each
waiting document and that a restart by Olo's supervisor releases it.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

__all__ = ["OPEN", "cancel", "conditions", "hold_open", "open_retirements", "overdue", "refusal",
           "refused", "stop_children", "unsettled_operations", "unsettled_retains"]

#: ``hindsight_pending_retirements.reason`` of a retirement deleted while an unsettled operation
#: may still write the document: it is final only once they settle and the document is absent.
OPEN = "open: deleted while an unsettled operation may still write it"
#: Detail prefix of a request the server refused (``refused``): it was never accepted.
REFUSED = "refused: HTTP "
_TERMINAL = ("completed", "failed", "cancelled")


def refused(exc: BaseException) -> bool:
    """The server answered the request with a refusal, so it was never accepted: an HTTP 4xx
    other than 408 (the request timed out on its way) and 409 (a conflict with what exists).
    Anything else — no answer, a lost reply, a server error after it may have recorded the
    request — leaves the outcome unknown."""
    status = getattr(exc, "status_code", None)
    return isinstance(status, int) and 400 <= status < 500 and status not in (408, 409)


def refusal(exc: BaseException) -> str:
    """The detail recorded for a refused request (``refused``)."""
    return f"{REFUSED}{getattr(exc, 'status_code', '')}"


def cancel(client: Any, bank_id: str, op: str, reply: dict) -> bool:
    """Cancel operation *op* (*reply*: its status as last read): the operation itself unless the
    server already reports it cancelled, and every child of a retain not yet terminal
    (``stop_children``).  True once all of it is cancelled or terminal; False when it could not
    all be (asked again next run)."""
    from olo.hindsight.client import HindsightError
    try:
        if reply.get("status") != "cancelled":
            client.cancel_operation(op, bank_id=bank_id)
        return stop_children(client, bank_id, reply)
    except HindsightError:
        return False


def _unsettled(conn: sqlite3.Connection, rows: Iterable[tuple]) -> list[tuple]:
    """The rows ``(…, status, at)`` whose operation is not settled by a restart after *at*."""
    from olo.hindsight_service import restart_evidence
    restarted = restart_evidence(conn)
    return [r for r in rows if r[-2] == "submitted" or not restarted(r[-1])]


def unsettled_retains(conn: sqlite3.Connection, bank_id: str) -> dict[str, list[str]]:
    """``document id → operation ids`` of every retain of *bank_id* that may still write: in
    flight, cancelled, or failed by the worker (not refused), with no restart since."""
    rows = conn.execute(
        "SELECT d.document_id, o.operation_id, o.status, COALESCE(o.settled_at, o.submitted_at)"
        " FROM hindsight_operation_docs d JOIN hindsight_operations o"
        " ON o.operation_id = d.operation_id WHERE o.bank_id=? AND o.kind='retain'"
        " AND (o.status IN ('submitted','cancelled') OR (o.status='failed'"
        "      AND COALESCE(o.detail, '') NOT LIKE ?))", (bank_id, REFUSED + "%")).fetchall()
    out: dict[str, list[str]] = {}
    for doc, op, _status, _at in _unsettled(conn, rows):
        out.setdefault(doc, []).append(op)
    return out


def unsettled_operations(conn: sqlite3.Connection, bank_id: str, kinds: tuple[str, ...]
                         ) -> list[str]:
    """Operations of *kinds* on *bank_id* that may still write: in flight, or cancelled with no
    restart since (before X2 Stage 1 a budget stop's sweep recorded the server's own as
    ``server``; those rows still wait on restart evidence)."""
    rows = conn.execute(
        f"SELECT operation_id, status, COALESCE(settled_at, submitted_at) FROM hindsight_operations"
        f" WHERE bank_id=? AND kind IN ({','.join('?' * len(kinds))})"
        " AND status IN ('submitted','cancelled')", (bank_id, *kinds)).fetchall()
    return [r[0] for r in _unsettled(conn, rows)]


def stop_children(client: Any, bank_id: str, reply: dict) -> bool:
    """Cancel every child of a retain the server still runs (*reply*: its status, listing the
    children).  True once each is terminal or cancelled; False leaves the retain to be cancelled
    again next run (a child that is not cancelled would run again after a restart)."""
    from olo.hindsight.client import HindsightAPIError
    done = True
    for child in reply.get("child_operations") or []:
        if child.get("status") in _TERMINAL:
            continue
        try:
            client.cancel_operation(str(child["operation_id"]), bank_id=bank_id)
        except HindsightAPIError as exc:
            # 409: it reached a terminal state first; 404: it no longer exists.
            done = done and exc.status_code in (404, 409)
    return done


def overdue(conn: sqlite3.Connection, bank_id: str, now: datetime, minutes: int) -> list[str]:
    """Consolidations and model requests of *bank_id* still running *minutes* after Olo
    submitted them.  Reported, never cancelled (§5): Hindsight ends stalled work itself — a
    consolidation after its wall timeout without progress, a refresh after reflect's."""
    cutoff = (now - timedelta(minutes=minutes)).isoformat()
    return [r[0] for r in conn.execute(
        "SELECT operation_id FROM hindsight_operations WHERE bank_id=? AND status='submitted'"
        " AND kind IN ('consolidation','mental_model') AND operation_id NOT LIKE 'intent:%'"
        " AND submitted_at < ? ORDER BY submitted_at", (bank_id, cutoff))]


def open_retirements(conn: sqlite3.Connection, bank_id: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT document_id FROM hindsight_pending_retirements WHERE bank_id=? AND reason=?",
        (bank_id, OPEN))]


def hold_open(conn: sqlite3.Connection, cfg: Any, doc: str, is_open: bool,
              waiting: dict[str, list[str]], now: str, counts: dict) -> bool:
    """Keep *doc*'s retirement open while an unsettled retain names it (True).  The first time
    it is deleted at once and recorded open, with the refresh a business-bank deletion owes;
    later runs wait without deleting again.  Once the operations settle it is deleted again and
    must be confirmed absent by a read (else True: tried again next run) before the caller makes
    the retirement final, owing the refresh once more."""
    from olo.hindsight.lease import begin_held
    from olo.hindsight_derived import WHOLE_BANK, owe_invalidation, row_scope
    from olo.hindsight_replace import _deleted, _held, owe_refresh

    def owe(reason: str) -> None:            # before each deletion is sent (§5)
        begin_held(conn, cfg.lease)
        owe_invalidation(conn, cfg.bank_id, row_scope(conn, cfg.bank_id, doc)
                         if cfg.role == "counterparty" else WHOLE_BANK, now, reason)
        conn.execute("COMMIT")
    if doc not in waiting:
        if not is_open:
            return False                     # the caller makes the retirement final
        owe(f"retired {doc} (deleted again)")
        if _deleted(cfg.client, cfg.bank_id, doc) and _held(cfg.client, cfg.bank_id,
                                                            doc) is False:
            return False                     # the caller makes the retirement final
        counts["retire_failed"] = counts.get("retire_failed", 0) + 1
        return True
    counts["retire_waiting"] = counts.get("retire_waiting", 0) + 1
    if is_open:
        return True
    owe(f"retired {doc} (open)")
    if not _deleted(cfg.client, cfg.bank_id, doc):
        counts["retire_failed"] = counts.get("retire_failed", 0) + 1
        return True
    begin_held(conn, cfg.lease)
    conn.execute(
        "INSERT INTO hindsight_pending_retirements (bank_id, document_id, reason, noted_at)"
        " VALUES (?,?,?,?) ON CONFLICT(bank_id, document_id) DO UPDATE SET reason=excluded.reason",
        (cfg.bank_id, doc, OPEN, now))
    if cfg.role == "business":
        owe_refresh(conn, cfg.bank_id, now, f"retired {doc} (open)")
    conn.execute("COMMIT")
    return True


def conditions(conn: sqlite3.Connection) -> list[str]:
    """For health: per bank, the documents named by retains that may still write, the
    retirements held open, and the model and consolidation operations Olo waits on — each
    released by a Hindsight restart by Olo's supervisor (Olo does not restart it itself)."""
    try:
        banks = [r[0] for r in conn.execute(
            "SELECT DISTINCT bank_id FROM hindsight_operations WHERE status != 'completed'")]
    except sqlite3.OperationalError:
        return []
    remedy = ("a Hindsight restart by Olo's supervisor releases it (`hermes olo hindsight stop`, "
              "then `start`)")
    out = []
    for bank in banks:
        waiting = {d: ops for d, ops in unsettled_retains(conn, bank).items()
                   if not _only_in_flight(conn, ops)}
        if waiting:
            names = ", ".join(sorted(waiting)[:10]) + (" …" if len(waiting) > 10 else "")
            out.append(f"bank {bank}: {len(waiting)} document(s) named by a cancelled or failed"
                       f" retain that may still write ({names}): a changed rendering waits and a"
                       f" retirement stays open until {remedy}")
        held = open_retirements(conn, bank)
        if held:
            out.append(f"bank {bank}: {len(held)} retirement(s) held open ({', '.join(held[:10])})")
        ops = [op for op in unsettled_operations(conn, bank, ("consolidation", "mental_model",
                                                               "server"))
               if not _only_in_flight(conn, [op])]
        if ops:
            out.append(f"bank {bank}: {len(ops)} cancelled consolidation or mental-model"
                       f" operation(s) may still write; no other is requested until {remedy}")
    return out


def _only_in_flight(conn: sqlite3.Connection, ops: list[str]) -> bool:
    """Every one of *ops* is still in flight (polled as usual, not waiting on a restart)."""
    return all(conn.execute("SELECT status FROM hindsight_operations WHERE operation_id=?",
                            (op,)).fetchone()[0] == "submitted" for op in ops)
