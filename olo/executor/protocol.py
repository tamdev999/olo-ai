"""The executor's wire protocol: ten closed request shapes, validated before anything else runs.

One request per connection: a single JSON object of at most ``MAX_FRAME`` bytes,
newline-terminated.  Each operation has an exact key set; unknown keys, wrong
types, over-long strings, control characters and malformed identifiers are
refused.  Nothing in a request names a file, a command, code, a Gmail API
method or a scope: the only effects an executor can have are the three operations
below, on the content the operator approved.

A proposal names only the commitment and the text (``propose``), or the commitment
and, for a move, the start time the customer asked for when neither the ledger nor their
email states one with the date (``propose_move``), or both a move and the reply confirming
it, approved together (``propose_reschedule``).  Everything else in the
action (business, customer, recipient, the ledger fingerprint and the
``reply``: which customer message the draft answers, in which Gmail thread,
with which ``In-Reply-To``/``References``, or an explicit new conversation)
is read by the executor from the ledger itself and validated here (``draft``, ``move``)
before it is recorded and hashed; an execution carries no ledger state at all.

Stdlib only: the executor runs from a root-owned copy of the ``olo`` package
with ``python -I``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

#: The only action this executor performs: a Gmail draft (never sent) replying to a
#: customer's pending reschedule request.
OPERATION = "gmail.draft_reply"
#: The second: move a Calendar event the business organises to the slot its customer asked for
#: (ACTION_BOUNDARY §10).  Never sends mail.
MOVE_OPERATION = "calendar.move_event"
#: The schema of a move action.
MOVE_SCHEMA_VERSION = 1
#: The third: send the reply confirming a move, once the ledger shows the move made
#: (ACTION_BOUNDARY §11).  Only ever approved together with its move.
SEND_OPERATION = "gmail.send_reply"
SEND_SCHEMA_VERSION = 1
#: Everything an approved reschedule (a move with its confirming reply) does, as the business
#: agent is told it and as a reply promising more is refused (ACTION_BOUNDARY §11.1).
RESCHEDULE_EFFECTS = (
    "Approving it does exactly two things: Olo moves the event in the business's Calendar, and"
    " Google notifies no one of it (sendUpdates=none); then Olo sends the customer this one"
    " reply. Nothing else is sent or done: no invitation, calendar update, reminder, call, text"
    " or other message, so the reply must promise none."
)
#: 2: the action carries ``reply`` (M4 batch 6).  Requests recorded with 1 stay readable.
SCHEMA_VERSION = 2
MAX_FRAME = 64 * 1024
#: Most characters of the business agent's basis and rationale shown with a proposal.
MAX_NOTE = 8000

_BUSINESS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_CONTACT = re.compile(r"cid_[0-9a-f]{20,32}")
_COMMITMENT = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_REQUEST = re.compile(r"req_[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_OPERATOR = re.compile(r"[a-z0-9_.-]{1,64}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
_THREAD = re.compile(r"[0-9a-f]{0,32}")
_GMAIL_ID = re.compile(r"[0-9a-f]{1,32}")  # a Gmail message or thread id
_GMAIL_DOC = re.compile(r"gmail:[0-9a-f]{1,32}")  # the ledger's id of a Gmail message
#: The most appointments one clarification names.
MAX_ASKED = 6
#: A Gmail message or thread id: lowercase hex.
GMAIL_ID = re.compile(r"[0-9a-f]{1,32}")
#: An RFC 5322 msg-id as Olo accepts one: angle brackets around printable ASCII with one "@",
#: no space, no brackets inside, so a header built from it cannot be split or extended.
MSG_ID = re.compile(r"<[!-;=?-~]{1,250}>")
#: The References a reply carries at most (the customer's message last).
MAX_REFERENCES = 20
#: Where the ledger's customer email came from: the Gmail ingestion source's name.
_SOURCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")
_SUBJECT_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
#: An RFC 2047 encoded-word (``=?charset?B|Q?text?=``).
_ENCODED_WORD = re.compile(r"=\?[^?\s]*\?[BbQq]\?[^?\s]*\?=")
_BODY_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
#: A Google calendar id (an address, or ``…@group.calendar.google.com``) and an event id.
CALENDAR_ID = re.compile(r"[A-Za-z0-9._%+@-]{1,255}")
EVENT_ID = re.compile(r"[A-Za-z0-9_-]{1,1024}")
#: An IANA time zone name, or none.
_TIME_ZONE = re.compile(r"(?:[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+){0,2})?")
#: A start time the customer named: 24-hour HH:MM, or none.
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_START_TIME = re.compile(r"(?:(?:[01][0-9]|2[0-3]):[0-5][0-9])?")


def is_gmail_thread_id(value: str) -> bool:
    """A Gmail ``threadId`` (lowercase hex) or "" for a new thread."""
    return bool(_THREAD.fullmatch(value))


def is_msg_id(value: str) -> bool:
    """An RFC 5322 ``msg-id`` Olo will put in a header (exactly one "@", nothing else odd)."""
    return bool(MSG_ID.fullmatch(value)) and value.count("@") == 1


class ProtocolError(ValueError):
    """A request the executor refuses to interpret."""


def canonical_json(obj: Any) -> str:
    """Key-sorted, compact, UTF-8 JSON: the bytes the action hash covers."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _text(
    value: Any, name: str, pattern: re.Pattern[str] | None = None, *, max_len: int = 256
) -> str:
    if not isinstance(value, str) or len(value) > max_len:
        raise ProtocolError(
            f"{name}: expected a string of at most {max_len} characters"
        )
    if pattern is not None and not pattern.fullmatch(value):
        raise ProtocolError(f"{name}: malformed")
    return value


