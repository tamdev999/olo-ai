"""A business's scheduling rules and the earliest slot they allow (M4 Resolution Hardening, phase A).

``olo.executor.scheduling``: the rules are the executor's own configuration, every one required
(no default ever permits a slot), working hours never run overnight, a customer's period is
counted in the business's time zone from the instant their email was sent, and the slot is the
earliest the rules allow, the same every time.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from olo.executor.scheduling import SchedulingRules, earliest_slot, window_days

pytestmark = pytest.mark.not_integration

NY = ZoneInfo("America/New_York")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri")
RULES = {
    "time_zone": "America/New_York",
    "hours": {d: [["09:00", "17:00"]] for d in WEEKDAYS},
    "min_notice_minutes": 1440,
    "buffer_before_minutes": 15,
    "buffer_after_minutes": 15,
    "slot_step_minutes": 30,
}
#: The customer's email: Friday, December 4, 2026, 7:12 PM in New York.
SENT = datetime(2026, 12, 5, 0, 12, 13, tzinfo=UTC)
HOUR = timedelta(hours=1)


def _rules(**changed) -> SchedulingRules:
    return SchedulingRules.load({**RULES, **changed})


def _ny(day: int, hour: int, minute: int = 0, month: int = 12, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=NY)


def _slot(rules: SchedulingRules, *, busy=(), part=None, now=SENT, length=HOUR,
          first=date(2026, 12, 7), last=date(2026, 12, 13)):
    return earliest_slot(rules, first=first, last=last, part=part, length=length,
                         busy=list(busy), now=now)


# ── the rules: every one stated, none guessed ────────────────────────────────


@pytest.mark.parametrize("missing", sorted(RULES))
def test_a_missing_rule_is_refused_never_defaulted(missing) -> None:
    raw = {k: v for k, v in RULES.items() if k != missing}
    with pytest.raises(ValueError, match=f"missing {missing}"):
        SchedulingRules.load(raw)


@pytest.mark.parametrize(
    "changed, why",
    [
        ({"hours": {"mon": [["22:00", "06:00"]]}}, "before its end, the same day"),
        ({"hours": {"mon": [["09:00", "09:00"]]}}, "before its end, the same day"),
        ({"hours": {"mon": [["09:00", "13:00"], ["12:00", "17:00"]]}}, "overlap"),
        ({"hours": {"mon": []}}, "no day is open"),
        ({"hours": {}}, "the open days"),
        ({"hours": {"monday": [["09:00", "17:00"]]}}, "the open days"),
        ({"hours": {"mon": [["9am", "5pm"]]}}, "HH:MM"),
        ({"time_zone": "Eastern"}, "not an IANA time zone"),
        ({"time_zone": ""}, "not an IANA time zone"),
        ({"min_notice_minutes": -1}, "whole number"),
        ({"buffer_before_minutes": "15"}, "whole number"),
        ({"buffer_after_minutes": True}, "whole number"),
        ({"slot_step_minutes": 7}, "divide the day"),
        ({"slot_step_minutes": 0}, "whole number"),
        ({"max_window_days": 14}, "unknown max_window_days"),
        ({"day_parts": {"night": ["22:00", "23:00"]}}, "day_parts"),
        ({"day_parts": {"morning": ["11:00", "08:00"]}}, "before its end"),
    ],
)
def test_rules_that_could_permit_an_arbitrary_slot_are_refused(changed, why) -> None:
    with pytest.raises(ValueError, match=why):
        _rules(**changed)


def test_the_rules_say_how_they_are_applied() -> None:
    shown = _rules(day_parts={"morning": ["08:00", "11:00"]}).describe()
    assert shown["hours"] == {d: [["09:00", "17:00"]] for d in WEEKDAYS}
    assert shown["day_parts"]["morning"] == ["08:00", "11:00"]
    assert shown["day_parts"]["afternoon"] == ["12:00", "17:00"]
    assert (shown["min_notice_minutes"], shown["slot_step_minutes"]) == (1440, 30)


# ── a period's days: the business's week, from when the email was sent ──────


@pytest.mark.parametrize(
    "sent, window, zone, days",
    [
        # Friday evening in New York: next week is Monday 7 to Sunday 13.
        (SENT, "next_week", NY, (date(2026, 12, 7), date(2026, 12, 13))),
        # Across the year: Wednesday, December 30 → Monday, January 4 to Sunday, January 10.
        (datetime(2026, 12, 30, 15, tzinfo=UTC), "next_week", NY,
         (date(2027, 1, 4), date(2027, 1, 10))),
        # On a Sunday, next week starts the next day.
        (datetime(2026, 12, 13, 20, tzinfo=UTC), "next_week", NY,
         (date(2026, 12, 14), date(2026, 12, 20))),
        # Sunday 10 PM in New York is already Monday in UTC: the business's clock decides.
        (datetime(2026, 12, 14, 3, tzinfo=UTC), "next_week", NY,
         (date(2026, 12, 14), date(2026, 12, 20))),
        (datetime(2026, 12, 14, 3, tzinfo=UTC), "next_week", UTC,
         (date(2026, 12, 21), date(2026, 12, 27))),
        (SENT, "this_week", NY, (date(2026, 12, 4), date(2026, 12, 6))),
        (datetime(2026, 12, 13, 20, tzinfo=UTC), "this_week", NY,
         (date(2026, 12, 13), date(2026, 12, 13))),
        (datetime(2026, 12, 31, 20, tzinfo=UTC), "tomorrow", NY,
         (date(2027, 1, 1), date(2027, 1, 1))),
        # 9 PM on December 31 in New York is January 1 in UTC: tomorrow is still January 1.
        (datetime(2027, 1, 1, 2, tzinfo=UTC), "tomorrow", NY,
         (date(2027, 1, 1), date(2027, 1, 1))),
    ],
)
def test_a_period_is_counted_in_the_business_time_zone_from_the_email(
    sent, window, zone, days
) -> None:
    assert window_days(window, sent, zone) == days


# ── the earliest slot the rules allow ────────────────────────────────────────


def test_the_earliest_slot_opens_the_period_and_says_why() -> None:
    choice = _slot(_rules())
    assert (choice.start, choice.end) == (_ny(7, 9), _ny(7, 10))
    assert choice.clear == (_ny(7, 8, 45), _ny(7, 10, 15))
    assert "earliest free 60-minute slot" in choice.why and "America/New_York" in choice.why


def test_the_choice_is_the_same_every_time() -> None:
    busy = [(_ny(7, 9), _ny(7, 10))]
    assert len({_slot(_rules(), busy=busy) for _ in range(3)}) == 1


def test_a_calendar_conflict_and_its_buffers_push_the_slot_later() -> None:
    # 10:00-11:00 is busy: 09:00 would end inside its buffer, 11:00 start inside it.
    choice = _slot(_rules(), busy=[(_ny(7, 10), _ny(7, 11))])
    assert choice.start == _ny(7, 11, 30)
    # Without buffers, the slots either side of it are free.
    bare = _rules(buffer_before_minutes=0, buffer_after_minutes=0)
    assert _slot(bare, busy=[(_ny(7, 10), _ny(7, 11))]).start == _ny(7, 9)
    assert _slot(bare, busy=[(_ny(7, 9), _ny(7, 10))]).start == _ny(7, 10)


def test_minimum_notice_is_counted_from_now() -> None:
    # Monday 10:10 AM with a day's notice: Tuesday 10:30 on the half-hour grid.
    now = _ny(7, 10, 10).astimezone(UTC)
    choice = _slot(_rules(), now=now)
    assert choice.start == _ny(8, 10, 30)


@pytest.mark.parametrize(
    "part, parts, start",
    [
        ("morning", {}, _ny(7, 9)),
        ("afternoon", {}, _ny(7, 12)),
        ("morning", {"morning": ["10:00", "12:00"]}, _ny(7, 10)),
        ("afternoon", {"afternoon": ["14:00", "18:00"]}, _ny(7, 14)),
    ],
)
def test_a_part_of_the_day_is_the_business_definition_cut_to_working_hours(
    part, parts, start
) -> None:
    assert _slot(_rules(day_parts=parts), part=part).start == start


def test_a_morning_slot_ends_by_noon_or_moves_to_the_next_morning() -> None:
    busy = [(_ny(7, 9), _ny(7, 11, 30))]
    choice = _slot(_rules(), busy=busy, part="morning")
    assert choice.start == _ny(8, 9)  # 11:30-12:30 would run past the morning


def test_no_slot_is_refused_with_why_never_a_guess() -> None:
    full = [(_ny(d, 0), _ny(d, 23, 59)) for d in range(7, 14)]
    choice = _slot(_rules(), busy=full)
    assert (choice.start, choice.end, choice.clear) == (None, None, None)
    assert choice.why.startswith("no free 60-minute slot from Monday, December 7")
    weekend = _slot(_rules(), first=date(2026, 12, 12), last=date(2026, 12, 13))
    assert weekend.start is None  # closed days are never booked
    late = _slot(_rules(), now=_ny(13, 9).astimezone(UTC))
    assert late.start is None  # every slot is inside the notice


def test_a_time_daylight_saving_skips_is_never_chosen() -> None:
    # Sunday, March 14, 2027 in New York: 2:00-3:00 AM does not exist.
    rules = _rules(hours={"sun": [["01:00", "05:00"]]}, min_notice_minutes=0,
                   buffer_before_minutes=0, buffer_after_minutes=0)
    busy = [(datetime(2027, 3, 14, 6, tzinfo=UTC), datetime(2027, 3, 14, 7, tzinfo=UTC))]
    choice = _slot(rules, busy=busy, first=date(2027, 3, 14), last=date(2027, 3, 14),
                   now=datetime(2027, 3, 1, tzinfo=UTC))
    assert choice.start == datetime(2027, 3, 14, 3, tzinfo=NY)
    assert choice.start.utcoffset() == timedelta(hours=-4)
    assert choice.end - choice.start == HOUR


def test_a_chosen_slot_is_checked_against_the_rules_as_they_stand() -> None:
    rules = _rules()
    assert rules.refuses(_ny(7, 9), _ny(7, 10), SENT) == ""
    assert "notice" in rules.refuses(_ny(7, 9), _ny(7, 10), _ny(6, 10).astimezone(UTC))
    assert "grid" in rules.refuses(_ny(7, 9, 15), _ny(7, 10, 15), SENT)
    assert "working hours" in rules.refuses(_ny(7, 16, 30), _ny(7, 17, 30), SENT)
    assert "working hours" in rules.refuses(_ny(12, 9), _ny(12, 10), SENT)  # a Saturday
