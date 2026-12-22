"""olo.hindsight.refresh — the mental-model refresh the business bank owes is settled by its own
operation (Fable, A36; §5 "Unsettled operations").

Deleting a business document records that the bank's mental models must be refreshed
(``hindsight_refresh_due``; olo.hindsight_replace ``owe_refresh``).  What settles it is, for every
model, the confirmed completion of a refresh Olo requested after recording it.  The order is the
order of Olo's own records, and no time is compared:

* recorded, then requested: recording a requirement forgets, in the same transaction, every
  operation named against the earlier one, so ``operations`` names only what was asked for since;
* requested, then started: a request may be folded into an operation the server already had, and
  Hindsight 1.2.1's reply does not say so.  What it has is therefore listed before the first
  request of a run.  An operation not on that list is new, unless it stands below the oldest of
  a full list.  One that is not new counts only if the server, asked after the request, reports it
  not yet started;
* started, then confirmed: olo.db records it ``completed``, which polling writes from the server's
  own status for that operation.

Whatever does not meet all three settles nothing: the requirement stays owed, and the models that
lack such an operation are asked for again once nothing that may still write them is unsettled.
``operation_timeout_minutes`` decides only when a request with no operation found for it is given
up as lost.

A request whose reply was lost is matched to the one operation for its model that the server lists
now and did not list before the request (``hindsight_operations.listed_before``), never by when it
was created.  With two such, which was Olo's is not known, and neither is taken.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import islice
from typing import Any, Optional

from olo.hindsight.client import HindsightError, iter_operations
from olo.hindsight.lease import begin_held
from olo.hindsight_unsettled import open_retirements, refusal, refused, unsettled_operations
from olo.store import LeaseLost

__all__ = ["INTENT_PREFIX", "ModelRequests", "adopt", "refresh", "resolve_intent"]

#: An operation whose request was persisted before it was sent, and whose server id is not
#: known yet (the reply was lost, or has not been recorded): ``intent:<uuid>``.
INTENT_PREFIX = "intent:"
_TASK = "refresh_mental_model"
#: How many of the server's newest refresh operations are noted before a request (one page).
_NOTED = 100


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  An earlier build did not record
    whether the operations it named against an owed refresh had already started, so they settle
    nothing: each such refresh is asked for once more.  Idempotent."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(hindsight_operations)")}
    if "listed_before" in present:
        return
    conn.execute("ALTER TABLE hindsight_operations ADD COLUMN listed_before TEXT")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                    " AND name='hindsight_refresh_due'").fetchone():
        conn.execute("UPDATE hindsight_refresh_due SET operations=NULL, requested_at=NULL")


def _id(operation: dict) -> str:
    return str(operation.get("id") or operation.get("operation_id") or "")


@dataclass(frozen=True)
class _Before:
    """What the server listed before a run's first request."""
    refreshes: frozenset[str]                # the newest, and every one in flight however old
    newest: tuple[str, ...]


def _listed(client: Any, bank_id: str) -> _Before:
    in_flight = {_id(o) for status in ("pending", "processing") for o in iter_operations(
        client, status=status, task_type=_TASK, bank_id=bank_id)}
    newest = tuple(_id(o) for o in islice(iter_operations(
        client, task_type=_TASK, bank_id=bank_id, page_size=_NOTED), _NOTED))
    return _Before(frozenset(in_flight.union(newest)), newest)


