"""olo/executor/scheduling.py — a business's scheduling rules, and the slots they allow.

The rules are the executor's own configuration (``executor.json``, ``scheduling``): the
business's time zone, its working hours per weekday, the minimum notice before a slot, the
time kept clear before and after other events, and the grid slots start on.  Each is required,
with no default: a business whose rules are missing or incomplete has none
(``Config.scheduling`` is None), never rules guessed.  Only ``day_parts`` is optional: what
"morning", "afternoon" and "evening" mean, each defaulting to its usual span and always cut to
the working hours.

``SchedulingRules.refuses`` says why a concrete slot is not allowed now.  ``free_slots`` lists,
in order, every start on the grid from one day to another, inside the working hours (and a part
of the day, if one is given), at least the notice after now, whose event keeps its length and
is clear of every busy interval by the buffers.  Neither chooses a slot.

Standard library only: the executor runs from a root-owned copy with ``python -I``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from typing import Any, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "DAY_PARTS",
    "Choice",
    "SchedulingRules",
    "free_slots",
]

_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_HHMM = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])|24:00")
#: Each part of the day, in minutes from midnight, unless the business defines it.
DAY_PARTS = {"morning": (0, 12 * 60), "afternoon": (12 * 60, 17 * 60),
             "evening": (17 * 60, 24 * 60)}
_REQUIRED = frozenset({"time_zone", "hours", "min_notice_minutes", "buffer_before_minutes",
                       "buffer_after_minutes", "slot_step_minutes"})
#: Most minutes any one setting may hold: a week.
_MAX_MINUTES = 7 * 24 * 60


def _minutes(value: Any, what: str) -> int:
    if not isinstance(value, str) or not _HHMM.fullmatch(value):
        raise ValueError(f"scheduling.{what}: a time HH:MM, 24-hour")
    hours, _, minutes = value.partition(":")
    return int(hours) * 60 + int(minutes)


def _span(value: Any, what: str) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"scheduling.{what}: a start and an end, [\"HH:MM\", \"HH:MM\"]")
    start, end = _minutes(value[0], what), _minutes(value[1], what)
    if not start < end:
        raise ValueError(f"scheduling.{what}: its start must come before its end, the same day")
    return start, end


def _count(raw: dict[str, Any], name: str, *, least: int, most: int) -> int:
    value = raw[name]
    if not isinstance(value, int) or isinstance(value, bool) or not least <= value <= most:
        raise ValueError(f"scheduling.{name}: a whole number from {least} to {most}")
    return value


def _hours(raw: Any) -> tuple[tuple[tuple[int, int], ...], ...]:
    if not isinstance(raw, dict) or not raw or set(raw) - set(_DAYS):
        raise ValueError(f"scheduling.hours: the open days, each one of {', '.join(_DAYS)}")
    week = []
    for day in _DAYS:
        spans = raw.get(day, [])
        if not isinstance(spans, list):
            raise ValueError(f"scheduling.hours.{day}: a list of [start, end] spans")
        spans = sorted(_span(s, f"hours.{day}") for s in spans)
        if any(a[1] > b[0] for a, b in pairwise(spans)):
            raise ValueError(f"scheduling.hours.{day}: its spans overlap")
        week.append(tuple(spans))
    if not any(week):
        raise ValueError("scheduling.hours: no day is open")
    return tuple(week)


@dataclass(frozen=True)
class SchedulingRules:
    time_zone: str
    #: Per weekday (Monday first), the working spans in minutes from midnight; () is closed.
    hours: tuple[tuple[tuple[int, int], ...], ...]
    min_notice: timedelta
    buffer_before: timedelta
    buffer_after: timedelta
    step: timedelta
    day_parts: tuple[tuple[str, tuple[int, int]], ...]

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.time_zone)

    def part(self, name: str) -> tuple[int, int]:
        return dict(self.day_parts)[name]

    @classmethod
    def load(cls, raw: Any) -> SchedulingRules:
        """The rules ``executor.json`` states, or ValueError naming what is missing or wrong."""
        if not isinstance(raw, dict):
            raise ValueError("scheduling: an object of the business's scheduling rules")
        missing = sorted(_REQUIRED - set(raw))
        if missing:
            raise ValueError(f"scheduling: missing {', '.join(missing)} (none has a default)")
        unknown = sorted(set(raw) - _REQUIRED - {"day_parts"})
        if unknown:
            raise ValueError(f"scheduling: unknown {', '.join(unknown)}")
        zone = raw["time_zone"]
        try:
            ZoneInfo(zone if isinstance(zone, str) and zone else "?")
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(f"scheduling.time_zone: {zone!r} is not an IANA time zone") from None
        parts = raw.get("day_parts", {})
        if not isinstance(parts, dict) or set(parts) - set(DAY_PARTS):
            raise ValueError(f"scheduling.day_parts: any of {', '.join(DAY_PARTS)}")
        step = _count(raw, "slot_step_minutes", least=5, most=24 * 60)
        if (24 * 60) % step:
            raise ValueError("scheduling.slot_step_minutes: must divide the day evenly")
        return cls(
            time_zone=zone,
            hours=_hours(raw["hours"]),
            min_notice=timedelta(minutes=_count(raw, "min_notice_minutes", least=0,
                                                most=_MAX_MINUTES)),
            buffer_before=timedelta(minutes=_count(raw, "buffer_before_minutes", least=0,
                                                   most=_MAX_MINUTES)),
            buffer_after=timedelta(minutes=_count(raw, "buffer_after_minutes", least=0,
                                                  most=_MAX_MINUTES)),
            step=timedelta(minutes=step),
            day_parts=tuple((name, _span(parts[name], f"day_parts.{name}") if name in parts
                             else default) for name, default in DAY_PARTS.items()),
        )

    def refuses(self, start: datetime, end: datetime, now: datetime) -> str:
        """Why these rules do not allow an event from *start* to *end* at *now* (notice, the
        grid, the working hours of its day), or "": a slot chosen earlier is checked again
        before it is made."""
        local, step = start.astimezone(self.zone), int(self.step.total_seconds() // 60)
        minute = local.hour * 60 + local.minute
        # Whole minutes, rounded up: an event ending a second (or a microsecond) after a whole
        # minute occupies that minute too, so it cannot end past the working hours unseen.
        span = -((start - end) // timedelta(minutes=1))
        if start < now + self.min_notice:
            return (f"it starts within the business's"
                    f" {int(self.min_notice.total_seconds() // 60)}-minute notice")
        if local.second or local.microsecond or minute % step:
            return f"it is off the business's {step}-minute grid"
        if not any(a <= minute and minute + span <= b for a, b in self.hours[local.weekday()]):
            return "it is outside the business's working hours"
        return ""

    def describe(self) -> dict[str, Any]:
        """The rules as they are applied, for the agent and the operator."""
        def hhmm(m: int) -> str:
            return f"{m // 60:02d}:{m % 60:02d}"
        return {
            "time_zone": self.time_zone,
            "hours": {d: [[hhmm(a), hhmm(b)] for a, b in spans]
                      for d, spans in zip(_DAYS, self.hours) if spans},
            "min_notice_minutes": int(self.min_notice.total_seconds() // 60),
            "buffer_before_minutes": int(self.buffer_before.total_seconds() // 60),
            "buffer_after_minutes": int(self.buffer_after.total_seconds() // 60),
            "slot_step_minutes": int(self.step.total_seconds() // 60),
            "day_parts": {n: [hhmm(a), hhmm(b)] for n, (a, b) in self.day_parts},
        }


@dataclass(frozen=True)
class Choice:
    """The earliest slot (its start and end, and the span kept clear around it), or None with
    the reason none fits; ``why`` says, either way, what was searched."""

    start: Optional[datetime]
    end: Optional[datetime]
    clear: Optional[tuple[datetime, datetime]]
    why: str


def _local(day: date, minute: int, zone: ZoneInfo) -> Optional[datetime]:
    """*minute* of *day* on the business's clock, or None for a time a DST change skips."""
    naive = datetime.combine(day, time()) + timedelta(minutes=minute)
    at = naive.replace(tzinfo=zone)
    return at if at.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == naive else None


