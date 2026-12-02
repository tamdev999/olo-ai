"""The executor's wire protocol: six closed request shapes, validated before anything else runs.

One request per connection: a single JSON object of at most ``MAX_FRAME`` bytes,
newline-terminated.  Each operation has an exact key set; unknown keys, wrong
types, over-long strings, control characters and malformed identifiers are
refused.  Nothing in a request names a file, a command, code, a Gmail API
method or a scope: the only effect an executor can have is the one operation
below, on the content the operator approved.

A proposal names only the commitment and the text.  Everything else in the
action (business, customer, recipient, Gmail thread and the ledger
fingerprint) is read by the executor from the ledger itself and validated
here (``draft``) before it is recorded; an execution carries no ledger state
at all.

Stdlib only: the executor runs from a root-owned copy of the ``olo`` package
with ``python -I``.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

#: The only action this executor performs: a Gmail draft (never sent) replying to a
#: customer's pending reschedule request.
OPERATION = "gmail.draft_reply"
SCHEMA_VERSION = 1
MAX_FRAME = 64 * 1024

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
_SUBJECT_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_BODY_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def is_gmail_thread_id(value: str) -> bool:
    """A Gmail ``threadId`` (lowercase hex) or "" for a new thread."""
    return bool(_THREAD.fullmatch(value))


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
class Draft:
    """What the operator approves: who, which commitment at which ledger state, and the exact text."""

    business_id: str
    contact_id: str
    commitment_id: str
    basis: str  # ledger fingerprint the proposal was made against
    recipient: str
    subject: str
    body: str
    thread_id: str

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
            "thread_id": self.thread_id,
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
class Status:
    business_id: str
    request_id: str


@dataclass(frozen=True)
class Pending:
    """The business's requests still open: proposed, approved or claimed."""

    business_id: str


Request = Propose | Approve | Reject | Execute | Reconcile | Status | Pending


def _subject(value: Any) -> str:
    subject = _text(value, "subject", max_len=200)
    if _SUBJECT_CONTROL.search(subject):
        raise ProtocolError("subject: control characters")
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


def draft(d: dict) -> Draft:
    """The action's fields (built by the executor from the ledger and the proposal), validated."""
    return Draft(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        contact_id=_text(d["contact_id"], "contact_id", _CONTACT),
        commitment_id=_text(d["commitment_id"], "commitment_id", _COMMITMENT),
        basis=_text(d["basis"], "basis", _HEX64),
        recipient=_text(d["recipient"], "recipient", _EMAIL, max_len=254),
        subject=_subject(d["subject"]),
        body=_body(d["body"]),
        thread_id=_text(d["thread_id"], "thread_id", _THREAD),
    )


def _approve(d: dict) -> Approve:
    return Approve(
        business_id=_text(d["business_id"], "business_id", _BUSINESS),
        request_id=_text(d["request_id"], "request_id", _REQUEST),
        action_hash=_text(d["action_hash"], "action_hash", _HEX64),
        operator=_text(d["operator"], "operator", _OPERATOR),
        passphrase=_text(d["passphrase"], "passphrase", max_len=1024),
    )


def _reject(d: dict) -> Reject:
    reason = _text(d["reason"], "reason", max_len=500)
    if not reason.strip() or _SUBJECT_CONTROL.search(reason):
        raise ProtocolError("reason: one non-empty line")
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