class ModelRequests:
    """The operation accounting of mental-model requests (olo.memory.mental_models.Operations;
    F6).  The intent is a submitted ``mental_model`` operation (``intent:<uuid>``) before the
    request is sent; the server's operation id replaces it when the reply names one, so polling,
    timeout and cancellation cover it.  A request the server answered with an HTTP error is a
    failed operation; one whose outcome is unknown (no answer: the reply was lost) stays
    submitted, and polling adopts the server's operation for it or settles it lost
    (``resolve_intent``).  Nothing is requested while the server cannot list what it has in
    flight: the order of such a request could never be shown."""

    def __init__(self, conn: sqlite3.Connection, cfg: Any, source: str, now: str) -> None:
        self.conn, self.cfg, self.source, self.now = conn, cfg, source, now
        self._model_of: dict[str, str] = {}
        self._before: Optional[_Before] = None
        #: model id -> intent of a request sent whose reply was lost (outcome unknown).
        self.unknown: dict[str, str] = {}
        #: Operations a request was folded into that the server did not report waiting to start.
        self.started: set[str] = set()

    def intent(self, model_id: str, action: str) -> str:
        if self._before is None:
            self._before = _listed(self.cfg.client, self.cfg.bank_id)
        op = f"{INTENT_PREFIX}{uuid.uuid4()}"
        self._model_of[op] = model_id
        begin_held(self.conn, self.cfg.lease)
        self.conn.execute(
            "INSERT INTO hindsight_operations (operation_id, bank_id, source, submitted_at,"
            " doc_count, prose_count, status, detail, kind, listed_before)"
            " VALUES (?,?,?,?,0,0,'submitted',?,'mental_model',?)",
            (op, self.cfg.bank_id, self.source, self.now, f"{action} {model_id}",
             json.dumps(self._before.newest)))
        self.conn.execute("COMMIT")
        return op

    def sent(self, intent: str, reply: dict) -> Optional[str]:
        op = str(reply.get("operation_id") or "")
        if not op:
            from olo.projection import _settle
            _settle(self.conn, self.cfg, intent, "completed", self.now,
                    "the server named no operation")
            return None
        known = self.conn.execute("SELECT 1 FROM hindsight_operations WHERE operation_id=?",
                                  (op,)).fetchone()
        if not self._new(op) and not self._waiting_to_start(op):
            self.started.add(op)
        begin_held(self.conn, self.cfg.lease)
        if known:
            self.conn.execute("DELETE FROM hindsight_operations WHERE operation_id=?", (intent,))
        else:
            self.conn.execute(
                "UPDATE hindsight_operations SET operation_id=?, detail=detail || ?,"
                " listed_before=NULL WHERE operation_id=?",
                (op, "; already started when requested: settles nothing"
                 if op in self.started else "", intent))
        self.conn.execute("COMMIT")
        return op

    def _new(self, op: str) -> bool:
        """The server did not have *op* before the request.  Beyond the newest it lists, one that
        ended or was put back in the queue while it was being asked would be missed: an operation
        not noted is new only if it now stands above the oldest noted."""
        if op in self._before.refreshes:
            return False
        noted = self._before.newest
        if len(noted) < _NOTED:
            return True                          # every refresh the server had was noted
        try:
            for o in iter_operations(self.cfg.client, task_type=_TASK, bank_id=self.cfg.bank_id):
                if _id(o) in (op, noted[-1]):
                    return _id(o) == op
        except HindsightError:
            pass                                 # not shown to be new: it settles nothing
        return False

    def _waiting_to_start(self, op: str) -> bool:
        """Asked after the request, so a yes says it had not started when the request was made."""
        try:
            reply = self.cfg.client.get_operation_status(op, bank_id=self.cfg.bank_id) or {}
        except HindsightError:
            return False
        return reply.get("status") == "pending" and not reply.get("retry_count")

    def failed(self, intent: str, exc: BaseException) -> None:
        if isinstance(exc, LeaseLost):
            # The fence refused the request before it was sent, and the lease is another
            # holder's now: nothing is recorded (the successor owns the bookkeeping).  The
            # intent was written while the lease was held, a moment before (``intent``).
            return
        if refused(exc):
            # The server refused the request: it was not taken.  Any other outcome (no answer,
            # a lost reply, a server error) is unknown.
            from olo.projection import _settle
            _settle(self.conn, self.cfg, intent, "failed", self.now, refusal(exc))
        else:
            self.unknown[self._model_of[intent]] = intent
            # Appended: the request ("<action> <model id>") is how polling finds its operation.
            begin_held(self.conn, self.cfg.lease)
            self.conn.execute(
                "UPDATE hindsight_operations SET detail=substr(detail || ?, 1, 500)"
                " WHERE operation_id=? AND bank_id=?",
                (f"; outcome unknown ({type(exc).__name__}); polling looks for it", intent,
                 self.cfg.bank_id))
            self.conn.execute("COMMIT")


