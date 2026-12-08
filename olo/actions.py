"""olo/actions.py — the business agent's side of the operator-approved actions (M4): propose and look.

Run as the business agent's OS user: by the agent's ``olo_propose_reply`` and
``olo_propose_calendar_move`` tools and by ``hermes olo actions``.  Every request goes to the business's
executor (``olo.executor``) over its business socket; the socket's path is
recorded in ``<olo home>/executor.json`` by ``hermes olo actions connect``.
Nothing here holds a credential, decides or writes a draft.

* ``propose``: a reply to a pending customer reschedule, or confirming one the
  ledger shows carried out, naming only the commitment and the text.  The executor reads the recipient, customer,
  thread and ledger fingerprint from the ledger itself; a newer proposal for
  the same commitment supersedes one not yet approved.
* ``propose_move``: moving the commitment's Calendar event to the slot its
  customer asked for, naming only the commitment and, when the customer's
  email gives no time with the date, the start time they asked for.  The
  executor reads the event, where it is and the requested slot from the ledger.  Offered only
  where the executor makes moves (``executor_operations``).
* ``propose_reschedule``: that move and the reply confirming it, for one approval; the
  executor sends the reply only once the move is made and the ledger shows it.  Offered
  only where the executor makes moves and sends confirmations.
* ``pending``, ``status``: what the executor holds, for this business.

Approval, rejection and execution are not available here: the executor
accepts them only on its operator socket, from an operator's OS identity,
through the root-owned ``olo-operator`` command (``olo.executor.operator``).

Refusals carry the executor's code (``ActionRefused.code``); an unreachable
executor raises ``ExecutorUnavailable``.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from olo.draft_action import business_id
from olo.executor.client import ExecutorUnavailable, request
from olo.executor.protocol import OPERATION

__all__ = [
    "ActionRefused",
    "ExecutorUnavailable",
    "connect_executor",
    "executor_operations",
    "executor_socket",
    "open_ledger",
    "pending",
    "propose",
    "propose_move",
    "propose_reschedule",
    "status",
]


class ActionRefused(RuntimeError):
    """The executor (or this side, before asking it) refused; ``code`` says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def open_ledger() -> sqlite3.Connection:
    """A read-only connection to this profile's business ledger (``olo.paths.business_ledger``)."""
    from olo.paths import business_ledger

    ledger = business_ledger()
    if ledger is None:
        raise ActionRefused(
            "no_ledger",
            "this profile has no business ledger (hermes olo link-ledger, or hermes olo setup)",
        )
    try:
        conn = sqlite3.connect(ledger.resolve().as_uri() + "?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        business_id(conn)
    except sqlite3.Error as exc:
        raise ActionRefused("no_ledger", f"the ledger cannot be read: {exc}") from None
    return conn


def _settings() -> Path:
    from olo.paths import olo_home

    return olo_home() / "executor.json"


def executor_socket() -> Path:
    """This business's executor socket, as recorded by ``connect_executor``."""
    path = _settings()
    if not path.is_file():
        raise ActionRefused(
            "not_connected",
            "no executor is connected to this business (hermes olo actions connect)",
        )
    return Path(json.loads(path.read_text(encoding="utf-8"))["socket"])


def executor_operations() -> frozenset[str]:
    """The operations the connected executor said it makes when it was connected (an executor
    connected before it said so makes draft replies only); none when none is connected."""
    path = _settings()
    if not path.is_file():
        return frozenset()
    return frozenset(
        json.loads(path.read_text(encoding="utf-8")).get("operations", [OPERATION])
    )


def _call(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    reply = request(executor_socket(), {**payload, "business_id": business_id(conn)})
    if not reply.get("ok"):
        raise ActionRefused(reply.get("code", "refused"), reply.get("error", "refused"))
    return reply


def connect_executor(
    conn: sqlite3.Connection, socket_path: Path
) -> list[dict[str, Any]]:
    """Record *socket_path* as this business's executor once it answers; return its open requests.

    The socket's directory must belong to another OS user: an executor run under the business
    agent's own identity would hold its write credential where the agent's user can read it."""
    if not socket_path.is_absolute():
        raise ActionRefused("bad_socket", "the executor socket path must be absolute")
    try:
        owner = socket_path.parent.stat().st_uid
    except OSError as exc:
        raise ExecutorUnavailable(
            f"executor at {socket_path}: {exc.strerror or exc}"
        ) from exc
    if owner == os.geteuid():
        raise ActionRefused(
            "same_identity",
            f"{socket_path.parent} belongs to this OS user; the executor must run as its own user",
        )
    reply = request(socket_path, {"op": "pending", "business_id": business_id(conn)})
    if not reply.get("ok"):
        raise ActionRefused(reply.get("code", "refused"), reply.get("error", "refused"))
    path = _settings()
    tmp = path.with_suffix(".tmp")
    settings = {
        "socket": str(socket_path),
        "operations": reply.get("operations", [OPERATION]),
    }
    tmp.write_text(json.dumps(settings), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)
    return reply["requests"]


def propose(
    conn: sqlite3.Connection, commitment_id: str, *, subject: str, body: str
) -> dict[str, Any]:
    """Submit a draft reply to *commitment_id*'s pending customer reschedule for approval."""
    return _call(
        conn,
        {
            "op": "propose",
            "commitment_id": commitment_id,
            "subject": subject,
            "body": body,
        },
    )


def propose_move(
    conn: sqlite3.Connection, commitment_id: str, *, start_time: str = ""
) -> dict[str, Any]:
    """Submit a move of *commitment_id*'s Calendar event to its customer's pending request."""
    return _call(
        conn,
        {
            "op": "propose_move",
            "commitment_id": commitment_id,
            "start_time": start_time,
        },
    )


def reschedule_slot(conn: sqlite3.Connection, commitment_id: str) -> dict[str, Any]:
    """The slot Olo would move *commitment_id*'s event to, for a customer who asked for a
    period rather than a date, and why: read-only."""
    return _call(conn, {"op": "reschedule_slot", "commitment_id": commitment_id})


def propose_reschedule(
    conn: sqlite3.Connection,
    commitment_id: str,
    *,
    start_time: str = "",
    subject: str,
    body: str,
) -> dict[str, Any]:
    """Submit a move of *commitment_id*'s event to its customer's pending request, and the
    reply confirming it, for one approval."""
    return _call(
        conn,
        {
            "op": "propose_reschedule",
            "commitment_id": commitment_id,
            "start_time": start_time,
            "subject": subject,
            "body": body,
        },
    )


def pending(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The executor's open requests for this business, oldest first."""
    return _call(conn, {"op": "pending"})["requests"]


def status(conn: sqlite3.Connection, request_id: str) -> dict[str, Any]:
    """One request: its action, state, outcome, history and the ledger context read now."""
    return _call(conn, {"op": "status", "request_id": request_id})
