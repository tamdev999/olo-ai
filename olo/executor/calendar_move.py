"""The executor's Calendar writer: move one approved event to the slot its customer asked for.

Design: docs/olo/m4/ACTION_BOUNDARY.md §10.  The executor is the only caller and runs it off
its socket loop; the business agent has no route to it and no credential.

Three Calendar API calls for a move and nothing else (``_ROUTES``); none sends mail::

    GET   /calendar/v3/calendars/{calendar}/events/{event}
    GET   /calendar/v3/calendars/{calendar}/events?timeMin=<to start>&timeMax=<to end>&...
    PATCH /calendar/v3/calendars/{calendar}/events/{event}?sendUpdates=none   If-Match: <etag>

The list is the availability check (M4 review F2), made on every calendar this executor moves
events on just before the PATCH: any other event there that is not cancelled and not marked
free, overlapping the approved ``to`` slot, refuses the move (nothing written), and so does an
answer that cannot be read.  A reply confirming the move is then never sent.

and one read when a new grant is checked before it is kept (``owns``)::

    GET   /calendar/v3/calendars/{account}/events?maxResults=1

The approved action names the event and two slots, each a start and an end as exact
instants: ``from`` (where the operator saw it) and ``to``.  The move is made only while the
event is still at ``from``, is a single timed event the business organises, and is not
cancelled; the PATCH carries ``start`` and ``end`` only, under ``If-Match`` with the etag just
read, and ``sendUpdates=none``, so Google mails no one.

At most once without a correlation token (§10.3): a PATCH that applied changes the etag, so
a repeat under the same ``If-Match`` is refused (412) and changes nothing.  So a create may be
repeated when the event is seen still at ``from`` (``absence_is_final``), and a lost answer
is settled by reading the event: at ``to``, the move is made; at ``from``, it is not; anywhere
else, an operator decides.

Standard library only: the executor runs from a root-owned copy with ``python -I``.
"""

from __future__ import annotations

import urllib.parse
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

from olo.executor import google_api
from olo.executor.google_api import Budget, NoAnswer, Unclear, Unsent, error
from olo.executor.outbox import Effect, NotWritten, OutcomeUnknown
from olo.executor.protocol import CALENDAR_ID, EVENT_ID, MOVE_OPERATION, instant

API = "https://www.googleapis.com"
SCOPE = "https://www.googleapis.com/auth/calendar.events"
#: One move (read, PATCH, and a read after a 412; plus one availability read per calendar)
#: and one lookup: seconds and calls.
CREATE_SECONDS, CREATE_CALLS = 12.0, 4
#: Most overlapping events one availability read lists; a fuller page is read as busy.
AVAILABILITY_PAGE = 50
#: Most events one read for choosing a slot within a period lists; a fuller page is unclear.
WINDOW_PAGE = 250
LOOKUP_SECONDS, LOOKUP_CALLS = 10.0, 2
#: PATCH answers that changed nothing: refused before or by Google, or no such event.
DEFINITE_REFUSALS = frozenset({400, 401, 403, 404, 429})

_ROUTES = {
    ("GET", "event"): "calendars/{calendar}/events/{event}",
    ("PATCH", "event"): "calendars/{calendar}/events/{event}",
}
_GRANT = google_api.Grant(
    "Calendar", "calendar account", SCOPE, "calendar.events", "calendar-refresh"
)


def _slot(event: dict[str, Any]) -> Optional[tuple[datetime, datetime]]:
    start, end = event.get("start") or {}, event.get("end") or {}
    if not isinstance(start, dict) or not isinstance(end, dict):
        return None
    begins, ends = instant(start.get("dateTime")), instant(end.get("dateTime"))
    return (begins, ends) if begins and ends else None


def _approved(slot: dict[str, str]) -> tuple[datetime, datetime]:
    begins, ends = instant(slot["start"]), instant(slot["end"])
    assert begins is not None and ends is not None  # checked by refusal()
    return begins, ends


def _problem(event: dict[str, Any]) -> str:
    """Why the event is not one this writer may move, or ""."""
    if event.get("status") == "cancelled":
        return "the event is cancelled"
    if event.get("recurrence") or event.get("recurringEventId"):
        return "the event is recurring or part of a series"
    organizer = event.get("organizer")
    if not isinstance(organizer, dict) or organizer.get("self") is not True:
        return "the business does not organise this event"
    if _slot(event) is None:
        return "the event is not a timed event"
    return ""


