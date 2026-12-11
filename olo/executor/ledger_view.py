"""What the executor reads of the ledger about a recorded action, now: the commitment's
fingerprint (``basis``), whether the ledger still supports the action (``drift``: at approval
and at execution) and what the operator is shown of it (``context``).

An action for a commitment is checked against that commitment's fingerprint; a reply, also
against the customer's verified address and, in the customer's thread, against the message it
answers (``olo.verified_reply.reply_drift``).
"""

from __future__ import annotations

import hashlib
import sqlite3
from typing import TYPE_CHECKING, Any, Optional

from olo.executor import protocol
from olo.executor.config import LedgerUnavailable
from olo.ledger import get_current_state
from olo.verified_reply import DraftRefused, customer_email, reply_drift

if TYPE_CHECKING:
    from olo.executor.server import Executor


def _latest_version(conn: sqlite3.Connection, commitment_id: str) -> Optional[int]:
    return conn.execute(
        "SELECT MAX(version) FROM commitment_versions WHERE commitment_id=?",
        (commitment_id,),
    ).fetchone()[0]


def ledger_basis(conn: sqlite3.Connection, commitment_id: str) -> str:
    """SHA-256 of the commitment's latest version number and its whole current state: any new
    version, revision, confirmation or cancellation changes it."""
    state = get_current_state(conn, commitment_id)
    if state is None:
        raise DraftRefused(f"no commitment {commitment_id}")
    latest = _latest_version(conn, commitment_id)
    return hashlib.sha256(
        protocol.canonical_json({"latest_version": latest, "state": state}).encode("utf-8")
    ).hexdigest()


def subject(action: dict[str, Any]) -> str:
    """What one action is about, for the journal's one-at-a-time rules: its commitment."""
    return action["commitment_id"]


def drift(ex: Executor, action: dict[str, Any]) -> Optional[str]:
    """Why the ledger no longer supports *action* (read now), or None when it does: the
    commitment's fingerprint must be the one proposed, and, for a reply, the recipient still
    the customer's one verified address and the message it answers still one it may answer.
    (A move's event and its slot are in the fingerprint: any new revision of the event changes
    it.)"""

    def check(conn: sqlite3.Connection) -> Optional[str]:
        try:
            if ledger_basis(conn, action["commitment_id"]) != action["basis"]:
                return ""
            if action.get("operation") == protocol.MOVE_OPERATION:
                return None
            if customer_email(conn, action["contact_id"]) != action["recipient"]:
                return " (the customer's verified address changed)"
            moved = reply_drift(conn, action, mailbox=ex.cfg.mailbox)
            if moved:
                return f" ({moved})"
        except DraftRefused as exc:
            return f" ({exc})"
        return None

    return ex._read(check)


def _commitment(conn: sqlite3.Connection, commitment_id: str) -> Optional[dict[str, Any]]:
    """The commitment as the operator is shown it, read now (``recipient``: the customer's
    verified address now, or None when there is no single one); None when it is gone."""
    state = get_current_state(conn, commitment_id)
    if state is None:
        return None
    try:
        recipient: Optional[str] = customer_email(conn, state["contact_id"])
    except DraftRefused:
        recipient = None
    return {
        "customer": state["contact_id"],
        "commitment": state["business_key"] or commitment_id,
        "type": state["event_type"],
        "status": state["status"],
        "in_force": state["scheduled_date"] or state["withdrawn_date"],
        "confirmed_version": state["version"],
        "latest_version": _latest_version(conn, commitment_id),
        "basis": ledger_basis(conn, commitment_id),
        "recipient": recipient,
    }


def context(ex: Executor, action: dict[str, Any]) -> dict[str, Any]:
    """What the operator is shown about the action's commitment, read from the ledger now
    (``context`` None: the commitment is gone, or ``ledger_error`` says why it was not read)."""
    move = action.get("operation") == protocol.MOVE_OPERATION

    def read(conn: sqlite3.Connection) -> tuple[Optional[dict[str, Any]], str]:
        ctx = _commitment(conn, action["commitment_id"])
        if ctx is None or move:
            return ctx, ""
        return ctx, reply_drift(conn, action, mailbox=ex.cfg.mailbox) or ""

    try:
        ctx, moved = ex._read(read)
    except LedgerUnavailable as exc:
        return {"context": None, "ledger_current": False, "ledger_error": str(exc)}
    # Current only when every check an approval makes holds now, the customer's email
    # the reply answers included (audit B10).
    return {
        "context": ctx,
        "source_drift": moved,
        "ledger_current": ctx is not None
        and ctx["basis"] == action["basis"]
        and (move or ctx["recipient"] == action["recipient"])
        and not moved,
    }
