"""A reschedule approved once: the Calendar move and the reply confirming it to the customer
(docs/olo/m4/ACTION_BOUNDARY.md §11).

``propose_reschedule`` records two requests from one ledger read: the move
(``calendar.move_event``, naming its reply in ``confirmation``) and the reply
(``gmail.send_reply``, naming its move in ``after``).  One operator decision approves both:
the approval names ``protocol.pair_hash`` of the two action hashes, and each is checked as it
would be alone (grant, ledger, conflicts).  The move is then made as any move.  The reply is
sent by the executor itself (``advance``) only once:

- its move is ``executed``, and
- the ledger, read now, shows that change carried out as the customer asked
  (``olo.calendar_action.move_confirmed``: the business's Calendar change answered exactly
  the request the reply was approved for, and the event is at the approved slot).

Until then it waits; a move that was not made, a ledger that shows anything else, or an
approval older than ``CONFIRM_WINDOW`` refuses it for good.  A send whose outcome is lost is
never repeated (``olo.executor.gmail_send``).  Neither half is ever approved alone.  (A
``gmail.send_reply`` request with no ``after`` follows no move: ``olo.executor.replies``.)

Every function takes the ``Executor`` and runs on its loop, inside its transaction.
"""

from __future__ import annotations

import functools
import json
import os
import secrets
import sqlite3
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable, Optional

from olo.draft_action import DraftRefused, completed_request
from olo.executor import protocol, store
from olo.executor.protocol import instant
from olo.ledger import get_current_state

if TYPE_CHECKING:
    from olo.executor.scheduling import SchedulingRules
    from olo.executor.server import Deferred, Executor

#: How long after its approval a confirming reply may still be sent.  The ledger records the
#: move at the next Calendar ingestion, minutes later; one that takes longer is answered by a
#: person.
CONFIRM_WINDOW = timedelta(hours=2)
#: States of a move that may still be made.
_MOVING = ("proposed", "approved", "claimed", "reconciliation_required")
#: States of a confirming reply that answers its request, or may have, or is about to.
_ANSWERING = (
    "approved",
    "claimed",
    "reconciliation_required",
    "executed",
    "closed_unresolved",
)
Reply = dict[str, Any]
#: The event recording what Calendar showed of a move's slot when it was proposed.
AVAILABILITY = "availability_checked"
#: What a read of Calendar over a period that raised gives its request.
_UNREAD = "Calendar could not be read: the read failed"


#: What the business agent asks of a reschedule (``Executor`` dispatches them here); the
#: last five are the context-first agent's (``olo.executor.agent_slots``).
REQUESTS = (protocol.ProposeReschedule, protocol.RescheduleSlot, protocol.BusinessRules,
            protocol.FindSlots, protocol.ProposeRescheduleTo, protocol.ProposeReplyNoted,
            protocol.ProposeClarifyNoted)


def handlers(ex: Executor) -> dict[type, Callable[[Any, int], Any]]:
    from olo.executor import agent_slots

    return {
        protocol.ProposeReschedule: functools.partial(propose, ex),
        protocol.RescheduleSlot: functools.partial(slot, ex),
        **agent_slots.handlers(ex),
    }


def propose(
    ex: Executor, req: protocol.ProposeReschedule, peer_uid: int
) -> Reply | Deferred:
    """The move and its confirming reply, recorded together or not at all.  For a customer
    who asked for a period, not a date, Olo chooses the slot (``slot``) and the agent's reply
    must confirm exactly it."""
    missing = [
        what
        for op, what in (
            (protocol.MOVE_OPERATION, "move Calendar events"),
            (protocol.SEND_OPERATION, "send confirming replies"),
        )
        if op not in ex.writers
    ]
    if missing:
        store.refusal_event(
            ex.db, "request_refused", peer_uid=peer_uid, detail="no reschedule writer"
        )
        return {
            "ok": False,
            "code": "cannot_write",
            "error": f"refused: this executor does not {' or '.join(missing)}",
        }
    if ex._read(functools.partial(_asks_period, req.commitment_id)):
        return _propose_in_period(ex, req, peer_uid)

    def fields(conn: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, Any]]:
        from olo.calendar_action import reschedule_proposal

        return reschedule_proposal(
            conn,
            req.commitment_id,
            start_time=req.start_time,
            subject=req.subject,
            body=req.body,
            mailbox=ex.cfg.mailbox,
        )

    out = _record_pair(ex, req, fields, peer_uid)
    return with_availability(ex, out["request_id"], out) if out["ok"] else out


