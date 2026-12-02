"""A recurring series' rule is the customer's calendar data, so reading it must be bounded and
must never fail the customer's whole context (independent audit V6).

Before the fix:
- ``COUNT=abc`` was refused by the reader, yet ``Series.ends()`` parsed it again with ``int()``,
  so ``olo_customer_context`` raised for every commitment of that customer;
- no COUNT was too large, and ``last()`` listed every occurrence to find the final one;
- BYHOUR/BYMINUTE/BYSECOND were accepted, expanding a "daily" rule into many slots a day;
- dateutil walks a rule from its start until it ends, so a rule that never produces a slot (30
  February) walked to the year 9999, and membership of a distant slot walked every day to it.

Each test goes through the calendar commitment processor (``cal.run``) and reads the result as
the agent does, through ``customer_brief`` or the registered ``olo_customer_context`` tool.
"""

from __future__ import annotations

import time
import tracemalloc
from datetime import UTC, datetime, timedelta

import pytest

from olo.calendar_commitments import event_key
from olo import recurrence
from olo.recurrence import read_series
from tests.olo import google_series_shapes as shapes
from tests.olo.test_calendar_commitments import calendar
from tests.olo import test_recurring_commitments as recurring
from tests.olo.test_recurring_commitments import (
    _series,
    brief,
    call_tool,
    contact_of,
    series_entry,
)

tool_home = (
    recurring.tool_home
)  # fixture: a HERMES_HOME with the olo_customer_context tool

NY = {"dateTime": "2026-12-07T09:00:00-05:00", "timeZone": "America/New_York"}
GOOD = "RRULE:FREQ=WEEKLY;COUNT=3"


def _two_series(cal, rule: str) -> tuple[str, str]:
    """The customer's series with *rule*, and another, ordinary one."""
    bad = _series(cal, rule=rule, start=NY, sid="bad0series0shape000000xyz")
    good = _series(
        cal,
        rule=GOOD,
        start=NY,
        sid="good0series0shape00000xyz",
        updated="2026-11-20T10:05:00.000Z",
    )
    return bad, good


def test_a_malformed_count_is_reported_and_the_customers_context_still_answers(
    tmp_path, tool_home
) -> None:
    with calendar(tmp_path) as cal:
        cal.db = tool_home / "olo" / "olo.db"
        bad, good = _two_series(cal, "RRULE:FREQ=WEEKLY;COUNT=abc")
        b = brief(cal, now=datetime(2026, 12, 1, tzinfo=UTC), days=30)
        out = call_tool({"customer": contact_of(cal), "horizon_days": 30})

    rec = series_entry(b, bad)["recurrence"]
    assert rec["coverage"] == "unsupported_rule" and "COUNT" in rec["coverage_note"]
    assert rec["occurrences"] == [] and rec["ends"] == {} and rec["last_start"] is None
    assert [w for w in b["warnings"] if bad in w and "never assume" in w]
    # The customer's other series is unaffected.
    assert series_entry(b, good)["recurrence"]["coverage"] == "complete"
    assert "error" not in out
    assert [s["key"] for s in out["schedule"]["in_force"]] == [good] * 3


@pytest.mark.parametrize(
    "rule, why",
    [
        ("RRULE:FREQ=DAILY;COUNT=500000", "COUNT=500000"),
        ("RRULE:FREQ=WEEKLY;COUNT=1001", "COUNT=1001"),  # one above MAX_COUNT
        (
            "RRULE:FREQ=DAILY;BYHOUR=0,1,2,3,4,5;BYMINUTE=0,15,30,45;COUNT=500000",
            "BYHOUR",
        ),
        ("RRULE:FREQ=DAILY;BYHOUR=9,10,11", "BYHOUR"),
        ("RRULE:FREQ=WEEKLY;BYMINUTE=0,30", "BYMINUTE"),
        ("RRULE:FREQ=WEEKLY;BYSECOND=1,2", "BYSECOND"),
        (
            "RRULE:FREQ=MONTHLY;BYMONTH=2;BYMONTHDAY=30;COUNT=3",
            "COUNT=3 is not reached",
        ),
        ("RRULE:FREQ=MONTHLY;BYSETPOS=40;BYDAY=MO", "produces no occurrence"),
        # A daily or weekly rule that limits its days could find none, period after period.
        (
            "RRULE:FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30",
            "BYMONTH is not supported with FREQ=DAILY",
        ),
        (
            "RRULE:FREQ=DAILY;INTERVAL=7;BYDAY=MO",
            "BYDAY is not supported with FREQ=DAILY",
        ),
        ("RRULE:FREQ=WEEKLY;BYDAY=1MO", "BYDAY=1MO is not supported"),
    ],
)
def test_an_oversized_or_sub_daily_rule_is_refused_not_expanded(
    tmp_path, rule, why
) -> None:
    with calendar(tmp_path) as cal:
        bad, good = _two_series(cal, rule)
        b = brief(cal, now=datetime(2026, 12, 1, tzinfo=UTC), days=30)
    rec = series_entry(b, bad)["recurrence"]
    assert rec["coverage"] == "unsupported_rule" and why in rec["coverage_note"]
    assert rec["occurrences"] == [] and rec["last_start"] is None
    assert {s["key"] for s in b["schedule"]["in_force"]} == {good}


