"""The business agent chooses the slot (context-first, docs/olo/m4/CONTEXT_FIRST.md).

Three requests from the business socket, none of which reads a customer's words:

- ``BusinessRules``: the scheduling rules this executor enforces, as the agent may cite them.
- ``FindSlots``: every slot, over the days the agent names, that the rules allow and Calendar
  shows free now (the business's buffers kept), the appointment keeping its length and its
  current slot excluded.  Read-only.
- ``ProposeReplyNoted``: a draft reply (a clarification offering slots, or an answer that moves
  nothing), recorded as ``Propose`` records one, with the agent's note.
- ``ProposeRescheduleTo``: the move to one of those slots and the reply confirming it, recorded
  as the pair ``reschedule.propose`` records, for one operator decision.  The slot is checked
  again here (the rules, Calendar, no move that changes nothing) and once more before the move
  is made (``reschedule._still_allowed`` and the move's own availability check).  The reply
  carries ``chosen: agent``: it is sent once the ledger shows this request carried out at this
  slot (``olo.calendar_action.move_confirmed``), with no reading of what the customer wrote.

Which slot fits the customer is the agent's judgement, shown to the operator with its basis
(``note``, recorded as the ``agent_basis`` event, not approved); whether a slot is allowed,
free and a change is this module's.  Approval and execution are ``reschedule``'s, unchanged.

``reading`` is what the operator is shown beside a proposal that carries a note: the note, and
the customer's email as the ledger holds it now (never as the agent reported it).
"""

from __future__ import annotations

import functools
import json
import re
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, Callable

from olo.draft_action import DraftRefused
from olo.executor import protocol, store
from olo.executor.reschedule import (
    _UNREAD,
    Reply,
    _availability,
    _busy_job,
    _record_pair,
    _refused,
)

if TYPE_CHECKING:
    from olo.executor.server import Deferred, Executor

#: The most days one ``FindSlots`` covers.
MAX_DAYS = 31
#: The most slots one ``FindSlots`` answer lists (earliest first); the agent narrows the days.
MAX_SLOTS = 120
#: The event recording the agent's basis, rationale and the critic's verdict on a proposal.
BASIS = "agent_basis"

REQUESTS = (protocol.BusinessRules, protocol.FindSlots, protocol.ProposeRescheduleTo,
            protocol.ProposeReplyNoted)


def handlers(ex: Executor) -> dict[type, Callable[[Any, int], Any]]:
    return {
        protocol.BusinessRules: functools.partial(rules, ex),
        protocol.FindSlots: functools.partial(find, ex),
        protocol.ProposeRescheduleTo: functools.partial(propose_to, ex),
        protocol.ProposeReplyNoted: functools.partial(propose_reply, ex),
    }


_NO_RULES = ("the business has no scheduling rules configured, so Olo lists no slots and moves"
             " nothing the agent chose: an operator answers the customer")


def rules(ex: Executor, req: protocol.BusinessRules, peer_uid: int) -> Reply:
    found = ex.cfg.scheduling
    if found is None:
        return _refused(ex, peer_uid, "no_scheduling_rules", _NO_RULES)
    return {"ok": True, "rules": found.describe()}


def _days(req: protocol.FindSlots) -> tuple[date, date] | str:
    try:
        first, last = date.fromisoformat(req.first_day), date.fromisoformat(req.last_day)
    except ValueError:
        return "first_day and last_day must be dates (YYYY-MM-DD)"
    if last < first:
        return "last_day is before first_day"
    if last - first >= timedelta(days=MAX_DAYS):
        return f"at most {MAX_DAYS} days at a time"
    return first, last


def find(ex: Executor, req: protocol.FindSlots, peer_uid: int) -> Reply | Deferred:
    """The slots from *first_day* to *last_day* the rules allow and Calendar shows free."""
    scheduling = ex.cfg.scheduling
    if protocol.MOVE_OPERATION not in ex.writers or scheduling is None:
        return _refused(ex, peer_uid, "no_scheduling_rules", _NO_RULES)
    days = _days(req)
    if isinstance(days, str):
        return _refused(ex, peer_uid, "bad_range", days)
    from olo.calendar_action import range_search

    try:
        search = ex._read(lambda conn: range_search(conn, req.commitment_id, scheduling,
                                                    *days))
    except DraftRefused as exc:
        return _refused(ex, peer_uid, "ledger_refused", f"ledger: {exc}")
    if ex._busy:
        return ex._busy_reply("")
    return ex._defer(f"slots:{req.commitment_id}", _busy_job(ex, search),
                     functools.partial(_listed, ex, search, peer_uid), _UNREAD)