def _record_pair(
    ex: Executor,
    req: protocol.ProposeReschedule,
    fields: Callable[[sqlite3.Connection], tuple[dict[str, Any], dict[str, Any]]],
    peer_uid: int,
) -> Reply:
    """Record the move and reply *fields* reads from the ledger, linked, for one approval."""
    move_id, send_id = ("req_" + secrets.token_hex(16) for _ in range(2))

    def build(conn: sqlite3.Connection) -> list[Any]:
        moving, reply = fields(conn)
        return [
            protocol.move(moving, confirmation=send_id),
            protocol.send(reply, after=move_id),
        ]

    out = ex._record_proposals(
        req.commitment_id,
        [(protocol.MOVE_OPERATION, move_id), (protocol.SEND_OPERATION, send_id)],
        build,
        peer_uid,
    )
    if not out["ok"]:
        return out
    moving, reply = out["proposals"]
    return {
        "ok": True,
        "request_id": move_id,
        "approval_hash": protocol.pair_hash(
            moving["action_hash"], reply["action_hash"]
        ),
        "move": moving,
        "confirmation": reply,
    }


# ── a period, not a date: the earliest slot the business's rules allow ───────


def _asks_period(commitment_id: str, conn: sqlite3.Connection) -> bool:
    """The customer's pending change request names no date (it may name a period)."""
    state = get_current_state(conn, commitment_id) or {}
    return (state.get("pending_action"), state.get("pending_actor_role")) == (
        "request_change", "customer") and not state.get("pending_proposed_date")


def _refused(ex: Executor, peer_uid: int, code: str, why: str) -> Reply:
    store.refusal_event(ex.db, "request_refused", peer_uid=peer_uid, detail=why)
    return {"ok": False, "code": code, "error": f"refused: {why}"}


def _search(
    ex: Executor, commitment_id: str, peer_uid: int
) -> tuple[Optional[dict[str, Any]], Reply]:
    """What choosing a slot needs, read from the ledger now, or the refusal."""
    rules = ex.cfg.scheduling
    if protocol.MOVE_OPERATION not in ex.writers or rules is None:
        return None, _refused(
            ex, peer_uid, "no_scheduling_rules",
            "the business has no scheduling rules configured, so Olo chooses no slot for a"
            " customer who asked for a period: an operator answers them")
    from olo.calendar_action import window_search

    try:
        return ex._read(lambda conn: window_search(conn, commitment_id, rules,
                                                   store.now_utc())), {}
    except DraftRefused as exc:
        return None, _refused(ex, peer_uid, "ledger_refused", f"ledger: {exc}")


def _busy_job(ex: Executor, search: dict[str, Any]) -> Callable[[], Any]:
    """Read what Calendar shows busy over the period: a list of intervals, or why not."""
    from olo.executor.google_api import Unclear

    writer, rules = ex.writers[protocol.MOVE_OPERATION], ex.cfg.scheduling
    assert rules is not None  # _search refused otherwise

    def job() -> Any:
        try:
            return writer.busy_between(search["read_from"], search["read_to"],
                                       search["event_id"], rules.zone)
        except Unclear as exc:
            return f"Calendar could not be read over the period: {exc}"

    return job


def slot(ex: Executor, req: protocol.RescheduleSlot, peer_uid: int) -> Reply | Deferred:
    """Which slot Olo would move the appointment to, for a customer who asked for a period:
    the earliest the business's rules allow in it, free in Calendar now, and why.  Read-only:
    nothing is proposed, and ``propose`` chooses again from what Calendar shows then."""
    search, refused = _search(ex, req.commitment_id, peer_uid)
    if search is None:
        return refused
    if ex._busy:
        return ex._busy_reply("")
    return ex._defer(f"slot:{req.commitment_id}", _busy_job(ex, search),
                     functools.partial(_slot_found, ex, search, peer_uid), _UNREAD)


