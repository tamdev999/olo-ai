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
* ``completed_request`` — the other thing a reply may answer: the customer's
  request that the ledger's latest confirmed version carried out (the
  business's change of the Calendar event, as Calendar ingestion recorded
  it, to the date and time the customer asked for, with no other
  confirmation between).  A request is answered at most twice: an
  acknowledgement while it is pending, and a confirmation once the ledger
  shows the change made.  Both go through the same recipient, threading
  and provenance checks, and the executor's one-draft-per-ledger-state
  rule; neither rests on a client's word.
* ``draft_proposal`` — the action's fields: business, verified customer,
  commitment, basis, the customer's one verified email address, subject,
  body and ``reply`` (``reply_target``).
* ``reply_target`` — what the draft answers (independent audit G4): the
  customer message that made the *pending* request (or, for a
  confirmation, the completed one), never the confirmed version's thread.  A request that came by Gmail is answered in its Gmail
  thread, with ``In-Reply-To``/``References`` from that message's own
  headers as ingestion stored them, or refused: it must have come from the
  executor's configured business ``Mailbox`` (its ingestion source), its
  sender must be the customer's verified address, its signal resolved to
  the same customer, addressed ``To`` that mailbox alone with no ``Cc``
  (audit B8), not trashed, spammed, a draft or deleted (by its labels or
  the mailbox state, audit B9), with a well-formed Message-ID and a subject
  the reply keeps.  A request with no
  email behind it (a calendar move, a non-Gmail source with no thread) is
  answered in a new conversation, said so to the operator.  Nothing is
  invented: a request that names a Gmail thread whose message the ledger
  does not hold is refused.
* ``ledger_context`` — what the operator is shown about the commitment.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Optional

from olo.executor.protocol import (
    GMAIL_ID,
    MAX_REFERENCES,
    canonical_json,
    instant,
    is_msg_id,
)
from olo.ledger import (
    PROVIDER_SOURCE_KINDS,
    STATUS_RESCHEDULE_PENDING,
    STATUS_SCHEDULED,
    get_current_state,
    utc_instant,
)

if TYPE_CHECKING:
    from olo.request_window import Period

__all__ = [
    "DraftRefused",
    "Mailbox",
    "business_id",
    "carried_out",
    "completed_period",
    "completed_request",
    "customer_email",
    "draft_proposal",
    "ledger_basis",
    "ledger_context",
    "pending_reschedule",
    "reply_drift",
    "reply_target",
]

_GMAIL_DOC = "gmail:"
_EPOCH = datetime.min.replace(tzinfo=UTC)
_REPLY_PREFIX = re.compile(r"^\s*((re|fwd?|aw|sv)\s*:\s*)+", re.IGNORECASE)


class DraftRefused(ValueError):
    """The ledger does not support this draft."""


@dataclass(frozen=True)
class Mailbox:
    """The business mailbox an executor drafts replies for (its configuration, never a
    client's): its address, and the ingestion source its mail is read from (``gmail_<alias>``)."""

    account: str
    source: str


#: Gmail labels of a message that is not in the mailbox as received mail.
_GONE_LABELS = ("TRASH", "SPAM", "DRAFT")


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
        "completed": _completed_view(conn, state),
        "basis": ledger_basis(conn, commitment_id),
        "recipient": recipient,
    }


