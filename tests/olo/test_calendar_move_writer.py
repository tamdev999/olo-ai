"""The executor's Calendar writer, offline: ``CalendarMoves`` against a strict fake of the two
Calendar calls (``tests/olo/fake_calendar.py``; ACTION_BOUNDARY §10).

What is held:

- an approved move is made once, exactly as approved: ``start`` and ``end`` only, under
  ``If-Match`` with the etag just read, with ``sendUpdates=none``, and nothing else is called;
- a move whose answer was lost is settled by reading the event (at ``to``: made; at
  ``from``: not made, and a repeat is safe; elsewhere: for an operator), never made twice;
- an event that is no longer where the operator saw it, is cancelled, recurring, all-day or
  organised by someone else is never moved;
- a time zone or an offset written another way is the same instant.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from olo.executor import calendar_move
from olo.executor.calendar_move import CalendarMoves
from olo.executor.google_api import Budget
from olo.executor.outbox import NotWritten, OutcomeUnknown
from olo.executor.protocol import MOVE_OPERATION
from tests.olo.fake_calendar import FakeCalendarServer

pytestmark = pytest.mark.platforms("linux")

CAL = "frontdesk@example.com"
EVENT = "ev15dec"
ZONE = "America/New_York"
FROM = {"start": "2026-12-15T10:00:00-05:00", "end": "2026-12-15T11:00:00-05:00"}
TO = {"start": "2026-12-18T10:00:00-05:00", "end": "2026-12-18T11:00:00-05:00"}
ACTION = {
    "operation": MOVE_OPERATION,
    "calendar_id": CAL,
    "event_id": EVENT,
    "time_zone": ZONE,
    "from": FROM,
    "to": TO,
}
KEY = "req_" + "1" * 32


@pytest.fixture()
def cal():
    with FakeCalendarServer(CAL) as fake:
        fake.put(CAL, EVENT, FROM["start"], FROM["end"], time_zone=ZONE)
        yield fake
    assert fake.foreign == []  # nothing but the two calls, ever


def _credential(tmp_path: Path, token: str, **changes) -> Path:
    home = tmp_path / "credentials"
    home.mkdir(mode=0o700, exist_ok=True)
    path = home / "calendar_events.json"
    cred = {
        "account": CAL,
        "scopes": [calendar_move.SCOPE],
        "access_token": token,
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        **changes,
    }
    path.write_text(json.dumps(cred))
    path.chmod(0o600)
    return path


@pytest.fixture()
def writer(tmp_path, cal) -> CalendarMoves:
    return CalendarMoves(_credential(tmp_path, cal.token()), CAL, api=cal.api)


def _instants(slot: tuple[str, str]) -> tuple[datetime, datetime]:
    return tuple(datetime.fromisoformat(v) for v in slot)  # type: ignore[return-value]


def _at(cal, slot: dict) -> bool:
    return _instants(cal.at(CAL, EVENT)) == _instants((slot["start"], slot["end"]))


# ── the move ─────────────────────────────────────────────────────────────────


def test_an_approved_move_is_made_once_exactly_as_approved(writer, cal) -> None:
    done = writer.create(KEY, ACTION)
    assert done.state == "valid" and done.draft_id == f"gcal:{CAL}:{EVENT}"
    assert _at(cal, TO) and cal.count("PATCH") == 1
    [(_, path, query)] = [c for c in cal.calls if c[0] == "PATCH"]
    assert query == "sendUpdates=none"
    assert path == f"/calendar/v3/calendars/{CAL.replace('@', '%40')}/events/{EVENT}"
    assert cal.patches == [
        {
            "start": {"dateTime": TO["start"], "timeZone": ZONE},
            "end": {"dateTime": TO["end"], "timeZone": ZONE},
        }
    ]
    again = writer.create(KEY, ACTION)  # already there: recorded, not moved again
    assert again.state == "valid" and cal.count("PATCH") == 1
    assert writer.find(KEY, "h", ACTION).state == "valid"


def test_an_instant_written_another_way_is_the_same_slot(writer, cal) -> None:
    utc = {"start": "2026-12-18T15:00:00Z", "end": "2026-12-18T16:00:00+00:00"}
    done = writer.create(KEY, {**ACTION, "to": utc})
    assert done.state == "valid"
    assert cal.at(CAL, EVENT)[0] == "2026-12-18T10:00:00-05:00"  # stored in its zone


def test_without_a_time_zone_the_move_keeps_the_offsets_given(tmp_path, cal) -> None:
    w = CalendarMoves(_credential(tmp_path, cal.token()), CAL, api=cal.api)
    done = w.create(KEY, {**ACTION, "time_zone": ""})
    assert done.state == "valid"
    assert cal.patches == [
        {"start": {"dateTime": TO["start"]}, "end": {"dateTime": TO["end"]}}
    ]


# ── an answer that never came ────────────────────────────────────────────────


def test_a_lost_answer_after_the_move_is_found_made(writer, cal) -> None:
    cal.fail("PATCH", "drop", applied=True)
    with pytest.raises(OutcomeUnknown):
        writer.create(KEY, ACTION)
    assert writer.find(KEY, "h", ACTION).state == "valid"
    assert writer.create(KEY, ACTION).state == "valid"  # a repeat moves nothing
    assert cal.count("PATCH") == 1 and len(cal.patches) == 1


@pytest.mark.parametrize(
    "kind, status",
    [("drop", 0), ("status", 500), ("status", 503), ("status", 408), ("malformed", 0)],
)
def test_a_lost_answer_before_the_move_is_found_not_made_and_a_repeat_is_safe(
    writer, cal, kind, status
) -> None:
    cal.fail("PATCH", kind, status)
    with pytest.raises(OutcomeUnknown):
        writer.create(KEY, ACTION)
    found = writer.find(KEY, "h", ACTION)
    assert found.state == "absent" and _at(cal, FROM)
    assert writer.absence_is_final  # the executor may repeat the move
    assert writer.create(KEY, ACTION).state == "valid" and len(cal.patches) == 1


def test_a_move_that_lands_after_a_repeat_was_read_is_never_made_twice(
    writer, cal
) -> None:
    """The first PATCH's effect arrives only after the repeat read the event: the repeat's
    If-Match is then stale, Google refuses it (412), and the event is found moved."""
    etag = cal.events[(CAL, EVENT)]["etag"]

    def first_lands_late() -> None:
        cal.before_patch = None
        cal.move(CAL, EVENT, TO["start"], TO["end"])

    cal.before_patch = first_lands_late
    done = writer.create(KEY, ACTION)
    assert done.state == "valid" and cal.patches == []  # Google applied only the first
    assert cal.events[(CAL, EVENT)]["etag"] != etag


# ── an event that is not where the operator saw it ───────────────────────────


def test_an_event_moved_by_a_person_before_execution_is_never_moved(
    writer, cal
) -> None:
    cal.move(CAL, EVENT, "2026-12-16T09:00:00-05:00", "2026-12-16T10:00:00-05:00")
    with pytest.raises(NotWritten, match="neither the approved"):
        writer.create(KEY, ACTION)
    assert cal.count("PATCH") == 0
    assert writer.find(KEY, "h", ACTION).state == "invalid"


def test_an_event_moved_while_the_move_is_sent_is_refused_not_overwritten(
    writer, cal
) -> None:
    cal.before_patch = lambda: cal.move(
        CAL, EVENT, "2026-12-16T09:00:00-05:00", "2026-12-16T10:00:00-05:00"
    )
    with pytest.raises(NotWritten, match="changed after it was read"):
        writer.create(KEY, ACTION)
    assert cal.at(CAL, EVENT)[0] == "2026-12-16T09:00:00-05:00" and cal.patches == []


@pytest.mark.parametrize(
    "fields, why",
    [
        ({"status": "cancelled"}, "cancelled"),
        ({"recurrence": ["RRULE:FREQ=WEEKLY"]}, "recurring"),
        ({"recurringEventId": "series1"}, "recurring"),
        ({"organizer": {"email": "alice@example.com"}}, "does not organise"),
    ],
)
def test_an_event_the_writer_may_not_move_is_never_moved(
    writer, cal, fields, why
) -> None:
    cal.events[(CAL, EVENT)].update(fields)
    with pytest.raises(NotWritten, match=why):
        writer.create(KEY, ACTION)
    assert cal.count("PATCH") == 0


def test_an_all_day_event_is_never_moved(writer, cal) -> None:
    cal.events[(CAL, EVENT)].update(
        start={"date": "2026-12-15"}, end={"date": "2026-12-16"}
    )
    with pytest.raises(NotWritten, match="not a timed event"):
        writer.create(KEY, ACTION)
    assert cal.count("PATCH") == 0


def test_a_deleted_event_is_gone_and_never_created(writer, cal) -> None:
    del cal.events[(CAL, EVENT)]
    with pytest.raises(NotWritten, match="no longer exists"):
        writer.create(KEY, ACTION)
    assert writer.find(KEY, "h", ACTION).state == "gone"


@pytest.mark.parametrize("status", sorted(calendar_move.DEFINITE_REFUSALS))
def test_a_move_google_refuses_changes_nothing(writer, cal, status) -> None:
    cal.fail("PATCH", "status", status)
    with pytest.raises(NotWritten, match="refused the move"):
        writer.create(KEY, ACTION)
    assert _at(cal, FROM) and cal.patches == []


# ── what may be asked at all ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "change, why",
    [
        ({"operation": "gmail.draft_reply"}, "only moves events"),
        ({"calendar_id": "a/b"}, "no valid calendar"),
        ({"event_id": "../x"}, "no valid event"),
        ({"to": FROM}, "nowhere"),
        ({"to": {"start": TO["end"], "end": TO["start"]}}, "in order"),
        (
            {"to": {"start": "2026-12-18T10:00:00", "end": "2026-12-18T11:00:00"}},
            "exact",
        ),
        ({"from": {"start": FROM["start"]}}, "start and an end"),
    ],
)
def test_a_malformed_move_is_refused_before_any_call(writer, cal, change, why) -> None:
    assert why in writer.refusal({**ACTION, **change})
    assert writer.refusal(ACTION) == ""


def test_the_writer_cannot_address_any_other_call(writer) -> None:
    budget = Budget(5, 5)
    for method in ("POST", "PUT", "DELETE"):
        with pytest.raises(ValueError, match="not a Calendar call"):
            writer._call(method, ACTION, token="t", budget=budget)
    with pytest.raises(ValueError):
        CalendarMoves(Path("/x"), CAL, api="https://example.com")


@pytest.mark.parametrize(
    "changes, why",
    [
        (
            {"scopes": ["https://www.googleapis.com/auth/gmail.compose"]},
            "calendar.events",
        ),
        ({"account": "someone@else.test"}, "another calendar account"),
        ({"expires_at": "2020-01-01T00:00:00+00:00"}, "calendar-refresh"),
    ],
)
def test_a_credential_that_is_not_the_calendar_grant_moves_nothing(
    tmp_path, cal, changes, why
) -> None:
    w = CalendarMoves(_credential(tmp_path, cal.token(), **changes), CAL, api=cal.api)
    with pytest.raises(NotWritten, match=why):
        w.create(KEY, ACTION)
    assert w.find(KEY, "h", ACTION).state == "unknown"
    assert cal.calls == []


# ── availability (M4 review F2) ─────────────────────────────────────────────


@pytest.mark.parametrize("start, end, fields", [
    (TO["start"], TO["end"], {}),                                          # the same slot
    ("2026-12-18T10:30:00-05:00", "2026-12-18T12:00:00-05:00", {}),        # overlapping
    ("2026-12-18T09:00:00-05:00", "2026-12-18T10:30:00-05:00",
     {"time_zone": "Europe/London"}),                                      # another zone
])
def test_a_move_onto_another_event_is_refused_and_nothing_patched(
        writer, cal, start, end, fields) -> None:
    cal.put(CAL, "dentist", start, end, **fields)
    with pytest.raises(NotWritten, match="the approved slot is not free: 1 other event"):
        writer.create(KEY, ACTION)
    assert cal.count("PATCH") == 0 and _at(cal, FROM)


@pytest.mark.parametrize("start, end, fields", [
    ("2026-12-18T11:00:00-05:00", "2026-12-18T12:00:00-05:00", {}),        # touches the end
    (TO["start"], TO["end"], {"transparency": "transparent"}),             # marked free
    (TO["start"], TO["end"], {"status": "cancelled"}),                     # cancelled
])
def test_a_free_or_cancelled_or_adjacent_event_does_not_block_the_move(
        writer, cal, start, end, fields) -> None:
    cal.put(CAL, "other", start, end, **fields)
    assert writer.create(KEY, ACTION).state == "valid" and _at(cal, TO)


def test_an_unreadable_availability_answer_refuses_the_move(writer, cal) -> None:
    cal.fail("LIST", "status", 503)
    with pytest.raises(NotWritten, match="availability could not be read"):
        writer.create(KEY, ACTION)
    assert cal.count("PATCH") == 0 and _at(cal, FROM)


def test_availability_is_read_on_every_calendar_moves_are_made_on(tmp_path, cal) -> None:
    other = "team@example.com"
    cal.put(other, "standup", TO["start"], TO["end"])
    writer = CalendarMoves(_credential(tmp_path, cal.token()), CAL, api=cal.api,
                           calendars=frozenset({CAL, other}))
    with pytest.raises(NotWritten, match=f"on {other} overlap it"):
        writer.create(KEY, ACTION)
    assert cal.count("PATCH") == 0