def _slot_found(ex: Executor, search: dict[str, Any], peer_uid: int, busy: Any) -> Reply:
    from olo.calendar_action import choose_slot

    rules = ex.cfg.scheduling
    if isinstance(busy, str):
        return _refused(ex, peer_uid, "calendar_unclear", busy)
    assert rules is not None  # _search refused otherwise
    choice = choose_slot(search, rules, busy, store.now_utc())
    found = ({"start": choice.start.isoformat(), "end": choice.end.isoformat()}
             if choice.start is not None and choice.end is not None else None)
    store.event(ex.db, "slot_chosen", peer_uid=peer_uid,
                detail=f"{search['commitment_id']}: {found and found['start']}: {choice.why}")
    return {
        "ok": True,
        "commitment_id": search["commitment_id"],
        "period": search["period"],
        "first_day": search["first"],
        "last_day": search["last"],
        "rules": rules.describe(),
        "slot": found,
        "why": choice.why,
    }


def _propose_in_period(
    ex: Executor, req: protocol.ProposeReschedule, peer_uid: int
) -> Reply | Deferred:
    if req.start_time:
        return _refused(ex, peer_uid, "ledger_refused",
                        "the customer asked for a period: Olo chooses the slot, so name no"
                        " start time")
    search, refused = _search(ex, req.commitment_id, peer_uid)
    if search is None:
        return refused
    if ex._busy:
        return ex._busy_reply("")

    def finish(busy: Any) -> Reply:
        if isinstance(busy, str):
            return _refused(ex, peer_uid, "calendar_unclear", busy)
        from olo.calendar_action import window_reschedule_proposal

        rules = ex.cfg.scheduling
        assert rules is not None  # _search refused otherwise
        out = _record_pair(ex, req, lambda conn: window_reschedule_proposal(
            conn, req.commitment_id, rules=rules, busy=busy, now=store.now_utc(),
            subject=req.subject, body=req.body, mailbox=ex.cfg.mailbox), peer_uid)
        if not out["ok"]:
            return out
        # Calendar was just read over the whole period to choose the slot: it is free.
        return _availability(ex, out["request_id"], out, "free")

    return ex._defer(f"period:{req.commitment_id}", _busy_job(ex, search), finish, _UNREAD)


def with_availability(ex: Executor, move_id: str, out: Reply) -> Reply | Deferred:
    """*out*, a move's proposal reply, with its slot's availability read from Calendar now
    and recorded on the move (M4 review F2): the agent is told, and the operator shown it
    when reviewing.  It does not decide: the move's own check before its PATCH does."""
    if not out["ok"]:
        return out
    if ex._busy:  # one provider call at a time: the operator sees it was not checked
        return _availability(ex, move_id, out, "not checked: the executor was busy")
    action = json.loads(store.get(ex.db, move_id)["action_json"])
    check = ex.writers[protocol.MOVE_OPERATION].availability
    return ex._defer(
        move_id,
        functools.partial(check, action),
        functools.partial(_availability, ex, move_id, out),
        "unknown: the check failed",
    )


def _availability(ex: Executor, move_id: str, out: Reply, found: str) -> Reply:
    store.event(ex.db, AVAILABILITY, request_id=move_id, detail=found)
    return {**out, "availability": found}


def availability(ex: Executor, row: sqlite3.Row) -> dict[str, Any]:
    """What the operator is shown of a move's slot (for the move or its reply): what Calendar
    showed when it was proposed, and when."""
    action = json.loads(row["action_json"])
    if action.get("operation") == protocol.MOVE_OPERATION:
        move_id = row["request_id"]
    elif action.get("operation") == protocol.SEND_OPERATION and action.get("after"):
        move_id = action["after"]
    else:
        return {}
    seen = ex.db.execute(
        "SELECT at, detail FROM events WHERE request_id=? AND event=? ORDER BY id DESC LIMIT 1",
        (move_id, AVAILABILITY),
    ).fetchone()
    return {"availability": {"found": seen["detail"] if seen else "not checked",
                             "checked_at": seen["at"] if seen else None}}