def _completed_view(
    conn: sqlite3.Connection, state: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """The request the latest confirmed version carried out, as the operator is shown it."""
    try:
        done = completed_request(conn, state)
    except DraftRefused:
        return None
    if done is None:
        return None
    return {
        "requested": done["proposed_date"],
        "asked_at": done["occurred_at"],
        "version": state["version"],
        "made_at": state["occurred_at"],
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


def _base_subject(subject: str) -> str:
    """A subject as Gmail threads by it: without reply/forward prefixes, whitespace collapsed."""
    return " ".join(_REPLY_PREFIX.sub("", subject).split()).casefold()


def _new_thread(why: str) -> dict[str, Any]:
    return {"mode": "new_thread", "why": why}


def _rows(conn: sqlite3.Connection) -> sqlite3.Cursor:
    """A cursor yielding ``sqlite3.Row`` (the caller's connection is left as it is)."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    return cur


def _pending_version(
    conn: sqlite3.Connection, state: dict[str, Any]
) -> Optional[sqlite3.Row]:
    return (
        _rows(conn)
        .execute(
            "SELECT thread_id, source_doc_id, source_kind FROM commitment_versions"
            " WHERE commitment_id=? AND source_doc_id=?",
            (state["id"], state["pending_source_doc_id"]),
        )
        .fetchone()
    )


def completed_request(
    conn: sqlite3.Connection, state: dict[str, Any]
) -> Optional[sqlite3.Row]:
    """The customer's request that the ledger's latest confirmed version carried out, or None.

    That is: the latest confirmed version is the business's change of the Calendar event, as
    ingested from Calendar; the customer's latest request was made after the confirmed version
    before it (so it was pending, and nothing else answered it); and the event is now on the
    date it asked for, at the time it gave (the ledger's, or the one its email wrote with the
    date) or, for a request naming a period instead of a date, within that period.  A change
    that does not match the request raises DraftRefused: what the business did is not what the
    customer asked for, and a confirmation would say otherwise."""
    found = _carried_out(conn, state)
    if found is None:
        return None
    request, before = found
    if request["proposed_date"] is None:  # a period, not a date: the change must fall in it
        from olo.calendar_action import period_kept

        period_kept(conn, state, request, before)
        return request
    if request["proposed_date"] != state["scheduled_date"]:
        raise DraftRefused(
            f"the business moved the event to {state['scheduled_date']}, not the"
            f" {request['proposed_date']} the customer asked for: answer them in Gmail yourself"
        )
    _same_time(conn, state, request)
    return request


def completed_period(conn: sqlite3.Connection, state: dict[str, Any]) -> Optional[Period]:
    """The period, its part of the day included, that the request ``completed_request`` finds
    asked for, when it named a period rather than a date; else None.  DraftRefused as
    ``completed_request`` when the change falls outside its days."""
    found = _carried_out(conn, state)
    if found is None or found[0]["proposed_date"] is not None:
        return None
    from olo.calendar_action import period_kept

    return period_kept(conn, state, *found)


def carried_out(conn: sqlite3.Connection, state: dict[str, Any]) -> Optional[sqlite3.Row]:
    """The customer's request the ledger's latest confirmed version answered (the business's
    Calendar change after it, nothing confirmed between), with no check of where the event
    went: for a slot the business agent chose, which the operator approved (context-first)."""
    found = _carried_out(conn, state)
    return found[0] if found is not None else None


def _carried_out(
    conn: sqlite3.Connection, state: dict[str, Any]
) -> Optional[tuple[sqlite3.Row, Optional[str]]]:
    """The customer's request the latest confirmed version answered, before any check of where
    the event now is, and where the appointment was confirmed when they asked (None if
    nowhere); None when that version answered no request of theirs."""
    if not (
        state.get("status") == STATUS_SCHEDULED
        and state.get("pending_action") is None
        and state.get("actor_role") == "business"
        and state.get("action") == "confirm_change"
        and state.get("source_kind") in PROVIDER_SOURCE_KINDS
    ):
        return None
    rows = (
        _rows(conn)
        .execute(
            "SELECT version, actor_role, action, proposed_date, proposed_start, is_confirmed,"
            " thread_id, source_doc_id, source_kind, occurred_at, confirmed_start"
            " FROM commitment_versions"
            " WHERE commitment_id=?",
            (state["id"],),
        )
        .fetchall()
    )
    rows.sort(key=lambda r: (utc_instant(r["occurred_at"]) or _EPOCH, r["version"]))
    at = next(i for i, r in enumerate(rows) if r["version"] == state["version"])
    asked = next(
        (i for i in range(at - 1, -1, -1) if not rows[i]["is_confirmed"]), None
    )
    if asked is None:
        return None
    request = rows[asked]
    if (request["actor_role"], request["action"]) != ("customer", "request_change"):
        return None
    if any(r["is_confirmed"] for r in rows[asked + 1 : at]):
        return None  # another confirmed change came after the request: that one answered it
    earlier = [r for r in rows[:asked] if r["is_confirmed"]]
    return request, earlier[-1]["confirmed_start"] if earlier else None


def _same_time(
    conn: sqlite3.Connection, state: dict[str, Any], request: sqlite3.Row
) -> None:
    """The event's new start is at the time the customer's request gave, if it gave one."""
    from olo.calendar_action import emailed_times

    now = instant(state.get("scheduled_start"))
    asked = instant(request["proposed_start"])
    if asked is not None:
        if now != asked:
            raise DraftRefused(
                f"the business moved the event to {state.get('scheduled_start')}, not the"
                f" {request['proposed_start']} the customer asked for"
            )
        return
    said = emailed_times(
        conn, state["id"], request["source_doc_id"], request["proposed_date"]
    )
    if not said:
        return  # the request gave the date alone
    if None in said or len(said) > 1:
        raise DraftRefused(
            "the customer's email gives no single definite time for that date, so the new"
            " slot cannot be checked against it: answer them in Gmail yourself"
        )
    (want,) = said
    if now is None or now.timetz().replace(tzinfo=None) != want:
        raise DraftRefused(
            f"the business moved the event to {state.get('scheduled_start')}, not the"
            f" {want:%H:%M} the customer asked for in their email"
        )


def reply_target(
    conn: sqlite3.Connection,
    state: dict[str, Any],
    *,
    recipient: str,
    subject: str,
    mailbox: Optional[Mailbox],
    chosen: str = "",
) -> dict[str, Any]:
    """The ``reply`` of a draft to *state*'s pending reschedule, or to the request the ledger's
    latest version carried out (``completed_request``; ``carried_out`` for a confirmation of a
    slot the business agent chose, *chosen* "agent"); see the module docstring.  DraftRefused
    says why no safe reply can be built."""
    email_request = (
        state.get("pending_actor_role") == "customer"
        and state.get("pending_action") == "request_change"
        and state.get("pending_source_doc_id")
    )
    if email_request:
        version = _pending_version(conn, state)
        if version is None:
            raise DraftRefused("the customer's request has no ledger version")
        return _answer(conn, state, version, recipient, subject, mailbox)
    if state.get("revision_date"):
        return _new_thread(
            "the customer moved the calendar event; there is no email to answer, so the"
            " reply starts a new conversation"
        )
    done = carried_out(conn, state) if chosen == "agent" else completed_request(conn, state)
    if done is not None:
        return _answer(conn, state, done, recipient, subject, mailbox)
    raise DraftRefused("there is no customer request to answer")


def _answer(
    conn: sqlite3.Connection,
    state: dict[str, Any],
    version: sqlite3.Row,
    recipient: str,
    subject: str,
    mailbox: Optional[Mailbox],
) -> dict[str, Any]:
    """The reply to the customer's request recorded as *version*."""
    doc, thread = version["source_doc_id"], version["thread_id"] or ""
    if doc.startswith(_GMAIL_DOC):
        return _gmail_reply(
            conn, state, doc[len(_GMAIL_DOC) :], thread, recipient, subject, mailbox
        )
    if GMAIL_ID.fullmatch(thread):
        raise DraftRefused(
            f"the customer's request names Gmail thread {thread}, but the ledger holds no"
            " Gmail message for it: a reply cannot be put in that thread"
        )
    return _new_thread(
        f"the customer's request ({version['source_kind']}) did not come through the"
        " business's Gmail: the reply starts a new conversation"
    )


def _gmail_source(conn: sqlite3.Connection, message_id: str) -> sqlite3.Row:
    """The one ``email.content`` signal of Gmail message *message_id*."""
    rows = (
        _rows(conn)
        .execute(
            "SELECT source, external_id, payload, subject FROM signals"
            " WHERE kind='email.content' AND json_extract(payload, '$.message_id')=?",
            (message_id,),
        )
        .fetchall()
    )
    if not rows:
        raise DraftRefused(
            f"the customer's email (Gmail message {message_id}) has no stored headers: a reply"
            " cannot be threaded"
        )
    if len(rows) > 1:
        raise DraftRefused(
            f"Gmail message {message_id} was ingested {len(rows)} times (from"
            f" {', '.join(sorted({r['source'] for r in rows}))}): its mailbox is ambiguous"
        )
    return rows[0]


def _gmail_reply(
    conn: sqlite3.Connection,
    state: dict[str, Any],
    message_id: str,
    version_thread: str,
    recipient: str,
    subject: str,
    mailbox: Optional[Mailbox],
) -> dict[str, Any]:
    if not GMAIL_ID.fullmatch(message_id):
        raise DraftRefused(
            f"the customer's email has a malformed Gmail id {message_id!r}"
        )
    if mailbox is None:
        raise DraftRefused(
            "the executor is not configured with the business mailbox (gmail.account and"
            " gmail.source): a reply in the customer's Gmail thread cannot be checked"
        )
    row = _gmail_source(conn, message_id)
    if row["source"] != mailbox.source:
        raise DraftRefused(
            f"the customer's email came from mailbox source {row['source']!r}, not the"
            f" business mailbox's ({mailbox.source!r})"
        )
    payload = json.loads(row["payload"])
    _check_sender(conn, state, row, payload, recipient, mailbox)
    thread = payload.get("thread_id") or ""
    if not GMAIL_ID.fullmatch(thread) or (version_thread and version_thread != thread):
        raise DraftRefused(
            f"the customer's email is in thread {thread!r}, which is not a Gmail thread or not"
            f" the request's ({version_thread!r})"
        )
    msg_id = (payload.get("rfc822_message_id") or "").strip()
    if not is_msg_id(msg_id):
        raise DraftRefused(
            "the customer's email has no well-formed Message-ID: a reply cannot be threaded"
        )
    refs = payload.get("references") or []
    if not isinstance(refs, list) or not all(
        isinstance(r, str) and is_msg_id(r) for r in refs
    ):
        raise DraftRefused("the customer's email has malformed References")
    chain = [r for r in dict.fromkeys(refs) if r != msg_id][-(MAX_REFERENCES - 1) :]
    if _base_subject(subject) != _base_subject(row["subject"] or ""):
        raise DraftRefused(
            "a reply in the customer's thread keeps its subject: propose"
            f" 'Re: {_REPLY_PREFIX.sub('', row['subject'] or '').strip()}'"
        )
    return {
        "mode": "thread",
        "source": row["source"],
        "message_id": message_id,
        "thread_id": thread,
        "in_reply_to": msg_id,
        "references": [*chain, msg_id],
    }


def reply_to_message(
    conn: sqlite3.Connection,
    contact_id: str,
    doc: str,
    *,
    recipient: str,
    subject: str,
    mailbox: Optional[Mailbox],
) -> dict[str, Any]:
    """The ``reply`` to the customer's own Gmail message *doc* (its ledger id), checked as a
    reply to a pending request's email is (``_gmail_reply``), for an email recorded on no
    commitment (``olo.clarify_action``)."""
    if not doc.startswith(_GMAIL_DOC):
        raise DraftRefused("the customer's email did not come through the business's Gmail")
    return _gmail_reply(conn, {"contact_id": contact_id}, doc[len(_GMAIL_DOC):], "",
                        recipient, subject, mailbox)


def _check_sender(
    conn: sqlite3.Connection,
    state: dict[str, Any],
    row: sqlite3.Row,
    payload: dict[str, Any],
    recipient: str,
    mailbox: Mailbox,
) -> None:
    """The email is the customer's own, received, addressed To the business mailbox alone
    with no Cc, and still in the mailbox (not trashed, spammed, a draft or deleted)."""
    if payload.get("direction") != "received":
        raise DraftRefused("the request's email was not received from the customer")
    labels = payload.get("label_ids")
    labels = labels if isinstance(labels, list) else ["unreadable labels"]
    gone = [g for g in labels if g in _GONE_LABELS or g == "unreadable labels"]
    if gone:
        raise DraftRefused(
            f"the customer's email was stored as {', '.join(gone)}: it is not received mail"
        )
    senders = [_addr(a) for a in payload.get("from") or []]
    if len(senders) != 1 or senders[0] != recipient.casefold():
        raise DraftRefused(
            "the request's email is not from the customer's one verified address"
        )
    to = [_addr(a) for a in payload.get("to") or []]
    cc = [_addr(a) for a in payload.get("cc") or []]
    if len(to) + len(cc) != 1:
        raise DraftRefused(
            f"the customer's email went to {len(to) + len(cc)} recipients: a reply to the"
            " customer alone would drop them, so answer it in Gmail yourself"
        )
    if cc or to[0] != mailbox.account.casefold():
        raise DraftRefused(
            "the customer's email was not addressed To the business mailbox alone (it went"
            " to someone else, the business only copied or blind-copied): a reply to the"
            " customer alone would drop them, so answer it in Gmail yourself"
        )
    resolved = conn.execute(
        "SELECT identity_status, contact_id FROM signal_resolution"
        " WHERE signal_id=? AND source=?",
        (row["external_id"], row["source"]),
    ).fetchone()
    if resolved is None or tuple(resolved) != ("resolved", state["contact_id"]):
        raise DraftRefused("the request's email is not resolved to this customer")
    mailbox = conn.execute(
        "SELECT state FROM gmail_message_state WHERE source=? AND message_id=?",
        (row["source"], payload.get("message_id")),
    ).fetchone()
    if mailbox is not None and mailbox[0] != "active":
        raise DraftRefused(f"the customer's email is in {mailbox[0]} now")


def _addr(entry: Any) -> str:
    return str(entry.get("email", "") if isinstance(entry, dict) else "").casefold()


def reply_drift(
    conn: sqlite3.Connection, action: dict[str, Any], *, mailbox: Optional[Mailbox]
) -> Optional[str]:
    """Why the ledger no longer supports *action*'s ``reply`` (read now), or None."""
    if "reply" not in action:
        return (
            None  # recorded before replies were bound; the Gmail writer refuses those
        )
    state = get_current_state(conn, action["commitment_id"])
    if state is None:
        return "the commitment is gone"
    try:
        now = reply_target(
            conn,
            state,
            recipient=action["recipient"],
            subject=action["subject"],
            mailbox=mailbox,
            chosen=str(action.get("chosen") or ""),
        )
    except DraftRefused as exc:
        return str(exc)
    return (
        None if now == action["reply"] else "the customer's message to answer changed"
    )


def draft_proposal(
    conn: sqlite3.Connection,
    commitment_id: str,
    *,
    subject: str,
    body: str,
    mailbox: Optional[Mailbox],
) -> dict[str, Any]:
    """The action's fields for a draft reply to *commitment_id*'s pending reschedule (built by
    the executor from the ledger, the subject and the body; ``protocol.draft`` validates them)."""
    state = get_current_state(conn, commitment_id)
    if state is None:
        raise DraftRefused(f"no commitment {commitment_id}")
    if not pending_reschedule(state) and completed_request(conn, state) is None:
        raise DraftRefused(
            f"commitment {commitment_id} has no pending customer reschedule, and its latest"
            f" change is not one a customer asked for (status {state.get('status')})"
        )
    recipient = customer_email(conn, state["contact_id"])
    reply = reply_target(
        conn, state, recipient=recipient, subject=subject, mailbox=mailbox
    )
    return {
        "business_id": business_id(conn),
        "contact_id": state["contact_id"],
        "commitment_id": commitment_id,
        "basis": ledger_basis(conn, commitment_id),
        "recipient": recipient,
        "subject": subject,
        "body": body,
        "thread_id": reply.get("thread_id", ""),
        "reply": reply,
    }
