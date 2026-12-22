"""olo/verified_reply.py — a reply to a customer's own email, checked against what Olo stored.

Reads olo.db; holds no credential and sends nothing.  The executor (``olo.executor``) uses it
on a read-only connection to the ledger, so no fact a reply depends on comes from a client.

* ``business_id`` — the business this olo.db is bound to.
* ``customer_email`` — the customer's one verified, unrevoked, undisputed email address.
* ``reply_to_message`` — the ``reply`` (threading) for answering the customer's Gmail message
  in its own thread, or ``DraftRefused``: the message must have come from the executor's
  configured business ``Mailbox`` (its ingestion source); its sender must be the customer's
  verified address and its signal resolved to the same customer; it must be addressed ``To``
  that mailbox alone with no ``Cc`` (independent audit B8), and not trashed, spammed, a draft
  or deleted (by its labels or the mailbox state, audit B9); it must carry a well-formed
  Message-ID, and the reply keeps its subject.  ``In-Reply-To``/``References`` come from the
  message's own headers as ingestion stored them.
* ``reply_drift`` — why an approved reply's ``reply`` no longer holds (read now), or None.

No side effects at import time.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Optional

from olo.executor.protocol import GMAIL_ID, MAX_REFERENCES, is_msg_id

__all__ = [
    "DraftRefused",
    "Mailbox",
    "business_id",
    "customer_email",
    "reply_drift",
    "reply_to_message",
]

_GMAIL_DOC = "gmail:"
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


def _rows(conn: sqlite3.Connection) -> sqlite3.Cursor:
    """A cursor yielding ``sqlite3.Row`` (the caller's connection is left as it is)."""
    cur = conn.cursor()
    cur.row_factory = sqlite3.Row
    return cur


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
    contact_id: str,
    message_id: str,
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
    _check_sender(conn, contact_id, row, payload, recipient, mailbox)
    thread = payload.get("thread_id") or ""
    if not GMAIL_ID.fullmatch(thread):
        raise DraftRefused(f"the customer's email is in thread {thread!r}, not a Gmail thread")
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
        raise DraftRefused(_keeps_subject(conn, row, payload))
    return {
        "mode": "thread",
        "source": row["source"],
        "message_id": message_id,
        "thread_id": thread,
        "in_reply_to": msg_id,
        "references": [*chain, msg_id],
    }


def _keeps_subject(conn: sqlite3.Connection, row: sqlite3.Row, payload: dict[str, Any]) -> str:
    """Why another subject is refused.  The stored one is named, unless the owner purged the
    message: then it was compared and is told to no one (Fable's A26)."""
    from olo.purges import as_read

    subject, _ = as_read(conn, row["source"], row["external_id"], "email.content",
                         row["subject"], payload)
    if subject is None and row["subject"]:
        return "a reply in the customer's thread keeps its subject, and the owner purged that one"
    return ("a reply in the customer's thread keeps its subject: propose"
            f" 'Re: {_REPLY_PREFIX.sub('', subject or '').strip()}'")


def reply_to_message(
    conn: sqlite3.Connection,
    contact_id: str,
    doc: str,
    *,
    recipient: str,
    subject: str,
    mailbox: Optional[Mailbox],
) -> dict[str, Any]:
    """The ``reply`` to customer *contact_id*'s own Gmail message *doc* (its ledger id,
    ``gmail:<message id>``), or DraftRefused (module docstring)."""
    if not doc.startswith(_GMAIL_DOC):
        raise DraftRefused("the customer's email did not come through the business's Gmail")
    return _gmail_reply(conn, contact_id, doc[len(_GMAIL_DOC):], recipient, subject, mailbox)


def _check_sender(
    conn: sqlite3.Connection,
    contact_id: str,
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
    if resolved is None or tuple(resolved) != ("resolved", contact_id):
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
    """Why *action*'s ``reply`` no longer holds (read now), or None: a reply in the customer's
    thread is checked again as ``reply_to_message`` checked it when it was proposed, and must
    come out the same; a reply in a new thread answers no stored message."""
    reply = action.get("reply")
    if reply is None:
        return None  # recorded before replies were bound; the Gmail writer refuses those
    if reply.get("mode") != "thread":
        return None
    try:
        now = reply_to_message(
            conn,
            action["contact_id"],
            _GMAIL_DOC + str(reply.get("message_id") or ""),
            recipient=action["recipient"],
            subject=action["subject"],
            mailbox=mailbox,
        )
    except DraftRefused as exc:
        return str(exc)
    return None if now == reply else "the customer's message to answer changed"