def approve(
    ex: Executor, row: sqlite3.Row, req: protocol.Approve, peer_uid: int
) -> Optional[Reply]:
    """One decision for a move and its confirming reply, or None when *row* is neither."""
    rid, action = row["request_id"], json.loads(row["action_json"])
    if action.get("operation") == protocol.SEND_OPERATION and action.get("after"):
        return ex._refuse(
            rid,
            peer_uid,
            "approve_with_move",
            f"a confirming reply is approved only with its move: approve {action['after']}",
        )
    send_id = action.get("confirmation")
    if not send_id:
        return None
    send_row = store.get(ex.db, send_id)
    if send_row is None:
        return ex._refuse(
            rid, peer_uid, "no_such_request", f"its reply {send_id} is missing"
        )
    pair = (row, send_row)
    reach = store.operator_reach(ex.db, ex.cfg.business_id, req.operator)
    for r in pair:
        writer = ex._writer_for(json.loads(r["action_json"]))
        if writer is None:
            return ex._refuse(
                rid, peer_uid, "no_writer", "this executor no longer makes both halves"
            )
        beyond = ex._beyond(writer, req.operator, [reach] if reach else [])
        if beyond:
            return ex._beyond_reach(rid, peer_uid, beyond, req.operator)
    if any(r["state"] != "proposed" for r in pair):
        return ex._refuse(
            rid,
            peer_uid,
            "not_awaiting_approval",
            f"not awaiting approval ({ex._closed(row)}; its reply: {ex._closed(send_row)})",
        )
    if req.action_hash != protocol.pair_hash(
        row["action_hash"], send_row["action_hash"]
    ):
        return ex._refuse(
            rid, peer_uid, "different_action", "approval names a different action"
        )
    for r in pair:
        a = json.loads(r["action_json"])
        drift = ex._drift(a)
        refusal = (
            ("stale", f"ledger changed since the proposal{drift}")
            if drift is not None
            else ex._conflict(a, r["basis"], r["request_id"])
        )
        if refusal is not None:
            ex._refuse(send_id, peer_uid, *refusal, final_from=("proposed",))
            return ex._refuse(rid, peer_uid, *refusal, final_from=("proposed",))
    at, until = store.approval_window(ex.cfg.approval_ttl)
    _, sends_until = store.approval_window(CONFIRM_WINDOW)
    for r, expires in ((row, until), (send_row, sends_until)):
        store.set_state(
            ex.db,
            r["request_id"],
            "approved",
            expect=("proposed",),
            approved_by=req.operator,
            approved_at=at,
            expires_at=expires,
        )
        store.event(
            ex.db,
            "approved",
            request_id=r["request_id"],
            actor=req.operator,
            peer_uid=peer_uid,
            detail=req.action_hash,
        )
    return {
        "ok": True,
        "request_id": rid,
        "expires_at": until,
        "confirmation": send_id,
        "confirmation_expires_at": sends_until,
    }


def after_move(ex: Executor, action: dict[str, Any]) -> bool:
    """Whether *action* is a confirming reply whose move has been made: the ledger must then
    show that change, not stand as it did at the proposal."""
    if action.get("operation") != protocol.SEND_OPERATION or not action.get("after"):
        return False
    move = store.get(ex.db, action["after"])
    return move is not None and move["state"] == "executed"


def _waits(ex: Executor, row: sqlite3.Row) -> str:
    """Why the confirming reply *row* is not sent yet, though it may be later; "" when it is
    ready, or can never be."""
    action = json.loads(row["action_json"])
    if not action.get("after"):  # a reply that follows no move: ready once approved
        return ""
    move = store.get(ex.db, action["after"])
    if move is not None and move["state"] in _MOVING:
        return f"its move {action['after']} is {move['state']}"
    if move is not None and move["state"] == "executed":
        made = json.loads(move["action_json"])
        approved = instant(move["approved_at"])
        seen = ex._read(lambda conn: _calendar_moved(conn, made, approved))
        if not seen:
            return f"the ledger has not recorded the move ({action['after']}) yet"
    return ""