def resolve_intent(conn: sqlite3.Connection, cfg: Any, intent: str, submitted_at: str,
                   now_dt: datetime, now: str, out: dict) -> Optional[str]:
    """The server operation behind a persisted mental-model request whose reply was never
    recorded: the server's ``refresh_mental_model`` operation for the same model, one it did not
    list before the request, that olo.db does not know — whatever its status, because a fast
    request may have finished before this poll (polling then settles it).  It is adopted (the
    intent row takes its id).  An operation a budget stop already cancelled and recorded as an
    unrecorded server operation (a budget stop did so before X2) is the same request: the intent takes
    it over, settled as that sweep recorded it (R2).  None found once the request is older than
    ``operation_timeout_minutes``: settled lost — never completed, so what is owed is asked for
    again.  Returns the adopted id, or None to leave it."""
    from olo.projection import _MODEL_OUTCOME, _record
    detail, before = conn.execute(
        "SELECT detail, listed_before FROM hindsight_operations WHERE operation_id=? AND bank_id=?",
        (intent, cfg.bank_id)).fetchone()
    words = (detail or "").split(";")[0].split()
    model = words[1] if len(words) >= 2 else ""
    try:
        found = _request_on_server(conn, cfg, model, before)
    except LeaseLost:
        raise
    except Exception:  # health: allow BLE001 -- transient: looked for again next run
        return None
    if found:
        begin_held(conn, cfg.lease)
        swept = conn.execute(
            "SELECT status, settled_at, detail, lifecycle_position, lifecycle_boot,"
            " lifecycle_legacy FROM hindsight_operations WHERE operation_id=?"
            " AND bank_id=? AND kind='server'", (found, cfg.bank_id)).fetchone()
        if swept is not None:
            conn.execute("DELETE FROM hindsight_operations WHERE operation_id=? AND bank_id=?",
                         (found, cfg.bank_id))
            conn.execute("UPDATE hindsight_operations SET operation_id=?, status=?, settled_at=?,"
                         " detail=?, listed_before=NULL, lifecycle_position=?, lifecycle_boot=?,"
                         " lifecycle_legacy=? WHERE operation_id=? AND bank_id=?",
                         (found, swept[0], swept[1],
                          f"adopted for {intent} ({model}); {swept[2] or ''}"[:500], *swept[3:],
                          intent, cfg.bank_id))
        else:
            conn.execute("UPDATE hindsight_operations SET operation_id=?, detail=?,"
                         " listed_before=NULL WHERE operation_id=? AND bank_id=?",
                         (found, f"adopted for {intent} ({model})", intent, cfg.bank_id))
        conn.execute("UPDATE hindsight_refresh_due SET operations=replace(operations, ?, ?)"
                     " WHERE bank_id=?", (intent, found, cfg.bank_id))
        conn.execute("COMMIT")
        if swept is not None:
            out[_MODEL_OUTCOME.get(swept[0], "mental_model_cancelled")] += 1
            return None                      # settled: nothing left to poll
        return found
    if now_dt - datetime.fromisoformat(submitted_at) >= timedelta(
            minutes=cfg.limits.operation_timeout_minutes):
        _record(out, conn, cfg, intent, "mental_model", "lost", now,
                "no server operation found for the request")
    return None


def _request_on_server(conn: sqlite3.Connection, cfg: Any, model: str,
                       before: Optional[str]) -> Optional[str]:
    """The one ``refresh_mental_model`` operation for *model* that the server did not list
    *before* the request and olo.db records for no request of its own — unknown, or only swept by
    a budget stop as an unrecorded server operation — or None.

    Hindsight lists by the time it created each, newest first, so after its clock stepped back a
    new one may sit below older ones.  Down to the oldest one noted, whatever was not noted is
    new.  Past it, nothing can be told: when that one is no longer listed, none is taken."""
    if not model or before is None:
        return None
    noted = json.loads(before)
    known = {r[0] for r in conn.execute(
        "SELECT operation_id FROM hindsight_operations WHERE bank_id=? AND kind <> 'server'",
        (cfg.bank_id,))}
    found = []
    bounded = len(noted) < _NOTED            # every refresh the server had was noted
    for o in iter_operations(cfg.client, task_type=_TASK, bank_id=cfg.bank_id):
        op = _id(o)
        if len(noted) == _NOTED and op == noted[-1]:
            bounded = True
            break
        if op and op not in noted and op not in known and o.get("mental_model_id") == model:
            found.append(op)
    return found[0] if bounded and len(found) == 1 else None