def _listed(ex: Executor, search: dict[str, Any], peer_uid: int, busy: Any) -> Reply:
    from olo.calendar_action import listed_slots

    scheduling = ex.cfg.scheduling
    if isinstance(busy, str):
        return _refused(ex, peer_uid, "calendar_unclear", busy)
    assert scheduling is not None  # find refused otherwise
    slots = listed_slots(search, scheduling, busy, store.now_utc())
    store.event(ex.db, "slots_listed", peer_uid=peer_uid,
                detail=f"{search['commitment_id']}: {search['first']} to {search['last']}:"
                       f" {len(slots)} free")
    return {
        "ok": True,
        "commitment_id": search["commitment_id"],
        "time_zone": scheduling.time_zone,
        "first_day": search["first"],
        "last_day": search["last"],
        "current": search["from"],
        "slots": [{"start": c.start.isoformat(), "end": c.end.isoformat()}
                  for c in slots[:MAX_SLOTS] if c.start is not None and c.end is not None],
        "truncated": len(slots) > MAX_SLOTS,
    }


#: Characters of the note per ``agent_basis`` event (an event's detail holds 500).
_PART = 480


def _note(ex: Executor, request_id: str, note: str) -> None:
    """The agent's note on the proposal, in numbered events the operator reads in order."""
    parts = [note[i:i + _PART] for i in range(0, len(note), _PART)]
    for n, part in enumerate(parts, 1):
        store.event(ex.db, BASIS, request_id=request_id, detail=f"[{n}/{len(parts)}] {part}")


_PART_PREFIX = re.compile(r"^\[(\d+)/(\d+)\] ")


def reading(ex: Executor, action: dict[str, Any], history: list[dict[str, Any]]
            ) -> dict[str, Any]:
    """``{"agent": ...}`` for a proposal that carries the agent's note, else ``{}``: the note
    (its basis, rationale, offers and the critic's verdict) and the customer's email the
    ledger holds now for the commitment's pending request (None when it cannot be read)."""
    from olo.agent_context import request_message
    from olo.executor.config import LedgerUnavailable

    parts = [e["detail"] or "" for e in history if e["event"] == BASIS]
    if not parts:
        return {}
    text = "".join(_PART_PREFIX.sub("", p, count=1) for p in parts)
    try:
        note = json.loads(text)
    except ValueError:
        note = None
    try:
        email = ex._read(lambda conn: request_message(conn, action["commitment_id"]))
    except LedgerUnavailable:
        email = None
    return {"agent": {"note": note if isinstance(note, dict) else {"unreadable": text[:2000]},
                      "customer_email": email}}


def propose_reply(ex: Executor, req: protocol.ProposeReplyNoted, peer_uid: int) -> Reply:
    """The draft reply, recorded as ``Propose`` records it, and the agent's note on it."""
    out = ex._propose(protocol.Propose(req.business_id, req.commitment_id, req.subject,
                                       req.body), peer_uid)
    if out.get("ok"):
        _note(ex, out["request_id"], req.note)
    return out


def propose_to(ex: Executor, req: protocol.ProposeRescheduleTo,
               peer_uid: int) -> Reply | Deferred:
    """The move to the agent's slot and its confirming reply, recorded together or not at
    all, once the slot is checked against the rules and Calendar read now."""
    missing = [what for op, what in ((protocol.MOVE_OPERATION, "move Calendar events"),
                                     (protocol.SEND_OPERATION, "send confirming replies"))
               if op not in ex.writers]
    if missing:
        return _refused(ex, peer_uid, "cannot_write",
                        f"this executor does not {' or '.join(missing)}")
    scheduling = ex.cfg.scheduling
    if scheduling is None:
        return _refused(ex, peer_uid, "no_scheduling_rules", _NO_RULES)
    from olo.calendar_action import agent_reschedule_proposal, range_search
    from olo.executor.protocol import instant

    starts = instant(req.start)
    assert starts is not None  # protocol checked it
    day = starts.astimezone(scheduling.zone).date()
    try:
        search = ex._read(lambda conn: range_search(conn, req.commitment_id, scheduling,
                                                    day, day))
    except DraftRefused as exc:
        return _refused(ex, peer_uid, "ledger_refused", f"ledger: {exc}")
    if ex._busy:
        return ex._busy_reply("")

    def finish(busy: Any) -> Reply:
        if isinstance(busy, str):
            return _refused(ex, peer_uid, "calendar_unclear", busy)
        out = _record_pair(ex, req, lambda conn: agent_reschedule_proposal(
            conn, req.commitment_id, start=req.start, rules=scheduling, busy=busy,
            now=store.now_utc(), subject=req.subject, body=req.body, mailbox=ex.cfg.mailbox),
            peer_uid)
        if not out["ok"]:
            return out
        _note(ex, out["request_id"], req.note)
        # Calendar was just read over the slot's day to check it: it is free.
        return _availability(ex, out["request_id"], out, "free")

    return ex._defer(f"slot_to:{req.commitment_id}", _busy_job(ex, search), finish, _UNREAD)
