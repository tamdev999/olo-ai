"""What the executor reads of the ledger about a recorded action, now: whether the ledger still
supports it (``drift``: at approval and at execution) and what the operator is shown of it
(``context``).

A request for a commitment (a draft, a move, a reply) is checked against that commitment's
fingerprint, the customer's verified address and the email the reply answers; a confirming
reply whose move was made, against the ledger showing that move; a clarification asking which
appointment an email recorded on none of them is about (``email`` in the action, no
commitment), against ``olo.clarify_action``: the email still open and unrecorded, every
appointment it names unchanged and still the customer's eligible one.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any, Optional

from olo.draft_action import (
    DraftRefused,
    customer_email,
    ledger_basis,
    ledger_context,
    reply_drift,
)
from olo.executor import protocol, reschedule
from olo.executor.config import LedgerUnavailable

if TYPE_CHECKING:
    from olo.executor.server import Executor


def subject(action: dict[str, Any]) -> str:
    """What one action is about, for the journal's one-at-a-time rules: its commitment, or for
    a clarification the email it answers."""
    return action.get("commitment_id") or action["email"]


def drift(ex: Executor, action: dict[str, Any]) -> Optional[str]:
    """Why the ledger no longer supports *action* (read now), or None when it does: the
    commitment's fingerprint must be the one proposed, and, for a reply, the recipient still
    the customer's one verified address.  (A move's event and its slot are in the
    fingerprint: any new revision of the event changes it.)"""
    if "email" in action:
        from olo.clarify_action import clarify_drift

        def unsettled(conn: sqlite3.Connection) -> Optional[str]:
            why = clarify_drift(conn, action, mailbox=ex.cfg.mailbox)
            return None if why is None else f" ({why})"

        return ex._read(unsettled)
    after = reschedule.after_move(ex, action)

    def check(conn: sqlite3.Connection) -> Optional[str]:
        try:
            if after:
                from olo.calendar_action import move_confirmed

                why = move_confirmed(conn, action)
                if why:
                    return f" ({why})"
            elif ledger_basis(conn, action["commitment_id"]) != action["basis"]:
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


def context(ex: Executor, action: dict[str, Any]) -> dict[str, Any]:
    """What the operator is shown about the action's commitment, read from the ledger now
    (``context`` None: the commitment is gone, or ``ledger_error`` says why it was not read)."""
    move = action.get("operation") == protocol.MOVE_OPERATION

    def read(conn: sqlite3.Connection) -> tuple[Optional[dict[str, Any]], str]:
        if "email" in action:
            from olo.clarify_action import clarify_context, clarify_drift

            return (clarify_context(conn, action),
                    clarify_drift(conn, action, mailbox=ex.cfg.mailbox) or "")
        try:
            ctx = ledger_context(conn, action["commitment_id"])
        except DraftRefused:
            return None, ""
        if move:
            return ctx, ""
        return ctx, reply_drift(conn, action, mailbox=ex.cfg.mailbox) or ""

    try:
        ctx, moved = ex._read(read)
    except LedgerUnavailable as exc:
        return {"context": None, "ledger_current": False, "ledger_error": str(exc)}
    if ctx is not None and ctx.get("clarify"):
        return {"context": ctx, "source_drift": moved, "ledger_current": not moved}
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