def refresh(conn: sqlite3.Connection, cfg: Any, source: str, window_start: str, now: str,
            counts: dict) -> None:
    """Settle the mental-model refresh this bank owes, or request it.

    A refresh is requested while none is running, at most ``max_consolidations_per_window`` times
    a window and only while the usage budget allows.  The requirement survives every failure, stop,
    timeout and restart: only this check clears it."""
    from olo.hindsight_derived import owed_scopes
    from olo.memory.mental_models import MENTAL_MODELS
    row = conn.execute("SELECT operations, requested_at FROM hindsight_refresh_due WHERE bank_id=?",
                       (cfg.bank_id,)).fetchone()
    if row is None:
        return
    recorded, requested_at = row
    named = json.loads(recorded) if recorded else {}
    states = {m["id"]: _status(conn, cfg.bank_id, named.get(m["id"])) for m in MENTAL_MODELS}
    missing = [model for model, state in states.items() if state != "completed"]
    unsettled = unsettled_operations(conn, cfg.bank_id, ("mental_model", "server"))
    if not missing and not unsettled:
        begin_held(conn, cfg.lease)
        # Only the requirement these operations were requested for.
        conn.execute("DELETE FROM hindsight_refresh_due WHERE bank_id=? AND operations=?",
                     (cfg.bank_id, recorded))
        conn.execute("COMMIT")
        counts["mental_models_refresh"] = "done"
        return
    if unsettled or open_retirements(conn, cfg.bank_id) or owed_scopes(conn, cfg.bank_id):
        # A model request in flight or cancelled (a refresh has no checkpoint) is never joined by
        # a second it could overwrite (F6, §5); a retirement held open owes its refresh until final;
        # and models are refreshed only after the bank's learned memory is cleared (§5).
        in_time = any(state == "submitted" for state in states.values()) and (
            datetime.fromisoformat(now) - datetime.fromisoformat(requested_at)
            < timedelta(minutes=cfg.limits.operation_timeout_minutes))
        counts["mental_models_refresh"] = "requested" if in_time else "waiting"
        return
    counts["mental_models_refresh"] = "owed"
    kept = {model: op for model, op in named.items() if model not in missing}
    _refresh_owed(conn, cfg, source, window_start, now, counts, missing, kept)


def _status(conn: sqlite3.Connection, bank_id: str, op: Optional[str]) -> Optional[str]:
    row = conn.execute("SELECT status FROM hindsight_operations WHERE operation_id=? AND bank_id=?",
                       (op, bank_id)).fetchone()
    return row[0] if row else None


def _refresh_owed(conn: sqlite3.Connection, cfg: Any, source: str, window_start: str, now: str,
                  counts: dict, models: list[str], kept: dict[str, str]) -> None:
    """Request a refresh of *models* and name against the requirement, beside those *kept*, each
    operation whose completion will count."""
    from olo.memory.mental_models import refresh_mental_models
    from olo.projection import _guard_stops
    made = conn.execute("SELECT COUNT(*) FROM hindsight_refresh_requests WHERE bank_id=?"
                        " AND requested_at >= ?", (cfg.bank_id, window_start)).fetchone()[0]
    if made >= cfg.limits.max_consolidations_per_window:
        counts["mental_models_refresh"] = "capped"
        return
    if _guard_stops(conn, cfg, window_start, now, counts):
        return
    requests = ModelRequests(conn, cfg, source, now)
    report = refresh_mental_models(cfg.client, cfg.bank_id, ops=requests, only=models)
    counts["mental_models_refreshed"] = {
        m: ("sent, reply lost" if m in requests.unknown else f"unavailable: {r['error']}")
        if r["error"] else "refresh_requested" for m, r in report.items()}
    # A request whose reply was lost was made: its intent stands for it until polling adopts
    # the server's operation (``resolve_intent``), so it settles what is owed, not a second
    # request.  Only a request the server refused, or one never sent, is a failure.
    failed = {m: r["error"] for m, r in report.items()
              if r["error"] and m not in requests.unknown}
    named = {m: requests.unknown.get(m) or (
        None if r["operation_id"] in requests.started else r["operation_id"])
        for m, r in report.items()}
    begin_held(conn, cfg.lease)
    conn.execute("INSERT INTO hindsight_refresh_requests (bank_id, requested_at, result)"
                 " VALUES (?,?,?)", (cfg.bank_id, now, json.dumps(report, sort_keys=True)))
    conn.execute(
        "UPDATE hindsight_refresh_due SET requested_at=?, operations=?, requests=requests+1,"
        " last_error=? WHERE bank_id=?",
        (now, json.dumps({**kept, **named}), json.dumps(failed) if failed else None,
         cfg.bank_id))
    conn.execute("COMMIT")