@dataclass(frozen=True)
class Reply:
    """What the draft answers.  ``thread``: the customer's Gmail message ``message_id``
    (ingested from ``source``), in ``thread_id``, with ``in_reply_to`` its Message-ID and
    ``references`` the chain ending with it.  ``new_thread``: no customer email to answer
    (``why`` says so to the operator); the draft starts a conversation."""

    mode: str
    why: str = ""
    source: str = ""
    message_id: str = ""
    thread_id: str = ""
    in_reply_to: str = ""
    references: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        if self.mode == "new_thread":
            return {"mode": "new_thread", "why": self.why}
        return {
            "mode": "thread",
            "source": self.source,
            "message_id": self.message_id,
            "thread_id": self.thread_id,
            "in_reply_to": self.in_reply_to,
            "references": list(self.references),
        }


@dataclass(frozen=True)
class Draft:
    """What the operator approves: who, which commitment at which ledger state, the exact text
    and which customer message it answers."""

    business_id: str
    contact_id: str
    commitment_id: str
    basis: str  # ledger fingerprint the proposal was made against
    recipient: str
    subject: str
    body: str
    reply: Reply

    def action(self, request_id: str) -> dict[str, Any]:
        return {
            "schema": SCHEMA_VERSION,
            "operation": OPERATION,
            "request_id": request_id,
            "business_id": self.business_id,
            "contact_id": self.contact_id,
            "commitment_id": self.commitment_id,
            "basis": self.basis,
            "recipient": self.recipient,
            "subject": self.subject,
            "body": self.body,
            "thread_id": self.reply.thread_id,
            "reply": self.reply.as_dict(),
        }

    def action_hash(self, request_id: str) -> str:
        """SHA-256 over the complete action (SECURITY_REQUIREMENTS §1); the request id is its
        idempotency key."""
        return hashlib.sha256(
            canonical_json(self.action(request_id)).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class Propose:
    """A draft reply the business agent asks for; the executor fills in the rest from the ledger."""

    business_id: str
    commitment_id: str
    subject: str
    body: str


def instant(value: Any) -> datetime | None:
    """An RFC 3339 date-time with an offset, as an aware datetime; else None."""
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


@dataclass(frozen=True)
class Slot:
    """Where an event is: a start and an end, exact instants with offsets, in order."""

    start: str
    end: str

    def as_dict(self) -> dict[str, str]:
        return {"start": self.start, "end": self.end}


@dataclass(frozen=True)
class Move:
    """What the operator approves for a move: which event, from where to where, and the ledger
    state it was proposed on.  Everything is read from the ledger (``olo.calendar_action``)."""

    business_id: str
    contact_id: str
    commitment_id: str
    basis: str
    calendar_id: str
    event_id: str
    time_zone: str
    source: Slot
    to: Slot
    #: The request sending the reply that confirms this move, approved with it ("" for none).
    confirmation: str = ""
    #: For a slot Olo chose within the period a customer asked for: the slot with the
    #: business's buffers around it, which must still be free when the move is made.
    clear: Optional[Slot] = None

    def action(self, request_id: str) -> dict[str, Any]:
        linked = {"confirmation": self.confirmation} if self.confirmation else {}
        if self.clear is not None:
            linked["clear"] = self.clear.as_dict()
        return linked | {
            "schema": MOVE_SCHEMA_VERSION,
            "operation": MOVE_OPERATION,
            "request_id": request_id,
            "business_id": self.business_id,
            "contact_id": self.contact_id,
            "commitment_id": self.commitment_id,
            "basis": self.basis,
            "calendar_id": self.calendar_id,
            "event_id": self.event_id,
            "time_zone": self.time_zone,
            "from": self.source.as_dict(),
            "to": self.to.as_dict(),
        }

    def action_hash(self, request_id: str) -> str:
        return hashlib.sha256(
            canonical_json(self.action(request_id)).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class Send:
    """The reply confirming a move, sent once the ledger shows the move made: a draft reply's
    fields, the move request it follows (``after``), the customer request it answers (its
    source document and the date it asked for) and the slot the ledger must then hold."""

    draft: Draft
    after: str
    answers: str
    asked: str
    slot: Slot
    #: "agent" when the business agent chose the slot among those Olo listed free
    #: (``FindSlots``): the send then needs the ledger to show this request carried out at
    #: this slot, not the date or period a grammar read from the request (context-first).
    chosen: str = ""

    @property
    def business_id(self) -> str:
        return self.draft.business_id

    @property
    def basis(self) -> str:
        return self.draft.basis

    def action(self, request_id: str) -> dict[str, Any]:
        return self.draft.action(request_id) | {
            "schema": SEND_SCHEMA_VERSION,
            "operation": SEND_OPERATION,
            "after": self.after,
            "answers": self.answers,
            "asked": self.asked,
            "slot": self.slot.as_dict(),
        } | ({"chosen": self.chosen} if self.chosen else {})

    def action_hash(self, request_id: str) -> str:
        return hashlib.sha256(
            canonical_json(self.action(request_id)).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class SendReply:
    """A reply Olo sends once it is approved, moving nothing (context-first: a clarification,
    or an answer): a draft reply's fields and the customer email it answers.  Unlike ``Send``
    it follows no move, so one approval of these bytes is the whole decision."""

    draft: Draft
    answers: str

    @property
    def business_id(self) -> str:
        return self.draft.business_id

    @property
    def basis(self) -> str:
        return self.draft.basis

    def action(self, request_id: str) -> dict[str, Any]:
        return self.draft.action(request_id) | {
            "schema": SEND_SCHEMA_VERSION,
            "operation": SEND_OPERATION,
            "answers": self.answers,
        }

    def action_hash(self, request_id: str) -> str:
        return hashlib.sha256(
            canonical_json(self.action(request_id)).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class Clarify:
    """A reply Olo sends once it is approved, asking which appointment the customer means: the
    answer to an email the ledger recorded on none of the customer's appointments
    (``email``, its ledger id), naming some of them (``appointments``).  Its ``basis``
    fingerprints those appointments and the email's standing; it has no commitment."""

    business_id: str
    contact_id: str
    email: str
    appointments: tuple[str, ...]
    basis: str
    recipient: str
    subject: str
    body: str
    reply: Reply

    def action(self, request_id: str) -> dict[str, Any]:
        return {
            "schema": SEND_SCHEMA_VERSION,
            "operation": SEND_OPERATION,
            "request_id": request_id,
            "business_id": self.business_id,
            "contact_id": self.contact_id,
            "email": self.email,
            "appointments": list(self.appointments),
            "basis": self.basis,
            "recipient": self.recipient,
            "subject": self.subject,
            "body": self.body,
            "thread_id": self.reply.thread_id,
            "reply": self.reply.as_dict(),
            "answers": self.email,
        }

    def action_hash(self, request_id: str) -> str:
        return hashlib.sha256(
            canonical_json(self.action(request_id)).encode("utf-8")
        ).hexdigest()


def pair_hash(move_hash: str, send_hash: str) -> str:
    """What one approval of a reschedule binds: the move's action hash and its reply's."""
    return hashlib.sha256(f"{move_hash}:{send_hash}".encode("ascii")).hexdigest()


@dataclass(frozen=True)
class ProposeReschedule:
    """A move and the reply confirming it, for one approval: the move's start time as for
    ``propose_move``, the reply's subject and body as for ``propose``."""

    business_id: str
    commitment_id: str
    start_time: str
    subject: str
    body: str


@dataclass(frozen=True)
class RescheduleSlot:
    """The business agent asks which slot Olo would move an appointment to, for a customer who
    asked for a period ("next week") rather than a date: read-only, nothing is proposed."""

    business_id: str
    commitment_id: str


@dataclass(frozen=True)
class FindSlots:
    """The business agent asks which slots, from *first_day* to *last_day* in the business's
    time zone, the appointment could move to: free in Calendar now and allowed by the
    business's scheduling rules, its current slot excluded.  Read-only (context-first)."""

    business_id: str
    commitment_id: str
    first_day: str
    last_day: str


@dataclass(frozen=True)
class BusinessRules:
    """The business agent reads the scheduling rules the executor enforces.  Read-only."""

    business_id: str


@dataclass(frozen=True)
class ProposeRescheduleTo:
    """A move to the slot the business agent chose among those ``FindSlots`` listed, and the
    reply confirming it, for one approval.  *note* is the agent's basis and rationale and the
    critic's verdict, shown to the operator; it is not part of what is approved."""

    business_id: str
    commitment_id: str
    start: str
    subject: str
    body: str
    note: str


@dataclass(frozen=True)
class ProposeReplyNoted:
    """A reply the context-first agent proposes (a clarification, or an answer that moves
    nothing), filled in from the ledger as ``Propose`` is and recorded as a ``SendReply``: Olo
    sends it once approved.  *note* is the agent's basis and rationale and the critic's
    verdict, shown to the operator; it is not part of what is approved."""

    business_id: str
    commitment_id: str
    subject: str
    body: str
    note: str


@dataclass(frozen=True)
class ProposeClarifyNoted:
    """The context-first agent's question to a customer whose email the ledger recorded on
    none of their appointments (*source_doc_id*): which of *appointments* they mean.  Recorded
    as a ``Clarify`` the executor builds from the ledger; *note* as for ``ProposeReplyNoted``."""

    business_id: str
    contact_id: str
    source_doc_id: str
    appointments: tuple[str, ...]
    subject: str
    body: str
    note: str


@dataclass(frozen=True)
class ProposeMove:
    """A Calendar move the business agent asks for: the commitment, and the start time the
    customer asked for when neither the ledger nor their email states one ("" otherwise)."""

    business_id: str
    commitment_id: str
    start_time: str


@dataclass(frozen=True)
class Approve:
    business_id: str
    request_id: str
    action_hash: str
    operator: str
    passphrase: str


@dataclass(frozen=True)
class Execute:
    business_id: str
    request_id: str


@dataclass(frozen=True)
class Reject:
    business_id: str
    request_id: str
    operator: str
    passphrase: str
    reason: str


@dataclass(frozen=True)
class Reconcile:
    """An operator asks the executor to read the outbox again for a request in
    ``reconciliation_required`` and record what it verifies (never a new write)."""

    business_id: str
    request_id: str
    operator: str
    passphrase: str


@dataclass(frozen=True)
class ReconcileSent:
    """An operator records a confirming reply as sent from what they saw in the business
    mailbox's Sent folder, which the executor's ``gmail.compose`` grant cannot read: the message
    Gmail answered this request's own send with (``message_id``), in the customer's thread
    (``thread_id``), and how they verified it (``reason``).  Never a new send."""

    business_id: str
    request_id: str
    operator: str
    passphrase: str
    message_id: str
    thread_id: str
    reason: str


@dataclass(frozen=True)
class Close:
    """An operator ends a request whose outcome could not be determined, without claiming what
    the provider holds: ``closed_unresolved`` (a draft may exist; a later ``reconcile`` that
    finds it still records it)."""

    business_id: str
    request_id: str
    operator: str
    passphrase: str
    reason: str


@dataclass(frozen=True)
class Status:
    business_id: str
    request_id: str


@dataclass(frozen=True)
class Pending:
    """The business's requests still open: proposed, approved or claimed."""

    business_id: str


Request = (
    Propose
    | ProposeMove
    | ProposeReschedule
    | RescheduleSlot
    | FindSlots
    | BusinessRules
    | ProposeRescheduleTo
    | ProposeReplyNoted
    | ProposeClarifyNoted
    | Approve
    | Reject
    | Execute
    | Reconcile
    | ReconcileSent
    | Close
    | Status
    | Pending
)


def _subject(value: Any) -> str:
    """A subject every writer stores, and every mail reader shows, exactly as approved: a
    header parser drops leading and trailing whitespace and decodes an encoded-word, so a
    subject with either is refused before anyone approves it (audit B7D)."""
    subject = _text(value, "subject", max_len=200)
    if _SUBJECT_CONTROL.search(subject) or len(subject.splitlines()) > 1:
        raise ProtocolError("subject: control characters or line breaks")
    if subject != subject.strip():
        raise ProtocolError(
            "subject: leading or trailing whitespace does not survive in a mail header"
        )
    if _ENCODED_WORD.search(subject):
        raise ProtocolError(
            "subject: '=?…?=' is an encoded-word, which a mail reader would decode"
        )
    return subject


def _body(value: Any) -> str:
    body = _text(value, "body", max_len=10_000)
    if _BODY_CONTROL.search(body):
        raise ProtocolError("body: control characters")
    return body


def _propose(d: dict) -> Propose:
    return Propose(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        subject=_subject(d["subject"]),
        body=_body(d["body"]),
    )


def reply(d: Any) -> Reply:
    """A ``reply`` read from the ledger, validated: every header value it will become is one
    well-formed token, so nothing from an email can add or split a header."""
    if not isinstance(d, dict):
        raise ProtocolError("reply: expected an object")
    if d.get("mode") == "new_thread":
        if set(d) != {"mode", "why"}:
            raise ProtocolError("reply: unexpected keys")
        why = _text(d["why"], "reply.why", max_len=300)
        if not why.strip() or _SUBJECT_CONTROL.search(why):
            raise ProtocolError("reply.why: one non-empty line")
        return Reply("new_thread", why=why)
    keys = {"mode", "source", "message_id", "thread_id", "in_reply_to", "references"}
    if d.get("mode") != "thread" or set(d) != keys:
        raise ProtocolError(
            "reply: mode must be thread or new_thread, with its exact keys"
        )
    refs = d["references"]
    if not isinstance(refs, list) or not 1 <= len(refs) <= MAX_REFERENCES:
        raise ProtocolError(f"reply.references: 1..{MAX_REFERENCES} message ids")
    in_reply_to = _text(d["in_reply_to"], "reply.in_reply_to", max_len=252)
    for ref in (in_reply_to, *refs):
        if not isinstance(ref, str) or not is_msg_id(ref):
            raise ProtocolError("reply: a malformed Message-ID")
    if refs[-1] != in_reply_to or len(set(refs)) != len(refs):
        raise ProtocolError("reply.references must end with in_reply_to, once each")
    return Reply(
        "thread",
        source=_text(d["source"], "reply.source", _SOURCE),
        message_id=_text(d["message_id"], "reply.message_id", GMAIL_ID),
        thread_id=_text(d["thread_id"], "reply.thread_id", GMAIL_ID),
        in_reply_to=in_reply_to,
        references=tuple(refs),
    )


def draft(d: dict) -> Draft:
    """The action's fields (built by the executor from the ledger and the proposal), validated."""
    answer = reply(d["reply"])
    if _text(d["thread_id"], "thread_id", _THREAD) != answer.thread_id:
        raise ProtocolError("thread_id must be the reply's thread")
    return Draft(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        contact_id=_text(d["contact_id"], "contact_id", _CONTACT),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        basis=_text(d["basis"], "basis", _HEX64),
        recipient=_text(d["recipient"], "recipient", _EMAIL, max_len=254),
        subject=_subject(d["subject"]),
        body=_body(d["body"]),
        reply=answer,
    )


def _slot(value: Any, what: str) -> Slot:
    if not isinstance(value, dict) or set(value) != {"start", "end"}:
        raise ProtocolError(f"{what}: a start and an end")
    begins, ends = instant(value["start"]), instant(value["end"])
    if begins is None or ends is None or ends <= begins:
        raise ProtocolError(f"{what}: two exact instants with offsets, in order")
    return Slot(
        _text(value["start"], what, max_len=40), _text(value["end"], what, max_len=40)
    )


def move(d: dict, *, confirmation: str = "") -> Move:
    """A move's fields (built by the executor from the ledger), validated; *confirmation* is
    the request sending the reply approved with it."""
    source, to = _slot(d["from"], "from"), _slot(d["to"], "to")
    if (instant(source.start), instant(source.end)) == (
        instant(to.start),
        instant(to.end),
    ):
        raise ProtocolError("the move goes nowhere")
    clear = _slot(d["clear"], "clear") if d.get("clear") is not None else None
    if clear is not None:
        held = [instant(v) for v in (clear.start, to.start, to.end, clear.end)]
        if held != sorted(held):  # type: ignore[type-var]  # _slot checked each instant
            raise ProtocolError("clear: must hold the slot it keeps clear")
    return Move(
        clear=clear,
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        contact_id=_text(d["contact_id"], "contact_id", _CONTACT),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        basis=_text(d["basis"], "basis", _HEX64),
        calendar_id=_text(d["calendar_id"], "calendar_id", CALENDAR_ID, max_len=255),
        event_id=_text(d["event_id"], "event_id", EVENT_ID, max_len=1024),
        time_zone=_text(d["time_zone"], "time_zone", _TIME_ZONE, max_len=64),
        source=source,
        to=to,
        confirmation=_text(confirmation, "confirmation", _REQUEST)
        if confirmation
        else "",
    )


def send(d: dict, *, after: str) -> Send:
    """The confirming reply's fields (built by the executor from the ledger), validated."""
    chosen = d.get("chosen", "")
    if chosen not in ("", "agent"):
        raise ProtocolError("chosen must be '' or 'agent'")
    return Send(
        draft=draft(d),
        after=_text(after, "after", _REQUEST),
        answers=_text(d["answers"], "answers", max_len=200),
        asked=_text(d["asked"], "asked", _DATE),
        slot=_slot(d["slot"], "slot"),
        chosen=chosen,
    )


def send_reply(d: dict) -> SendReply:
    """A standalone reply's fields (built by the executor from the ledger), validated."""
    return SendReply(draft=draft(d), answers=_text(d["answers"], "answers", max_len=200))


def clarify(d: dict) -> Clarify:
    """A clarification's fields (built by the executor from the ledger), validated."""
    answer = reply(d["reply"])
    if answer.mode != "thread":
        raise ProtocolError("a clarification is sent only in the customer's own thread")
    return Clarify(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        contact_id=_text(d["contact_id"], "contact_id", _CONTACT),
        email=_text(d["email"], "email", _GMAIL_DOC),
        appointments=_appointment_ids(d["appointments"]),
        basis=_text(d["basis"], "basis", _HEX64),
        recipient=_text(d["recipient"], "recipient", _EMAIL, max_len=254),
        subject=_subject(d["subject"]),
        body=_body(d["body"]),
        reply=answer,
    )


def _instant_text(value: Any, what: str) -> str:
    text = _text(value, what, max_len=40)
    if instant(text) is None:
        raise ProtocolError(f"{what} must be an instant with its offset")
    return text


def _find_slots(d: dict) -> FindSlots:
    return FindSlots(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        first_day=_text(d["first_day"], "first_day", _DATE),
        last_day=_text(d["last_day"], "last_day", _DATE),
    )


def _propose_reply_noted(d: dict) -> ProposeReplyNoted:
    return ProposeReplyNoted(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        subject=_subject(d["subject"]),
        body=_body(d["body"]),
        note=_text(d["note"], "note", max_len=MAX_NOTE),
    )


def _appointment_ids(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not 2 <= len(value) <= MAX_ASKED:
        raise ProtocolError(f"appointments: a list of 2 to {MAX_ASKED} commitment ids")
    ids = tuple(_text(v, "appointments", _COMMITMENT) for v in value)
    if len(set(ids)) != len(ids):
        raise ProtocolError("appointments: each one once")
    return ids


def _propose_clarify_noted(d: dict) -> ProposeClarifyNoted:
    return ProposeClarifyNoted(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        contact_id=_text(d["contact_id"], "contact_id", _CONTACT),
        source_doc_id=_text(d["source_doc_id"], "source_doc_id", _GMAIL_DOC),
        appointments=_appointment_ids(d["appointments"]),
        subject=_subject(d["subject"]),
        body=_body(d["body"]),
        note=_text(d["note"], "note", max_len=MAX_NOTE),
    )


def _propose_reschedule_to(d: dict) -> ProposeRescheduleTo:
    return ProposeRescheduleTo(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        start=_instant_text(d["start"], "start"),
        subject=_subject(d["subject"]),
        body=_body(d["body"]),
        note=_text(d["note"], "note", max_len=MAX_NOTE),
    )


def _propose_reschedule(d: dict) -> ProposeReschedule:
    return ProposeReschedule(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        start_time=_text(d["start_time"], "start_time", _START_TIME, max_len=5),
        subject=_subject(d["subject"]),
        body=_body(d["body"]),
    )


def _propose_move(d: dict) -> ProposeMove:
    return ProposeMove(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        start_time=_text(d["start_time"], "start_time", _START_TIME, max_len=5),
    )


def _approve(d: dict) -> Approve:
    return Approve(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        request_id=_text(d["request_id"], "request_id", _REQUEST),
        action_hash=_text(d["action_hash"], "action_hash", _HEX64),
        operator=_text(d["operator"], "operator", _OPERATOR),
        passphrase=_text(d["passphrase"], "passphrase", max_len=1024),
    )


def _reason(d: dict) -> str:
    reason = _text(d["reason"], "reason", max_len=500)
    if not reason.strip() or _SUBJECT_CONTROL.search(reason):
        raise ProtocolError("reason: one non-empty line")
    return reason


def _close(d: dict) -> Close:
    return Close(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        request_id=_text(d["request_id"], "request_id", _REQUEST),
        operator=_text(d["operator"], "operator", _OPERATOR),
        passphrase=_text(d["passphrase"], "passphrase", max_len=1024),
        reason=_reason(d),
    )


def _reject(d: dict) -> Reject:
    reason = _reason(d)
    return Reject(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        request_id=_text(d["request_id"], "request_id", _REQUEST),
        operator=_text(d["operator"], "operator", _OPERATOR),
        passphrase=_text(d["passphrase"], "passphrase", max_len=1024),
        reason=reason,
    )


def _execute(d: dict) -> Execute:
    return Execute(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        request_id=_text(d["request_id"], "request_id", _REQUEST),
    )


def _reconcile(d: dict) -> Reconcile:
    return Reconcile(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        request_id=_text(d["request_id"], "request_id", _REQUEST),
        operator=_text(d["operator"], "operator", _OPERATOR),
        passphrase=_text(d["passphrase"], "passphrase", max_len=1024),
    )


def _reconcile_sent(d: dict) -> ReconcileSent:
    return ReconcileSent(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        request_id=_text(d["request_id"], "request_id", _REQUEST),
        operator=_text(d["operator"], "operator", _OPERATOR),
        passphrase=_text(d["passphrase"], "passphrase", max_len=1024),
        message_id=_text(d["message_id"], "message_id", _GMAIL_ID),
        thread_id=_text(d["thread_id"], "thread_id", _GMAIL_ID),
        reason=_reason(d),
    )


def _status(d: dict) -> Status:
    return Status(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        request_id=_text(d["request_id"], "request_id", _REQUEST),
    )


#: op -> (exact keys besides "op", parser)
_SHAPES = {
    "propose": (
        frozenset({"business_id", "commitment_id", "subject", "body"}),
        _propose,
    ),
    "propose_move": (
        frozenset({"business_id", "commitment_id", "start_time"}),
        _propose_move,
    ),
    "reschedule_slot": (
        frozenset({"business_id", "commitment_id"}),
        lambda d: RescheduleSlot(
            _text(d["business_id"], "business_id", _BUSINESS),
            _text(d["commitment_id"], "commitment_id", _COMMITMENT),
        ),
    ),
    "propose_reschedule": (
        frozenset({"business_id", "commitment_id", "start_time", "subject", "body"}),
        _propose_reschedule,
    ),
    "find_slots": (
        frozenset({"business_id", "commitment_id", "first_day", "last_day"}),
        _find_slots,
    ),
    "business_rules": (
        frozenset({"business_id"}),
        lambda d: BusinessRules(_text(d["business_id"], "business_id", _BUSINESS)),
    ),
    "propose_reschedule_to": (
        frozenset({"business_id", "commitment_id", "start", "subject", "body", "note"}),
        _propose_reschedule_to,
    ),
    "propose_reply_noted": (
        frozenset({"business_id", "commitment_id", "subject", "body", "note"}),
        _propose_reply_noted,
    ),
    "propose_clarify_noted": (
        frozenset({"business_id", "contact_id", "source_doc_id", "appointments", "subject",
                   "body", "note"}),
        _propose_clarify_noted,
    ),
    "approve": (
        frozenset(
            {"business_id", "request_id", "action_hash", "operator", "passphrase"}
        ),
        _approve,
    ),
    "reject": (
        frozenset({"business_id", "request_id", "operator", "passphrase", "reason"}),
        _reject,
    ),
    "execute": (frozenset({"business_id", "request_id"}), _execute),
    "reconcile": (
        frozenset({"business_id", "request_id", "operator", "passphrase"}),
        _reconcile,
    ),
    "reconcile_sent": (
        frozenset(
            {
                "business_id",
                "request_id",
                "operator",
                "passphrase",
                "message_id",
                "thread_id",
                "reason",
            }
        ),
        _reconcile_sent,
    ),
    "close": (
        frozenset({"business_id", "request_id", "operator", "passphrase", "reason"}),
        _close,
    ),
    "status": (frozenset({"business_id", "request_id"}), _status),
    "pending": (
        frozenset({"business_id"}),
        lambda d: Pending(_text(d["business_id"], "business_id", _BUSINESS)),
    ),
}


def parse(frame: bytes) -> Request:
    """One validated request from one frame, or ProtocolError."""
    if len(frame) > MAX_FRAME:
        raise ProtocolError("request too large")
    try:
        data = json.loads(frame.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("not a JSON object") from exc
    if not isinstance(data, dict):
        raise ProtocolError("not a JSON object")
    shape = _SHAPES.get(data.pop("op", None))  # type: ignore[arg-type]
    if shape is None:
        raise ProtocolError(f"op must be one of {sorted(_SHAPES)}")
    keys, parser = shape
    if set(data) != keys:
        raise ProtocolError(f"expected exactly the keys {sorted(keys)}")
    return parser(data)
