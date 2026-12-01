"""olo/draft_action.py — the ledger's side of the first action: a draft reply to a pending reschedule.

Reads olo.db (the business's ledger) and builds what the executor
(``olo.executor``) does; it holds no credential and executes nothing.  The
executor runs it itself, on a read-only connection to the ledger, which the
ledger owner's identity owns and neither the executor nor the business
agent can write: no ledger fact an action depends on comes from a client.

* ``ledger_basis`` — the fingerprint of a commitment's authoritative state:
  its latest ledger version number (confirmed or not) and its whole current
  state.  Any new version, request, confirmation or cancellation changes it.
  The executor computes it when the draft is proposed (it is part of the
  approved action), again at approval and again immediately before
  execution, and refuses if it differs.
* ``pending_reschedule`` — the precondition: the customer has asked to move
  the commitment and the business has not answered (a calendar move awaiting
  re-acceptance, or a customer's ``request_change`` newer than the last
  confirmed version).
* ``draft_proposal`` — the action's fields: business, verified customer,
  commitment, basis, the customer's one verified email address, Gmail
  thread, subject and body.
* ``ledger_context`` — what the operator is shown about the commitment.
"""

from __future__ import annotations

import hashlib
import sqlite3
from typing import Any, Optional

from olo.executor.protocol import canonical_json, is_gmail_thread_id
from olo.ledger import STATUS_RESCHEDULE_PENDING, STATUS_SCHEDULED, get_current_state

__all__ = [
    "DraftRefused",
    "business_id",
    "customer_email",
    "draft_proposal",
    "ledger_basis",
    "ledger_context",
    "pending_reschedule",
]


class DraftRefused(ValueError):
    """The ledger does not support this draft."""


def _latest_version(conn: sqlite3.Connection, commitment_id: str) -> Optional[int]:
    return conn.execute(
        "SELECT MAX(version) FROM commitment_versions WHERE commitment_id=?",
        (commitment_id,),
    ).fetchone()[0]


def ledger_basis(conn: sqlite3.Connection, commitment_id: str) -> str:
    """SHA-256 of the commitment's latest version number and its current state."""
    state = get_current_state(conn, commitment_id)
    if state is None:
        raise DraftRefused(f"no commitment {commitment_id}")
    latest = _latest_version(conn, commitment_id)
    return hashlib.sha256(
        canonical_json({"latest_version": latest, "state": state}).encode("utf-8")
    ).hexdigest()


def pending_reschedule(state: dict[str, Any]) -> bool:
    if state.get("status") == STATUS_RESCHEDULE_PENDING:
        return True
    return (
        state.get("status") == STATUS_SCHEDULED
        and state.get("pending_action") == "request_change"
        and state.get("pending_actor_role") == "customer"
    )


def ledger_context(conn: sqlite3.Connection, commitment_id: str) -> dict[str, Any]:
    """What the operator is shown about the commitment, read from the ledger now (``recipient``:
    the customer's verified address now, or None when there is no single one)."""
    state = get_current_state(conn, commitment_id)
    if state is None:
        raise DraftRefused(f"no commitment {commitment_id}")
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
        "requested": state["revision_date"] or state["pending_proposed_date"],
        "requested_start": state["revision_start"] or state["pending_proposed_start"],
        "requested_by": state["pending_actor_role"]
        or ("customer" if state["revision_date"] else None),
        "requested_at": state["pending_occurred_at"],
        "confirmed_version": state["version"],
        "latest_version": _latest_version(conn, commitment_id),
        "pending_reschedule": pending_reschedule(state),
        "basis": ledger_basis(conn, commitment_id),
        "recipient": recipient,
    }


def business_id(conn: sqlite3.Connection) -> str:
    """The business this olo.db is bound to."""
    row = conn.execute(
        "SELECT value FROM olo_bindings WHERE name='business_id'"
    ).fetchone()
    if row is None:
        raise DraftRefused("this profile is bound to no business")
    return row[0]


def customer_email(conn: sqlite3.Connection, contact_id: str) -> str:
    """The customer's one verified, unrevoked, undisputed email address, or DraftRefused."""
    rows = conn.execute(
        "SELECT DISTINCT identifier_value FROM contact_identifiers"
        " WHERE contact_id=? AND identifier_type='email' AND revoked_at IS NULL",
        (contact_id,),
    ).fetchall()
    if len(rows) != 1:
        raise DraftRefused(
            f"customer {contact_id} has {len(rows)} email addresses; a draft needs exactly one"
        )
    disputed = conn.execute(
        "SELECT 1 FROM identifier_conflicts WHERE identifier_type='email'"
        " AND identifier_value=? AND resolved_contact_id IS NULL",
        (rows[0][0],),
    ).fetchone()
    if disputed:
        raise DraftRefused("the customer's address is claimed by more than one contact")
    return rows[0][0]


def _reply_thread(state: dict[str, Any]) -> str:
    """The customer's Gmail thread to reply in, or "" (a new thread) when the ledger's thread id
    is not a Gmail one (calendar-sourced versions, synthetic sources)."""
    thread = state.get("thread_id") or ""
    return thread if is_gmail_thread_id(thread) else ""


def draft_proposal(
    conn: sqlite3.Connection,
    commitment_id: str,
    *,
    subject: str,
    body: str,
    thread_id: Optional[str] = None,
) -> dict[str, Any]:
    """The action's fields for a draft reply to *commitment_id*'s pending reschedule (built by
    the executor from the ledger, the subject and the body; ``protocol.draft`` validates them)."""
    state = get_current_state(conn, commitment_id)
    if state is None:
        raise DraftRefused(f"no commitment {commitment_id}")
    if not pending_reschedule(state):
        raise DraftRefused(
            f"commitment {commitment_id} has no pending customer reschedule "
            f"(status {state.get('status')})"
        )
    return {
        "business_id": business_id(conn),
        "contact_id": state["contact_id"],
        "commitment_id": commitment_id,
        "basis": ledger_basis(conn, commitment_id),
        "recipient": customer_email(conn, state["contact_id"]),
        "subject": subject,
        "body": body,
        "thread_id": thread_id if thread_id is not None else _reply_thread(state),
    }