def free_slots(
    rules: SchedulingRules,
    *,
    first: date,
    last: date,
    part: Optional[str],
    length: timedelta,
    busy: list[tuple[datetime, datetime]],
    now: datetime,
) -> Iterator[Choice]:
    """Every start from *first* to *last* (inclusive), in order, that the rules allow for an
    event of *length*, clear of *busy* by the buffers (``why`` is left empty)."""
    zone = rules.zone
    earliest = now + rules.min_notice
    step = int(rules.step.total_seconds() // 60)
    span = int(length.total_seconds() // 60)
    lo, hi = rules.part(part) if part else (0, 24 * 60)
    day = first
    while day <= last:
        for open_, close in rules.hours[day.weekday()]:
            begin, end = max(open_, lo), min(close, hi)
            minute = -(-begin // step) * step                # the grid, from midnight
            while minute + span <= end:
                start = _local(day, minute, zone)
                minute += step
                if start is None or start < earliest:
                    continue
                start = start.astimezone(UTC)                # exact arithmetic across DST
                stop = start + length
                clear = (start - rules.buffer_before, stop + rules.buffer_after)
                if any(b < clear[1] and clear[0] < e for b, e in busy):
                    continue
                yield Choice(start.astimezone(zone), stop.astimezone(zone), clear, "")
        day += timedelta(days=1)
