"""Test-only proposal operations for the executor's boundary tests.

The executor's business socket proposes nothing in this phase (the work-item proposal operation
comes later), but its approval, expiry, conflict, at-most-once and reconciliation behaviour is
the same whatever proposed the request.  These three operations give the tests a request to
decide on, built from the ledger exactly as an executor-built action is, and recorded through
the executor's own path (``Executor._proposed``: proposal limits, supersession of an unapproved
proposal for the same commitment, the writer's own checks, the action hash):

    fixture_propose       a ``gmail.draft_reply`` for a commitment: the subject and body from
                          the caller, everything else from the ledger (the customer's verified
                          address, the ledger fingerprint and, when the counterparty's latest
                          email came through the business's Gmail, a reply in that message's
                          thread, ``olo.verified_reply``)
    fixture_propose_send  a ``gmail.send_reply``: the same reply, and the customer email it answers
                          (the counterparty's latest received email), sent by the executor
                          itself once approved (``Executor.advance``)
    fixture_propose_move  a ``calendar.move_event`` of a commitment's Calendar event to the slot
                          the caller names (and the span kept clear around it), the event and
                          where it is read from the ledger's latest revision

``install()`` adds them to the protocol and to the business socket; it is idempotent.  A
subprocess executor installs them by importing this module and calling ``install()`` before it
serves; an installed executor (``olo-boot``, which runs no code others can write) does so from a
root-owned copy of this module, through the boot's ``python -c`` (``serve_argv``).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Optional

from olo.executor import ledger_view, protocol, server
from olo.verified_reply import DraftRefused, business_id, customer_email, reply_to_message

__all__ = ["FixturePropose", "FixtureProposeMove", "FixtureProposeSend", "install", "serve_argv"]


@dataclass(frozen=True)
class FixturePropose:
    business_id: str
    commitment_id: str
    subject: str
    body: str


@dataclass(frozen=True)
class FixtureProposeSend(FixturePropose):
    """A ``gmail.send_reply``: the draft ``fixture_propose`` builds, sent by Olo once approved."""


@dataclass(frozen=True)
class FixtureProposeMove:
    business_id: str
    commitment_id: str
    to: protocol.Slot
    clear: Optional[protocol.Slot]


def _propose_shape(d: dict) -> FixturePropose:
    return FixturePropose(
        business_id=protocol._text(d["business_id"], "business_id", protocol._BUSINESS),
        commitment_id=protocol._text(d["commitment_id"], "commitment_id", protocol._COMMITMENT),
        subject=protocol._subject(d["subject"]),
        body=protocol._body(d["body"]),
    )


def _send_shape(d: dict) -> FixtureProposeSend:
    return FixtureProposeSend(**vars(_propose_shape(d)))


def _move_shape(d: dict) -> FixtureProposeMove:
    return FixtureProposeMove(
        business_id=protocol._text(d["business_id"], "business_id", protocol._BUSINESS),
        commitment_id=protocol._text(d["commitment_id"], "commitment_id", protocol._COMMITMENT),
        to=protocol._slot(d["to"], "to"),
        clear=protocol._slot(d["clear"], "clear") if d["clear"] is not None else None,
    )


def _state(conn: sqlite3.Connection, commitment_id: str) -> dict[str, Any]:
    from olo.ledger import get_current_state

    state = get_current_state(conn, commitment_id)
    if state is None:
        raise DraftRefused(f"no commitment {commitment_id}")
    return state


def _customer_doc(conn: sqlite3.Connection, state: dict[str, Any]) -> str:
    """The counterparty's latest email received through the business's Gmail
    (``gmail:<message id>``), which the reply answers; "" when there is none."""
    row = conn.execute(
        "SELECT json_extract(s.payload, '$.message_id') FROM signals s JOIN signal_resolution sr"
        "  ON sr.signal_id = s.external_id AND sr.source = s.source"
        " WHERE sr.contact_id=? AND s.kind='email.content'"
        "   AND COALESCE(json_extract(s.payload, '$.direction'), 'received')='received'"
        " ORDER BY s.occurred_at DESC, s.id DESC LIMIT 1", (state["contact_id"],)).fetchone()
    return f"gmail:{row[0]}" if row and row[0] else ""


def draft_fields(conn: sqlite3.Connection, req: FixturePropose, mailbox) -> dict[str, Any]:
    state = _state(conn, req.commitment_id)
    recipient = customer_email(conn, state["contact_id"])
    doc = _customer_doc(conn, state)
    if doc.startswith("gmail:"):
        reply = reply_to_message(conn, state["contact_id"], doc, recipient=recipient,
                                 subject=req.subject, mailbox=mailbox)
    else:
        reply = {"mode": "new_thread",
                 "why": "the customer's message did not come through the business's Gmail"}
    return {
        "business_id": business_id(conn),
        "contact_id": state["contact_id"],
        "commitment_id": req.commitment_id,
        "basis": ledger_view.ledger_basis(conn, req.commitment_id),
        "recipient": recipient,
        "subject": req.subject,
        "body": req.body,
        "thread_id": reply.get("thread_id", ""),
        "reply": reply,
    }


def send_fields(conn: sqlite3.Connection, req: FixturePropose, mailbox) -> dict[str, Any]:
    """``draft_fields`` and the customer email the reply answers (``answers``)."""
    return draft_fields(conn, req, mailbox) | {
        "answers": _customer_doc(conn, _state(conn, req.commitment_id))}


def _event_revision(conn: sqlite3.Connection, business_key: str) -> tuple[str, str, dict]:
    from olo.ledger import PROVIDER_KEY_PREFIX, PROVIDER_SOURCE_KINDS

    if not business_key.startswith(PROVIDER_KEY_PREFIX):
        raise DraftRefused("the commitment is not a Calendar event")
    calendar_id, _, event_id = business_key[len(PROVIDER_KEY_PREFIX):].rpartition(":")
    marks = ",".join("?" * len(PROVIDER_SOURCE_KINDS))
    row = conn.execute(
        f"SELECT source, payload FROM signals WHERE kind IN ({marks})"
        "   AND json_extract(payload, '$.event_id')=? AND json_extract(payload, '$.calendar_id')=?"
        " ORDER BY occurred_at DESC, id DESC LIMIT 1",
        (*sorted(PROVIDER_SOURCE_KINDS), event_id, calendar_id)).fetchone()
    if row is None:
        raise DraftRefused("no revision of the event has been ingested")
    return calendar_id, event_id, json.loads(row[1])


def move_fields(conn: sqlite3.Connection, req: FixtureProposeMove, time_zone: str
                ) -> dict[str, Any]:
    state = _state(conn, req.commitment_id)
    calendar_id, event_id, payload = _event_revision(conn, state["provider_key"] or "")
    return {
        "business_id": business_id(conn),
        "contact_id": state["contact_id"],
        "commitment_id": req.commitment_id,
        "basis": ledger_view.ledger_basis(conn, req.commitment_id),
        "calendar_id": calendar_id,
        "event_id": event_id,
        "time_zone": time_zone,
        "from": {"start": payload.get("start"), "end": payload.get("end")},
        "to": req.to.as_dict(),
        "clear": req.clear.as_dict() if req.clear is not None else None,
    }


def _zone(ex: server.Executor) -> str:
    rules = getattr(ex.cfg, "scheduling", None)
    return getattr(rules, "time_zone", "") or "America/New_York"


def _propose(ex: server.Executor, req: FixturePropose, peer_uid: int) -> dict[str, Any]:
    return ex._proposed(
        protocol.OPERATION, req,
        lambda conn: protocol.draft(draft_fields(conn, req, ex.cfg.mailbox)), peer_uid)


def _propose_send(ex: server.Executor, req: FixtureProposeSend, peer_uid: int):
    return ex._proposed(
        protocol.SEND_OPERATION, req,
        lambda conn: protocol.send_reply(send_fields(conn, req, ex.cfg.mailbox)), peer_uid)


def _propose_move(ex: server.Executor, req: FixtureProposeMove, peer_uid: int):
    return ex._proposed(
        protocol.MOVE_OPERATION, req,
        lambda conn: protocol.move(move_fields(conn, req, _zone(ex))), peer_uid)


_PROPOSE_KEYS = frozenset({"business_id", "commitment_id", "subject", "body"})
_MOVE_KEYS = frozenset({"business_id", "commitment_id", "to", "clear"})


def install() -> None:
    """Add the fixture operations to the protocol and the business socket (idempotent)."""
    protocol._SHAPES["fixture_propose"] = (_PROPOSE_KEYS, _propose_shape)
    protocol._SHAPES["fixture_propose_send"] = (_PROPOSE_KEYS, _send_shape)
    protocol._SHAPES["fixture_propose_move"] = (_MOVE_KEYS, _move_shape)
    server._ROLE_OPS[server.BUSINESS] = server._ROLE_OPS[server.BUSINESS] | {
        FixturePropose, FixtureProposeSend, FixtureProposeMove}
    init = server.Executor.__init__
    if getattr(init, "_fixture", False):
        return

    def __init__(self, cfg) -> None:
        init(self, cfg)
        self._handlers[FixturePropose] = lambda req, uid: _propose(self, req, uid)
        self._handlers[FixtureProposeSend] = lambda req, uid: _propose_send(self, req, uid)
        self._handlers[FixtureProposeMove] = lambda req, uid: _propose_move(self, req, uid)

    __init__._fixture = True  # type: ignore[attr-defined]
    server.Executor.__init__ = __init__  # type: ignore[method-assign]



def serve_argv(root, cfg, staged) -> list[str]:
    """The installed executor's ``serve`` of *cfg* with these operations installed, through the
    boot's own ``python -c``.  *staged* is a root-owned copy of this module
    (``tests.olo.identities.stage_fixtures``): ``olo-boot`` runs no code others can write."""
    from olo.executor import install

    code = (
        f"import sys; sys.path.insert(0, {str(staged)!r}); "
        "from tests.olo import executor_fixture; executor_fixture.install(); "
        "from olo.executor.__main__ import main; raise SystemExit(main(['serve', sys.argv[1]]))"
    )
    return [*install.launch_argv(root)[:-1], "python", "-c", code, str(cfg)]