def _occupies(
    event: dict[str, Any], action: dict[str, Any], begins: datetime, ends: datetime
) -> bool:
    """Another event that makes [begins, ends) busy."""
    if event.get("id") == action["event_id"] or event.get("status") == "cancelled":
        return False
    if event.get("transparency") == "transparent":
        return False
    slot = _slot(event)
    return slot is None or (slot[0] < ends and begins < slot[1])


def _all_day(event: dict[str, Any], zone: ZoneInfo) -> Optional[tuple[datetime, datetime]]:
    """An all-day event's days, midnight to midnight on the business's clock."""
    start, end = event.get("start") or {}, event.get("end") or {}
    try:
        first = date.fromisoformat(start.get("date", ""))
        last = date.fromisoformat(end.get("date", ""))
    except (AttributeError, TypeError, ValueError):
        return None
    return (datetime.combine(first, time(), zone), datetime.combine(last, time(), zone))


def _where(event: dict[str, Any]) -> str:
    slot = _slot(event)
    return (
        f"{slot[0].isoformat()} to {slot[1].isoformat()}" if slot else "no timed slot"
    )


class CalendarMoves:
    """The Calendar writer of one business's executor."""

    name = "gcal"
    absence_is_final = True
    remote = True
    grant = "calendar.move"

    def __init__(
        self,
        credential: Path,
        account: str,
        *,
        calendars: frozenset[str] = frozenset(),
        api: str = API,
    ) -> None:
        self.credential, self.account = credential, account
        #: The calendars moves are made on: the account's own unless the config names others.
        self.calendars = calendars or frozenset({account})
        self._endpoint = google_api.Endpoint.of(api, API)

    # ── the writer contract ──────────────────────────────────────────────
    def refusal(self, action: dict[str, Any]) -> str:
        if action.get("operation") != MOVE_OPERATION:
            return f"the Calendar writer only moves events ({MOVE_OPERATION})"
        if not CALENDAR_ID.fullmatch(str(action.get("calendar_id", ""))):
            return "the action names no valid calendar"
        if action["calendar_id"] not in self.calendars:
            return "the event is not on a calendar this executor moves events on"
        if not EVENT_ID.fullmatch(str(action.get("event_id", ""))):
            return "the action names no valid event"
        for name in ("from", "to"):
            slot = action.get(name)
            if not isinstance(slot, dict) or set(slot) != {"start", "end"}:
                return f"the action's {name} slot is not a start and an end"
            begins, ends = instant(slot["start"]), instant(slot["end"])
            if begins is None or ends is None or ends <= begins:
                return f"the action's {name} slot is not two exact instants, in order"
        if _approved(action["from"]) == _approved(action["to"]):
            return "the action moves the event nowhere"
        return ""

    def sweep(self) -> int:
        return 0

    def create(self, key: str, action: dict[str, Any]) -> Effect:
        """The move: read the event, PATCH it under ``If-Match`` while it is at ``from``."""
        budget = Budget(CREATE_SECONDS, CREATE_CALLS + len(self.calendars))
        try:
            token = self._token()
            event = self._read(action, budget, token)
        except Unclear as exc:
            raise NotWritten(str(exc)) from None
        if event is None:
            raise NotWritten("the event no longer exists")
        judged = self._judged(event, action)
        if judged.state == "valid":
            return judged
        if judged.state != "absent":
            raise NotWritten(judged.why)
        etag = event.get("etag")
        if not isinstance(etag, str) or not etag:
            raise NotWritten("Google gave the event no etag: it cannot be moved safely")
        try:
            busy = self._busy(action, budget, token)
        except Unclear as exc:
            raise NotWritten(str(exc)) from None
        if busy:
            raise NotWritten(busy)
        try:
            status, data = self._call(
                "PATCH",
                action,
                token=token,
                budget=budget,
                body=self._body(action),
                headers={"If-Match": etag},
            )
        except Unsent as exc:
            raise NotWritten(str(exc)) from None
        except NoAnswer as exc:
            raise OutcomeUnknown(f"events.patch: {exc}") from None
        if status == 412:
            return self._after_conflict(action, budget, token)
        if status in DEFINITE_REFUSALS:
            raise NotWritten(f"Google refused the move: {error(status, data)}")
        if not 200 <= status < 300 or not isinstance(data, dict):
            raise OutcomeUnknown(f"events.patch answered {error(status, data)}")
        moved = self._judged(data, action)
        if moved.state != "valid":
            raise OutcomeUnknown(f"events.patch answered with the event {moved.why}")
        return moved

    def find(
        self,
        key: str,
        action_hash: str,
        action: Optional[dict[str, Any]] = None,
        *,
        draft_id: str = "",
        taken: frozenset[str] = frozenset(),
    ) -> Effect:
        """Where the event is now: at ``to`` (moved), at ``from`` (not moved), or elsewhere."""
        if action is None:
            return Effect(
                "unknown", why="no approved action to check the event against"
            )
        budget = Budget(LOOKUP_SECONDS, LOOKUP_CALLS)
        try:
            event = self._read(action, budget, self._token())
        except Unclear as exc:
            return Effect("unknown", why=str(exc))
        if event is None:
            return Effect("gone", self._result(action), "the event no longer exists")
        return self._judged(event, action)

    def owns(self, token: str) -> bool:
        """Whether *token* is the owner's of the account's own calendar (``events.list``
        answers ``accessRole: owner``): how a new grant is checked before the executor keeps
        it.  A calendar shared with the person who consented is not enough."""
        target = (
            f"/calendar/v3/calendars/{urllib.parse.quote(self.account, safe='')}/events?"
            + urllib.parse.urlencode([("maxResults", "1")])
        )
        try:
            status, data = google_api.call(
                self._endpoint,
                "GET",
                target,
                token=token,
                budget=Budget(LOOKUP_SECONDS, 1),
            )
        except (Unsent, NoAnswer):
            return False
        return (
            status == 200
            and isinstance(data, dict)
            and data.get("accessRole") == "owner"
        )

    # ── the event ────────────────────────────────────────────────────────
    def _judged(self, event: dict[str, Any], action: dict[str, Any]) -> Effect:
        """``valid`` at ``to``; ``absent`` at ``from`` (nothing moved it); ``invalid`` else."""
        slot = _slot(event)
        if slot == _approved(action["to"]):
            problem = _problem(event)
            if problem:
                return Effect("invalid", self._result(action), problem)
            return Effect("valid", self._result(action))
        problem = _problem(event)
        if problem:
            return Effect("invalid", why=problem)
        if slot == _approved(action["from"]):
            return Effect("absent", why="the event is still at the approved from slot")
        return Effect(
            "invalid",
            why=f"the event is at {_where(event)}, neither the approved from nor to slot",
        )

    def _after_conflict(
        self, action: dict[str, Any], budget: Budget, token: str
    ) -> Effect:
        """A 412: the event changed after it was read.  Moved as approved, or refused."""
        try:
            event = self._read(action, budget, token)
        except Unclear as exc:
            raise OutcomeUnknown(
                f"412, then the event could not be read: {exc}"
            ) from None
        judged = self._judged(event, action) if event is not None else None
        if judged is not None and judged.state == "valid":
            return judged
        where = _where(event) if event is not None else "deleted"
        raise NotWritten(
            f"the event changed after it was read (now {where}): not moved"
        )

    def _body(self, action: dict[str, Any]) -> dict[str, Any]:
        zone = action.get("time_zone") or ""
        return {
            end: {"dateTime": action["to"][end], **({"timeZone": zone} if zone else {})}
            for end in ("start", "end")
        }

    def _result(self, action: dict[str, Any]) -> str:
        return f"gcal:{action['calendar_id']}:{action['event_id']}"

    def availability(self, action: dict[str, Any]) -> str:
        """``free``, or why the ``to`` slot is not, or ``unknown: ...``, read from Calendar now:
        what the agent and the operator are shown with a proposal (M4 review F2).  The check
        ``create`` makes before its PATCH still decides."""
        try:
            budget = Budget(CREATE_SECONDS, len(self.calendars))
            return self._busy(action, budget, self._token()) or "free"
        except Unclear as exc:
            return f"unknown: {exc}"

    def _busy(self, action: dict[str, Any], budget: Budget, token: str) -> str:
        """Why the approved ``to`` slot is not free, or "" (M4 review F2): another event on a
        calendar this executor moves events on overlaps it, not cancelled and not marked
        free.  An all-day event Google lists for the window counts.  A move whose slot was
        chosen within a period also keeps its ``clear`` span free: the slot with the business's
        buffers around it.  ``Unclear`` when an answer cannot be read."""
        begins, ends = _approved(action.get("clear") or action["to"])
        for calendar, items, full in self._listed(begins, ends, budget, token):
            if full:
                return f"the approved slot is not free: over {AVAILABILITY_PAGE} events on it"
            clash = [e for e in items if _occupies(e, action, begins, ends)]
            if clash:
                return (f"the approved slot is not free: {len(clash)} other event(s) on "
                        f"{calendar} overlap it ({', '.join(_where(e) for e in clash[:3])})")
        return ""

    def busy_between(
        self, begins: datetime, ends: datetime, event_id: str, zone: ZoneInfo
    ) -> list[tuple[datetime, datetime]]:
        """What other events make busy in [begins, ends) on this executor's calendars, read
        from Calendar now (an all-day one from midnight to midnight in *zone*), for choosing a
        slot within a period.  ``Unclear`` when it cannot be read whole."""
        budget = Budget(CREATE_SECONDS, len(self.calendars))
        out = []
        for calendar, items, full in self._listed(begins, ends, budget, self._token(),
                                                  page=WINDOW_PAGE):
            if full:
                raise Unclear(f"over {WINDOW_PAGE} events on {calendar} in that time:"
                              " its availability cannot be read whole")
            for e in items:
                if not _occupies(e, {"event_id": event_id}, begins, ends):
                    continue
                slot = _slot(e) or _all_day(e, zone)
                if slot is None:
                    raise Unclear(f"an event on the calendar has no readable slot ({e.get('id')})")
                out.append(slot)
        return sorted(out)

    def _listed(
        self, begins: datetime, ends: datetime, budget: Budget, token: str,
        *, page: int = AVAILABILITY_PAGE,
    ) -> list[tuple[str, list[Any], bool]]:
        """Each calendar's events overlapping [begins, ends), as Google lists them, and whether
        the list is longer than one page; ``Unclear`` when a list cannot be read."""
        query = urllib.parse.urlencode([
            ("timeMin", begins.isoformat()), ("timeMax", ends.isoformat()),
            ("singleEvents", "true"), ("showDeleted", "false"),
            ("maxResults", str(page)),
        ])
        out = []
        for calendar in sorted(self.calendars):
            target = (f"/calendar/v3/calendars/{urllib.parse.quote(calendar, safe='')}"
                      f"/events?{query}")
            try:
                status, data = google_api.call(
                    self._endpoint, "GET", target, token=token, budget=budget)
            except (Unsent, NoAnswer) as exc:
                raise Unclear(f"the approved slot's availability could not be read: {exc}"
                              ) from None
            items = data.get("items") if isinstance(data, dict) else None
            if status != 200 or not isinstance(items, list):
                raise Unclear("the approved slot's availability could not be read: "
                              f"{error(status, data)}")
            out.append((calendar, [e for e in items if isinstance(e, dict)],
                        bool(data.get("nextPageToken"))))
        return out

    # ── the wire ─────────────────────────────────────────────────────────
    def _read(
        self, action: dict[str, Any], budget: Budget, token: str
    ) -> Optional[dict[str, Any]]:
        """The event as Google holds it, None when it is gone, or ``Unclear``."""
        try:
            status, data = self._call("GET", action, token=token, budget=budget)
        except (Unsent, NoAnswer) as exc:
            raise Unclear(f"Calendar could not be read: {exc}") from None
        if status in (404, 410):
            return None
        if not 200 <= status < 300 or not isinstance(data, dict):
            raise Unclear(f"Calendar could not be read: {error(status, data)}")
        return data

    def _token(self) -> str:
        return google_api.access_token(self.credential, self.account, _GRANT)

    def _call(
        self,
        method: str,
        action: dict[str, Any],
        *,
        token: str,
        budget: Budget,
        body: Optional[dict[str, Any]] = None,
        headers: Optional[dict[str, str]] = None,
    ) -> tuple[int, Any]:
        path = _ROUTES.get((method, "event"))
        calendar, event = str(action["calendar_id"]), str(action["event_id"])
        if (
            path is None
            or not CALENDAR_ID.fullmatch(calendar)
            or not EVENT_ID.fullmatch(event)
        ):
            raise ValueError(f"not a Calendar call this writer makes: {method}")
        target = "/calendar/v3/" + path.format(
            calendar=urllib.parse.quote(calendar, safe=""), event=event
        )
        if method == "PATCH":
            target += "?" + urllib.parse.urlencode([("sendUpdates", "none")])
        return google_api.call(
            self._endpoint,
            method,
            target,
            token=token,
            budget=budget,
            body=body,
            headers=headers,
        )
