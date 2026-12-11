"""A business's scheduling rules (M4 Resolution Hardening, phase A).

``olo.executor.scheduling``: the rules are the executor's own configuration, every one required
(no default ever permits a slot), working hours never run overnight, and a slot is checked
against the rules as they stand (the executor re-checks an approved move with them before it
is made: test_executor_safeguards.py).
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from olo.executor.scheduling import SchedulingRules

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


def _rules(**changed) -> SchedulingRules:
    return SchedulingRules.load({**RULES, **changed})


def _ny(day: int, hour: int, minute: int = 0, month: int = 12, year: int = 2026) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=NY)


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


# ── a slot is checked against the rules as they stand ──────────────────────


def test_a_chosen_slot_is_checked_against_the_rules_as_they_stand() -> None:
    rules = _rules()
    assert rules.refuses(_ny(7, 9), _ny(7, 10), SENT) == ""
    assert "notice" in rules.refuses(_ny(7, 9), _ny(7, 10), _ny(6, 10).astimezone(UTC))
    assert "grid" in rules.refuses(_ny(7, 9, 15), _ny(7, 10, 15), SENT)
    assert "working hours" in rules.refuses(_ny(7, 16, 30), _ny(7, 17, 30), SENT)
    assert "working hours" in rules.refuses(_ny(12, 9), _ny(12, 10), SENT)  # a Saturday
