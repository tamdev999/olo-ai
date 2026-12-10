"""Replies the context-first agent proposes that move nothing, sent by Olo once approved.

Two requests from the business socket, each recorded as one ``gmail.send_reply`` request with
the agent's note beside it (``agent_slots.note``, not approved):

- ``ProposeReplyNoted``: a reply to the customer's pending request on a commitment (a
  clarification offering slots, or an answer), built from the ledger as a draft is
  (``draft_action.draft_proposal``), as a ``protocol.SendReply``.
- ``ProposeClarifyNoted``: a reply asking which appointment the customer means, to an email
  the ledger recorded on none of their eligible appointments (``olo.clarify_action``), as a
  ``protocol.Clarify``.  It names only appointments that are that customer's, eligible now;
  it binds the email to none of them.

Neither follows a move, so one operator approval of its exact bytes is the whole decision; the
send is the confirming reply's (``olo.executor.gmail_send``): in the customer's own thread,
once, with ``reconciliation_required`` when Gmail's answer is lost and never a second send.
The ledger is read again at approval and before the send (``ledger_view.drift``).
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING, Any, Callable

from olo.executor import protocol

if TYPE_CHECKING:
    import sqlite3

    from olo.executor.server import Executor

Reply = dict[str, Any]

REQUESTS = (protocol.ProposeReplyNoted, protocol.ProposeClarifyNoted)


def _record(ex: Executor, key: str, build: Callable[[sqlite3.Connection], Any], note: str,
            peer_uid: int) -> Reply:
    from olo.executor.agent_slots import note as record_note

    if protocol.SEND_OPERATION not in ex.writers:
        return {"ok": False, "code": "cannot_write",
                "error": "refused: this executor does not send replies (gmail.send_reply)"}
    request_id = "req_" + secrets.token_hex(16)
    out = ex._record_proposals(key, [(protocol.SEND_OPERATION, request_id)],
                               lambda conn: [build(conn)], peer_uid)
    if not out["ok"]:
        return out
    record_note(ex, request_id, note)
    return {"ok": True, **out["proposals"][0]}


def propose_reply(ex: Executor, req: protocol.ProposeReplyNoted, peer_uid: int) -> Reply:
    """The reply to the commitment's pending request, recorded for one approval and Olo's
    send, with the agent's note."""

    def build(conn: sqlite3.Connection) -> protocol.SendReply:
        from olo.calendar_action import part_kept
        from olo.draft_action import draft_proposal
        from olo.ledger import get_current_state

        part_kept(conn, req.commitment_id, ex.cfg.scheduling)  # M4 closure L1
        fields = draft_proposal(conn, req.commitment_id, subject=req.subject, body=req.body,
                                mailbox=ex.cfg.mailbox)
        state = get_current_state(conn, req.commitment_id) or {}
        return protocol.send_reply(
            fields | {"answers": state.get("pending_source_doc_id") or ""})

    return _record(ex, req.commitment_id, build, req.note, peer_uid)


def propose_clarify(ex: Executor, req: protocol.ProposeClarifyNoted, peer_uid: int) -> Reply:
    """The question which appointment, recorded for one approval and Olo's send, with the
    agent's note; one at a time per email."""

    def build(conn: sqlite3.Connection) -> protocol.Clarify:
        from olo.clarify_action import clarify_proposal

        return protocol.clarify(clarify_proposal(
            conn, req.source_doc_id, contact_id=req.contact_id,
            appointments=list(req.appointments), subject=req.subject, body=req.body,
            mailbox=ex.cfg.mailbox))

    return _record(ex, req.source_doc_id, build, req.note, peer_uid)
