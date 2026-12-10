"""Asking which appointment: an email the ledger recorded on none of the customer's (context-first).

A verified customer with more than one eligible upcoming appointment who asks for a change
naming none of them is recorded on none (``olo.ledger._sole_appointment``): the email stays an
open unresolved match, never a guess.  The context-first agent may ask them which one they mean
(docs/olo/m4/CONTEXT_FIRST.md).  This module is what that question is built from and checked
against, read from the ledger by the executor and by the agent's tools:

- ``unrecorded_request``: the email is still the customer's open change request on no
  appointment;
- ``eligible``: the appointments it could be about (the ledger's own eligibility);
- ``clarify_proposal``: the reply's fields: the customer's one verified address, their own
  Gmail thread (``draft_action.reply_to_message``: received, addressed to the business alone,
  resolved to them, still in the mailbox), and a ``basis`` fingerprinting the email's standing
  and every appointment named;
- ``clarify_drift`` and ``clarify_context``: the same read again, for approval, execution and
  the operator's view.

Nothing here binds the email to an appointment or writes the ledger.  The customer's answer is
an email like any other: ingestion matches it (by the appointment's date they name, as
``_find_matches`` does) or an operator resolves it, and only then can a move be proposed, by
the ordinary path with every check.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Optional

from olo.draft_action import (
    DraftRefused,
    Mailbox,
    business_id,
    customer_email,
    ledger_basis,
    reply_to_message,
)

__all__ = ["clarify_context", "clarify_drift", "clarify_proposal", "eligible",
           "unrecorded_message", "unrecorded_request"]

_EMAIL = "email.content"


def unrecorded_request(conn: sqlite3.Connection, doc: str) -> dict[str, Any]:
    """``{"contact_id", "occurred_at"}`` of the open unresolved change request *doc* (a Gmail
    message's ledger id) naming no appointment, or DraftRefused."""
    row = conn.execute(
        "SELECT contact_id, event_type, event_json FROM unresolved_matches"
        " WHERE source_doc_id=? AND resolved_at IS NULL ORDER BY id DESC LIMIT 1",
        (doc,)).fetchone()
    if row is None:
        raise DraftRefused("the email is not an open unresolved request in the ledger (it was"
                           " recorded on an appointment, or an operator settled it)")
    event = json.loads(row[2])
    if (event.get("action") != "request_change" or event.get("actor_role") != "customer"
            or row[1] != "meeting" or event.get("business_key")):
        raise DraftRefused("only a customer's change request naming no appointment is asked"
                           " about")
    if conn.execute("SELECT 1 FROM commitment_versions WHERE source_doc_id=? LIMIT 1",
                    (doc,)).fetchone():
        raise DraftRefused("the email is recorded on an appointment")
    return {"contact_id": row[0], "occurred_at": event.get("occurred_at")}


def eligible(conn: sqlite3.Connection, contact_id: str, occurred_at: Optional[str]) -> list[str]:
    """The customer's appointments a request sent at *occurred_at* could be about."""
    from olo.ledger import eligible_appointments

    return [cid for cid, kind in eligible_appointments(conn, contact_id, occurred_at)
            if kind == "meeting"]


def unrecorded_message(conn: sqlite3.Connection, contact_id: str, doc: str) -> Optional[dict]:
    """The customer's email *doc*, recorded on no commitment, as the ledger holds it now (their
    authored words), or None when it cannot be read as theirs."""
    from olo.agent_context import MAX_REQUEST_MESSAGE_CHARS
    from olo.commitments import message_doc_id
    from olo.signal_content import PREP_READY, load_prepared_signal

    rows = conn.execute(
        "SELECT r.source, r.signal_id, s.payload FROM signal_resolution r JOIN signals s"
        "   ON s.source = r.source AND s.external_id = r.signal_id"
        " WHERE r.contact_id = ? AND r.identity_status = 'resolved'"
        "   AND r.commitment_status = 'unresolved' AND s.kind = ?",
        (contact_id, _EMAIL)).fetchall()
    found = [(src, sid) for src, sid, payload in rows
             if message_doc_id(_EMAIL, json.loads(payload), src, sid) == doc]
    if len(found) != 1:
        return None
    prep = load_prepared_signal(conn, *found[0])
    text = prep.authored_text.strip()
    if prep.status != PREP_READY or prep.actor_role != "customer" or not text:
        return None
    return {"source": doc, "sent_at": prep.occurred_at, "author": "customer",
            "text": text[:MAX_REQUEST_MESSAGE_CHARS],
            "truncated": len(text) > MAX_REQUEST_MESSAGE_CHARS}


def _basis(conn: sqlite3.Connection, doc: str, appointments: list[str]) -> str:
    standing = conn.execute(
        "SELECT id FROM unresolved_matches WHERE source_doc_id=? AND resolved_at IS NULL"
        " ORDER BY id DESC LIMIT 1", (doc,)).fetchone()
    return hashlib.sha256(json.dumps(
        {"email": doc, "open": standing[0] if standing else None,
         "appointments": {cid: ledger_basis(conn, cid) for cid in sorted(appointments)}},
        sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def clarify_proposal(
    conn: sqlite3.Connection,
    doc: str,
    *,
    contact_id: str,
    appointments: list[str],
    subject: str,
    body: str,
    mailbox: Optional[Mailbox],
) -> dict[str, Any]:
    """The fields of a reply to the customer's email *doc* asking which of *appointments*
    they mean (``protocol.clarify`` validates them), or DraftRefused."""
    found = unrecorded_request(conn, doc)
    if found["contact_id"] != contact_id:
        raise DraftRefused("the email is not this customer's")
    pool = eligible(conn, contact_id, found["occurred_at"])
    if len(pool) < 2:
        raise DraftRefused(f"the customer has {len(pool)} eligible upcoming appointment(s) now:"
                           " there is no choice to ask about")
    strangers = [a for a in appointments if a not in pool]
    if strangers or len(set(appointments)) < 2:
        raise DraftRefused("a clarification names two or more of this customer's own eligible"
                           " upcoming appointments, and nothing else")
    recipient = customer_email(conn, contact_id)
    reply = reply_to_message(conn, contact_id, doc, recipient=recipient, subject=subject,
                             mailbox=mailbox)
    return {
        "business_id": business_id(conn),
        "contact_id": contact_id,
        "email": doc,
        "appointments": list(appointments),
        "basis": _basis(conn, doc, appointments),
        "recipient": recipient,
        "subject": subject,
        "body": body,
        "thread_id": reply["thread_id"],
        "reply": reply,
    }


def clarify_drift(conn: sqlite3.Connection, action: dict[str, Any], *,
                  mailbox: Optional[Mailbox]) -> Optional[str]:
    """Why the ledger no longer supports the clarification *action* (read now), or None."""
    try:
        now = clarify_proposal(conn, action["email"], contact_id=action["contact_id"],
                               appointments=action["appointments"], subject=action["subject"],
                               body=action["body"], mailbox=mailbox)
    except DraftRefused as exc:
        return str(exc)
    if now["recipient"] != action["recipient"]:
        return "the customer's verified address changed"
    if now["basis"] != action["basis"]:
        return "an appointment it names changed, or the email's standing did"
    if now["reply"] != action["reply"]:
        return "the customer's message to answer changed"
    return None


def clarify_context(conn: sqlite3.Connection, action: dict[str, Any]) -> dict[str, Any]:
    """What the operator is shown beside a clarification: the customer, each appointment it
    names as the ledger holds it now, and whether every check an approval makes holds."""
    from olo.ledger import get_current_state

    try:
        recipient = customer_email(conn, action["contact_id"])
    except DraftRefused:
        recipient = ""
    named = []
    for cid in action["appointments"]:
        state = get_current_state(conn, cid) or {}
        named.append({"commitment_id": cid, "status": state.get("status"),
                      "start": state.get("scheduled_start"),
                      "date": state.get("scheduled_date"),
                      "type": state.get("event_type"),
                      "owner_is_customer": state.get("contact_id") == action["contact_id"]})
    return {"clarify": True, "recipient": recipient, "appointments": named}