def _calendar_moved(
    conn: sqlite3.Connection, move: dict[str, Any], approved: Optional[datetime]
) -> bool:
    """Whether the ledger has recorded, since the *move* was *approved*, a Calendar revision of
    the commitment that no longer has it at its ``from`` slot: the move as Calendar ingestion
    read it, or another change made since.  Until it has, the reply waits whatever else the
    ledger records meanwhile (M4 review F6); then ``move_confirmed`` judges it, and refuses it
    for good unless the event is at the approved slot.  The approval's time is fixed: a
    reconciliation that records the move executed after that ingestion does not hide it (the
    M4 recheck)."""
    from olo.calendar_commitments import CALENDAR_EVENT_KINDS

    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    rows = conn.execute(
        "SELECT recorded_at, confirmed_start FROM commitment_versions WHERE commitment_id=?"
        f" AND source_kind IN ({marks})",
        (move["commitment_id"], *sorted(CALENDAR_EVENT_KINDS)),
    ).fetchall()
    was = instant(move["from"]["start"])
    return approved is not None and any(
        (at := instant(r[0])) is not None and at >= approved and instant(r[1]) != was
        for r in rows
    )


def reject_pair(
    ex: Executor, row: sqlite3.Row, req: protocol.Reject, peer_uid: int
) -> dict[str, list[str]]:
    """``also_rejected``: the other half of the reschedule *row* belongs to, rejected with it
    while still open (M4 review F7).  One decision approved the pair, so one rejection ends
    both: a move never goes ahead without its approved reply, and a reply is never left
    waiting for a move no one can approve.  A half already made stays as it is."""
    action = json.loads(row["action_json"])
    pair = action.get("confirmation") or action.get("after") or ""
    if not pair or not store.set_state(
        ex.db,
        pair,
        "rejected",
        expect=("proposed", "approved"),
        result=f"rejected with {req.request_id} by {req.operator}: {req.reason}",
    ):
        return {"also_rejected": []}
    store.event(
        ex.db,
        "rejected",
        request_id=pair,
        actor=req.operator,
        peer_uid=peer_uid,
        detail=f"with {req.request_id}: {req.reason}",
    )
    return {"also_rejected": [pair]}


def held(ex: Executor, row: sqlite3.Row, peer_uid: int) -> Optional[Reply]:
    """None when *row* may be written now (any request but a confirming reply or a move to a
    slot Olo chose, or one whose move the ledger now shows, or whose slot the rules still
    allow); else why not: waiting, or refused for good."""
    action = json.loads(row["action_json"])
    if action.get("operation") == protocol.MOVE_OPERATION and action.get("clear"):
        return _still_allowed(ex, row, action, peer_uid)
    if action.get("operation") != protocol.SEND_OPERATION or not action.get("after"):
        return None
    waits = _waits(ex, row)
    if waits:
        return {
            "ok": False,
            "code": "waiting",
            "error": f"not yet: {waits}; it is sent once the ledger shows the move made",
            "request_id": row["request_id"],
        }
    move = store.get(ex.db, action["after"])
    if move is None or move["state"] != "executed":
        return ex._refuse(
            row["request_id"],
            peer_uid,
            "move_not_made",
            f"its move {action['after']} was not made"
            f" ({move['state'] if move is not None else 'missing'}); the reply is never sent",
            final_from=("approved", "claimed"),
        )
    return None


def _still_allowed(
    ex: Executor, row: sqlite3.Row, action: dict[str, Any], peer_uid: int
) -> Optional[Reply]:
    """None when the business's rules, as they stand now, still allow the slot Olo chose within
    a period; else it is refused for good: the notice counts to the move, not the proposal, and
    rules changed or removed since are the ones that hold.  Its buffers included: the span
    Calendar is checked over before the PATCH (``clear``) was fixed at the proposal, so buffers
    grown since refuse it (M4 closure L3)."""
    rules = ex.cfg.scheduling
    start, end = instant(action["to"]["start"]), instant(action["to"]["end"])
    assert start is not None and end is not None  # protocol.move validated the slot
    why = ("the business has no scheduling rules now" if rules is None
           else rules.refuses(start, end, store.now_utc()) or _buffers_grown(rules, action))
    if not why:
        return None
    return ex._refuse(row["request_id"], peer_uid, "outside_rules",
                      f"the chosen slot {action['to']['start']} is no longer allowed: {why};"
                      " propose again", final_from=("approved", "claimed"))