def test_an_occurrence_with_a_distant_original_start_is_not_searched_for(
    tmp_path,
) -> None:
    sid = "far0series0shape000000xyz"
    with calendar(tmp_path) as cal:
        cal.put(
            shapes.master(
                sid,
                updated="2026-11-20T10:00:00.000Z",
                response="accepted",
                start="2026-12-07T16",
                rule="RRULE:FREQ=DAILY",
                created="2026-11-01T09:00:00.000Z",
            )
        )
        cal.run()
        moved = shapes.occurrence(
            sid,
            "9999-01-04T16",
            updated="2026-11-21T10:00:00.000Z",
            response="accepted",
            start="2026-12-09T16",
            created="2026-11-01T09:00:00.000Z",
        )
        cal.put(moved)
        began = time.perf_counter()
        cal.run()  # before: walked the daily rule to the year 9999 (over 3 s)
        took = time.perf_counter() - began
        b = brief(cal, now=datetime(2026, 12, 1, tzinfo=UTC), days=30)
    assert took < 2, took
    # The series' acceptance is not taken to cover a slot it was not checked to contain.
    assert (
        series_entry(b, event_key("primary", sid))["recurrence"]["coverage"]
        == "complete"
    )


# ── olo.recurrence on its own ─────────────────────────────────────────────────


def _daily(**extra: str) -> object:
    rule = "RRULE:FREQ=DAILY" + "".join(f";{k}={v}" for k, v in extra.items())
    return read_series({"start": NY, "recurrence": [rule]})


def test_the_last_occurrence_is_found_without_keeping_every_occurrence() -> None:
    series = _daily(UNTIL="21151231T235959Z")  # about 32,500 daily occurrences
    tracemalloc.start()
    try:
        last = series.last()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert last.start == "2115-12-31T09:00:00-05:00"
    assert peak < 256 * 1024, peak  # before: a list of every occurrence (megabytes)
    # COUNT keeps its meaning: stock dateutil's 1,000th daily slot, DST included.
    from dateutil.rrule import rrulestr

    counted = _daily(COUNT=str(recurrence.MAX_COUNT))
    oracle = list(rrulestr(counted.lines[0], dtstart=counted.dtstart))[-1]
    assert counted.last().start == oracle.isoformat()


def test_a_rule_that_never_produces_a_slot_is_refused_after_one_walk() -> None:
    """dateutil checks UNTIL only against an occurrence it found, so a rule that finds none
    walks to the year 9999 whatever its end.  Before: every read, window and membership check
    walked again (about 1.8 s each for a daily rule).  Now one walk at read time refuses it."""
    for rule in (
        "RRULE:FREQ=MONTHLY;BYMONTH=2;BYMONTHDAY=30",
        "RRULE:FREQ=YEARLY;BYYEARDAY=366;BYMONTH=1",
    ):
        began = time.perf_counter()
        series = read_series({"start": NY, "recurrence": [rule]})
        took = time.perf_counter() - began
        assert "produces no occurrence" in series.error, rule
        assert took < 2, (rule, took)


def test_membership_is_looked_for_only_between_the_start_and_the_horizon() -> None:
    series = _daily()
    assert series.cut and series.last() is None and series.ends() == {}
    began = time.perf_counter()
    assert not series.includes("9999-01-04T14:00:00Z")
    assert time.perf_counter() - began < 2  # before: every day to the year 9999
    assert not series.includes("2026-12-06T14:00:00Z")  # before the series
    near_horizon = (series.dtstart + recurrence.HORIZON - timedelta(days=3)).astimezone(
        UTC
    )
    assert series.includes(near_horizon.strftime("%Y-%m-%dT%H:%M:%SZ"))
    assert series.includes("2026-12-08T14:00:00Z")


def test_a_window_past_the_horizon_is_reported_as_cut() -> None:
    series = _daily()
    later = series.dtstart + recurrence.HORIZON - timedelta(days=2)
    got, cut = series.between(later, later + timedelta(days=10))
    assert len(got) == 3 and cut  # 2 days and a morning before the horizon
    got, cut = series.between(
        datetime(2026, 12, 7, tzinfo=UTC), datetime(2026, 12, 10, tzinfo=UTC)
    )
    assert len(got) == 3 and not cut


@pytest.mark.parametrize(
    "rule",
    [
        "RRULE:FREQ=WEEKLY;UNTIL=abc",
        "RRULE:FREQ=WEEKLY;UNTIL=99991231T000000Z;BYDAY=XX",
        "RRULE;X-NAME=1:FREQ=DAILY",
        "RRULE:FREQ=DAILY;X-FOO=1",
    ],
)
def test_a_malformed_part_is_refused_never_silently_replaced(rule) -> None:
    assert read_series({"start": NY, "recurrence": [rule]}).error
