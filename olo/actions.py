"""olo/actions.py — the business side of the operator-approved draft (M4): propose, review, decide, run.

Run as the business's OS user: by the ``hermes olo actions`` CLI and by the
agent's ``olo_propose_reply`` tool.  Every request goes to the business's
executor (``olo.executor``) over its Unix socket; the socket's path is
recorded in ``<olo home>/executor.json`` by ``hermes olo actions connect``.
Nothing here holds a credential or writes a draft: the executor decides,
and keeps every request, approval and outcome in its own store.

* ``propose``: a reply to a pending customer reschedule.  Recipient,
  customer and ledger fingerprint come from the ledger
  (``olo.draft_action.draft_proposal``), never from the caller.  A newer
  proposal for the same commitment supersedes one not yet approved.
* ``review``: one request as the executor recorded it, plus the ledger read
  now.  The action is hashed here (canonical JSON) and must equal the
  executor's hash, so the bytes displayed are the bytes an approval names.
* ``approve``: refused here when the request is not awaiting approval or
  the ledger moved since the proposal; then the executor checks the
  operator's passphrase against its own verifier, the hash of the reviewed
  bytes and single use.
* ``execute``: the ledger fingerprint read now; the executor refuses an
  expired approval or a changed ledger (both final) and writes at most one
  draft per request.
* ``reject``: authenticated and final.

Refusals carry the executor's code (``ActionRefused.code``): rejected,
superseded, expired, stale and already-executed requests are reported as
such, and an unreachable executor raises ``ExecutorUnavailable``.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from olo.draft_action import (
    DraftRefused,
    business_id,
    draft_proposal,
    ledger_basis,
    ledger_context,
)
from olo.executor.client import ExecutorUnavailable, request
from olo.executor.protocol import canonical_json

__all__ = [
    "ActionRefused",
    "ExecutorUnavailable",
    "Review",
    "approvable",
    "approve",
    "connect_executor",
    "execute",
    "executor_socket",
    "pending",
    "propose",
    "reject",
    "review",
]


class ActionRefused(RuntimeError):
    """The executor (or this side, before asking it) refused; ``code`` says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Review:
    """One request as the executor holds it, with the ledger as it stands now."""

    request: dict[str, Any]
    action_hash: str  # SHA-256 of the canonical action bytes, computed on this side
    context: Optional[
        dict[str, Any]
    ]  # None when the commitment is no longer in the ledger

    @property
    def action(self) -> dict[str, Any]:
        return self.request["action"]

    @property
    def ledger_current(self) -> bool:
        return (
            self.context is not None and self.context["basis"] == self.action["basis"]
        )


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


def _call(conn: sqlite3.Connection, payload: dict[str, Any]) -> dict[str, Any]:
    reply = request(executor_socket(), {**payload, "business_id": business_id(conn)})
    if not reply.get("ok"):
        raise ActionRefused(reply.get("code", "refused"), reply.get("error", "refused"))
    return reply


def connect_executor(
    conn: sqlite3.Connection, socket_path: Path
) -> list[dict[str, Any]]:
    """Record *socket_path* as this business's executor once it answers; return its open requests.

    The socket's directory must belong to another OS user: an executor run under the business's
    own identity would hold its write credential where the agent's user can read it."""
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
    tmp.write_text(json.dumps({"socket": str(socket_path)}), encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)
    return reply["requests"]


def propose(
    conn: sqlite3.Connection, commitment_id: str, *, subject: str, body: str
) -> dict[str, Any]:
    """Submit a draft reply to *commitment_id*'s pending customer reschedule for approval."""
    try:
        proposal = draft_proposal(conn, commitment_id, subject=subject, body=body)
    except DraftRefused as exc:
        raise ActionRefused("ledger_refused", str(exc)) from None
    proposal.pop("business_id")
    return _call(conn, proposal)


def pending(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """The executor's open requests for this business, oldest first."""
    return _call(conn, {"op": "pending"})["requests"]


def review(conn: sqlite3.Connection, request_id: str) -> Review:
    reply = _call(conn, {"op": "status", "request_id": request_id})
    digest = hashlib.sha256(canonical_json(reply["action"]).encode("utf-8")).hexdigest()
    if digest != reply["action_hash"]:
        raise ActionRefused(
            "integrity",
            "the executor's action does not match its own hash; do not approve",
        )
    try:
        context = ledger_context(conn, reply["action"]["commitment_id"])
    except DraftRefused:
        context = None
    return Review(request=reply, action_hash=digest, context=context)


def approvable(rv: Review) -> None:
    """Refuse, before any passphrase is used, what an approval could not stand on."""
    state = rv.request["state"]
    if state != "proposed":
        detail = f"; {rv.request['result']}" if rv.request.get("result") else ""
        raise ActionRefused(
            state
            if state in ("rejected", "superseded", "executed")
            else "not_awaiting_approval",
            f"{rv.request['request_id']} is not awaiting approval (state {state}{detail})",
        )
    if not rv.ledger_current:
        raise ActionRefused(
            "stale",
            "the ledger changed since this draft was proposed; it cannot be approved."
            " A new proposal is needed",
        )


def approve(
    conn: sqlite3.Connection, rv: Review, operator: str, passphrase: str
) -> dict[str, Any]:
    """Approve exactly the reviewed action (its hash computed on this side).  ``execute`` runs it."""
    approvable(rv)
    return _call(
        conn,
        {
            "op": "approve",
            "request_id": rv.request["request_id"],
            "action_hash": rv.action_hash,
            "operator": operator,
            "passphrase": passphrase,
        },
    )


def execute(conn: sqlite3.Connection, request_id: str) -> dict[str, Any]:
    """Run an approved request against the ledger as it stands now."""
    action = _call(conn, {"op": "status", "request_id": request_id})["action"]
    try:
        basis = ledger_basis(conn, action["commitment_id"])
    except DraftRefused as exc:
        raise ActionRefused(
            "stale", f"{exc}; the approved draft no longer applies"
        ) from None
    return _call(conn, {"op": "execute", "request_id": request_id, "basis": basis})


def reject(
    conn: sqlite3.Connection,
    request_id: str,
    operator: str,
    passphrase: str,
    reason: str,
) -> dict[str, Any]:
    return _call(
        conn,
        {
            "op": "reject",
            "request_id": request_id,
            "operator": operator,
            "passphrase": passphrase,
            "reason": reason,
        },
    )