def _buffers_grown(rules: SchedulingRules, action: dict[str, Any]) -> str:
    """Why the move's approved ``clear`` span no longer covers the business's buffers around
    its slot, or ""."""
    start, end = instant(action["to"]["start"]), instant(action["to"]["end"])
    kept = instant(action["clear"]["start"]), instant(action["clear"]["end"])
    assert start is not None and end is not None and None not in kept  # protocol.move
    if kept[0] <= start - rules.buffer_before and end + rules.buffer_after <= kept[1]:
        return ""
    return (f"the business now keeps {int(rules.buffer_before.total_seconds() // 60)} minutes"
            f" clear before and {int(rules.buffer_after.total_seconds() // 60)} after other"
            " events, more than when it was proposed")


def advance(ex: Executor) -> Reply | Deferred | None:
    """Send the first approved confirming reply that is ready (or refuse the first that can no
    longer be sent), as the executor itself: the approver must still hold the grant."""
    rows = ex.db.execute(
        "SELECT * FROM requests WHERE state='approved'"
        " AND json_extract(action_json, '$.operation')=? ORDER BY approved_at, request_id",
        (protocol.SEND_OPERATION,),
    ).fetchall()
    for row in rows:
        if not store.expired(row) and _waits(ex, row):
            continue
        writer = ex._writer_for(json.loads(row["action_json"]))
        if writer is None:
            continue
        approver = row["approved_by"] or ""
        reach = store.operator_reach(ex.db, ex.cfg.business_id, approver)
        beyond = ex._beyond(
            writer, f"{approver}, who approved it,", [reach] if reach else []
        )
        if beyond:
            return ex._refuse(
                row["request_id"],
                os.getuid(),
                "local_only",
                beyond,
                final_from=("approved",),
            )
        return ex._authorise_and_write(row, os.getuid())
    return None


def answered(ex: Executor, action: dict[str, Any]) -> str:
    """Why a draft reply *action* would repeat a confirming reply already approved or sent for
    the change the ledger shows now, or ""."""
    if action.get("operation", protocol.OPERATION) != protocol.OPERATION:
        return ""
    sends = ex.db.execute(
        "SELECT request_id, state, action_json FROM requests"
        " WHERE json_extract(action_json, '$.operation')=?"
        " AND json_extract(action_json, '$.commitment_id')=?"
        f" AND state IN ({','.join('?' * len(_ANSWERING))})",
        (protocol.SEND_OPERATION, action["commitment_id"], *_ANSWERING),
    ).fetchall()
    if not sends:
        return ""

    def done(conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
        state = get_current_state(conn, action["commitment_id"])
        try:
            return completed_request(conn, state) if state is not None else None
        except DraftRefused:
            return None

    request = ex._read(done)
    for s in sends:
        if request is not None and json.loads(s["action_json"])["answers"] == (
            request["source_doc_id"] or ""
        ):
            return (
                f"{s['request_id']} confirms this change to the customer ({s['state']});"
                " a second reply is never made for it"
            )
    return ""


def status(ex: Executor, row: sqlite3.Row) -> dict[str, Any]:
    """What ``status`` adds for either half: the other half, and what one approval binds."""
    action = json.loads(row["action_json"])
    other = action.get("confirmation") or action.get("after")
    linked = store.get(ex.db, other) if other else None
    if linked is None:
        return {}
    view = {
        "request_id": other,
        "state": linked["state"],
        "action": json.loads(linked["action_json"]),
        "action_hash": linked["action_hash"],
    }
    if action.get("confirmation"):
        return {
            "confirmation": view,
            "approval_hash": protocol.pair_hash(
                row["action_hash"], linked["action_hash"]
            ),
        }
    waits = _waits(ex, row) if row["state"] == "approved" else ""
    return {"move": view, "waiting": waits}
