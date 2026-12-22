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
  a restart recorded after the cancellation or failure   a cancelled operation; a failed retain
  (olo.hindsight.lifecycle ``History.settled``)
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

The waiting state is derived from olo.db's operation records (status, and where the cancellation
or failure stands in the supervisor's record of Hindsight's lifecycle) and that record, so it
survives an Olo restart.  Olo restarts nothing itself (the owner's choice); health reports each
waiting operation and what releases it: a restart by Olo's supervisor, or only a host restart.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

from olo.hindsight.lifecycle import STAMP_COLUMNS, History, Stamp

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


#: Retains that may still write: in flight, cancelled, or failed by the worker (not refused).
_RETAINS = ("o.kind='retain' AND (o.status IN ('submitted','cancelled') OR (o.status='failed'"
            f" AND COALESCE(o.detail, '') NOT LIKE '{REFUSED}%'))")


def _unsettled(history: History, rows: Iterable[sqlite3.Row]) -> list[tuple]:
    """The rows ``(…, status, *STAMP_COLUMNS)`` whose operation no restart has settled."""
    rows = [tuple(r) for r in rows]
    return [r for r in rows if r[-5] == "submitted" or not history.settled(Stamp(*r[-4:]))]


def unsettled_retains(conn: sqlite3.Connection, bank_id: str) -> dict[str, list[str]]:
    """``document id → operation ids`` of every retain of *bank_id* that may still write
    (``_RETAINS``), no restart having settled it."""
    rows = conn.execute(
        f"SELECT d.document_id, o.operation_id, o.status, {STAMP_COLUMNS}"
        " FROM hindsight_operation_docs d JOIN hindsight_operations o"
        f" ON o.operation_id = d.operation_id WHERE o.bank_id=? AND {_RETAINS}", (bank_id,))
    out: dict[str, list[str]] = {}
    for doc, op, *_ in _unsettled(History(conn), rows):
        out.setdefault(doc, []).append(op)
    return out


def unsettled_operations(conn: sqlite3.Connection, bank_id: str, kinds: tuple[str, ...]
                         ) -> list[str]:
    """Operations of *kinds* on *bank_id* that may still write: in flight, or cancelled with no
    restart since (before X2 Stage 1 a budget stop's sweep recorded the server's own as
    ``server``; those rows still wait on restart evidence)."""
    rows = conn.execute(
        f"SELECT o.operation_id, o.status, {STAMP_COLUMNS} FROM hindsight_operations o"
        f" WHERE o.bank_id=? AND o.kind IN ({','.join('?' * len(kinds))})"
        " AND o.status IN ('submitted','cancelled')", (bank_id, *kinds))
    return [r[0] for r in _unsettled(History(conn), rows)]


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
    """For health: per bank, the operations that may still write though Olo no longer waits for
    their answer, with the documents they name and what releases them (olo.hindsight.lifecycle
    ``History.route``; Olo restarts nothing itself), and the retirements held open."""
    from olo.participants import _has_table
    if not _has_table(conn, "hindsight_pending_retirements"):
        return []                         # a database only partly initialised: Olo projects nothing
    try:
        rows = conn.execute(
            f"SELECT o.bank_id, o.kind, o.operation_id, o.status, {STAMP_COLUMNS}"
            f" FROM hindsight_operations o WHERE ({_RETAINS}) OR (o.kind <> 'retain' AND"
            " o.status='cancelled') ORDER BY o.bank_id, o.rowid").fetchall()
        banks = [r[0] for r in conn.execute(
            "SELECT DISTINCT bank_id FROM hindsight_operations ORDER BY bank_id")]
    except sqlite3.OperationalError:
        return []
    history = History(conn)
    waiting: dict[tuple[str, bool, str], list[str]] = {}
    for bank, kind, op, status, *stamp in _unsettled(history, rows):
        if status != "submitted":            # in flight: polled as usual
            waiting.setdefault((bank, kind == "retain", history.route(Stamp(*stamp))), []).append(op)
    out = []
    for (bank, retain, route), ops in waiting.items():
        if retain:
            docs = sorted({r[0] for op in ops for r in conn.execute(
                "SELECT document_id FROM hindsight_operation_docs WHERE operation_id=?", (op,))})
            out.append(f"bank {bank}: {len(ops)} cancelled or failed retain(s) ({_some(ops)}) may"
                       f" still write {len(docs)} document(s) ({_some(docs)}): a changed rendering"
                       f" waits and a retirement stays open until {route}")
        else:
            out.append(f"bank {bank}: {len(ops)} cancelled consolidation or mental-model"
                       f" operation(s) ({_some(ops)}) may still write; no other is requested until"
                       f" {route}")
    for bank in banks:
        held = open_retirements(conn, bank)
        if held:
            out.append(f"bank {bank}: {len(held)} retirement(s) held open ({_some(held)})")
    return out


def _some(names: list[str]) -> str:
    return ", ".join(names[:10]) + (" …" if len(names) > 10 else "")
