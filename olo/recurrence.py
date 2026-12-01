"""olo/recurrence.py — the occurrences of a recurring calendar series (pure).

A Google Calendar series master carries its RFC 5545 recurrence lines
(``recurrence``: ``RRULE:…``, ``EXDATE…``, ``RDATE…``) and a start with its
IANA time zone.  This module turns that into dated occurrences inside a
bounded window; it never reads olo.db and never decides acceptance
(olo.calendar_commitments and olo.series_state do).

Expansion uses ``dateutil.rrule`` (python-dateutil 2.9.0.post0, already in
every Hermes install: uv.lock pins it through the core dependency
croniter==6.2.4; Olo declares no dependency of its own).  A timed series is
expanded in its own time zone, so a weekly 09:00 America/New_York meeting
stays at 09:00 local time across a DST change.  ``COUNT`` counts excluded
dates (RFC 5545), and ``UNTIL`` ends the series inclusively.

Anything this module cannot read with certainty is refused with a reason,
never approximated: a line other than RRULE/EXDATE/RDATE, a frequency below
a day, COUNT together with UNTIL, an unknown time zone (Google always names
one for a recurring event), a value dateutil rejects, or more occurrences in
a window than ``MAX_OCCURRENCES``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "MAX_OCCURRENCES",
    "Occurrence",
    "Series",
    "occurrence_instant",
    "read_series",
    "window",
]

#: Occurrences returned for one window at most; more is reported, not listed.
MAX_OCCURRENCES = 100

_LINE_NAMES = frozenset({"RRULE", "EXDATE", "RDATE"})
_FREQUENCIES = frozenset({"DAILY", "WEEKLY", "MONTHLY", "YEARLY"})
_PART = re.compile(r"([A-Z]+)=([^;]*)")


@dataclass(frozen=True)
class Occurrence:
    """One occurrence the rule produces (its original slot)."""
    date: str                     # local date, YYYY-MM-DD
    start: Optional[str]          # ISO 8601 with offset; None for an all-day series
    instant: Optional[datetime]   # UTC instant; None for an all-day series


@dataclass(frozen=True)
class Series:
    """A series master's rule, ready to expand (or the reason it cannot be)."""
    lines: tuple[str, ...]
    time_zone: str
    all_day: bool
    dtstart: Optional[datetime]   # aware (timed) or naive midnight (all-day)
    error: str = ""               # non-empty: occurrences cannot be determined

    @property
    def first(self) -> Optional[Occurrence]:
        return None if self.dtstart is None else self._occurrence(self.dtstart)

    def ends(self) -> dict:
        """``{"count": n}``, ``{"until": "…"}`` or ``{}`` (no end) from the RRULE."""
        for line in self.lines:
            if line.upper().startswith("RRULE:"):
                parts = dict(_PART.findall(line[6:].upper()))
                if "COUNT" in parts:
                    return {"count": int(parts["COUNT"])}
                if "UNTIL" in parts:
                    return {"until": parts["UNTIL"]}
        return {}

    def between(self, start: datetime, end: datetime) -> tuple[list[Occurrence], bool]:
        """Occurrences with ``start <= slot < end`` (UTC instants; for an
        all-day series, the dates from ``start``'s to ``end``'s), and whether
        the list was cut at MAX_OCCURRENCES."""
        rules = self._rules()
        lo, hi = self._bound(start), self._bound(end)
        out: list[Occurrence] = []
        for slot in rules.xafter(lo, count=MAX_OCCURRENCES + 1, inc=True):
            if slot >= hi:
                break
            out.append(self._occurrence(slot))
        return out[:MAX_OCCURRENCES], len(out) > MAX_OCCURRENCES

    def last(self) -> Optional[Occurrence]:
        """The final occurrence of a bounded series (COUNT or UNTIL), else None."""
        if not self.ends():
            return None
        slots = list(self._rules())
        return self._occurrence(slots[-1]) if slots else None

    def includes(self, original_start: str) -> bool:
        """The rule produces an occurrence at *original_start* (an
        occurrence's ``originalStartTime``: a dateTime with offset, or a
        date for an all-day series)."""
        slot = self._slot(original_start)
        return slot is not None and slot in self._rules()

    def _occurrence(self, slot: datetime) -> Occurrence:
        """One slot, in the series' own time zone (an RDATE may be in UTC)."""
        if self.all_day:
            return Occurrence(slot.date().isoformat(), None, None)
        local = slot.astimezone(self.dtstart.tzinfo)
        return Occurrence(local.date().isoformat(), local.isoformat(), local.astimezone(UTC))

    def _rules(self):
        from dateutil.rrule import rrulestr
        return rrulestr("\n".join(self.lines), dtstart=self.dtstart, forceset=True)

    def _bound(self, when: datetime) -> datetime:
        if self.all_day:
            return datetime.combine(when.astimezone(UTC).date(), datetime.min.time())
        return when.astimezone(self.dtstart.tzinfo)

    def _slot(self, raw: str) -> Optional[datetime]:
        if self.all_day:
            try:
                return datetime.combine(date.fromisoformat(raw), datetime.min.time())
            except ValueError:
                return None
        instant = occurrence_instant(raw)
        return None if instant is None else instant.astimezone(self.dtstart.tzinfo)


def occurrence_instant(raw: str) -> Optional[datetime]:
    """The UTC instant of a timed slot (``2026-12-18T16:00:00Z``), else None."""
    if not isinstance(raw, str) or "T" not in raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.utcoffset() is not None else None


def read_series(doc: dict) -> Series:
    """The series of a Calendar API master resource (``recurrence`` and
    ``start``), with ``error`` set when its occurrences cannot be determined."""
    lines = tuple(str(x).strip() for x in doc.get("recurrence") or [] if str(x).strip())
    start = doc.get("start") if isinstance(doc.get("start"), dict) else {}
    tz_name = str(start.get("timeZone") or "")
    all_day = bool(start.get("date")) and not start.get("dateTime")

    def refused(why: str, dtstart: Optional[datetime] = None) -> Series:
        return Series(lines, tz_name, all_day, dtstart, why)

    if not lines:
        return refused("the series has no recurrence rule")
    dtstart, why = _dtstart(start, tz_name, all_day)
    if dtstart is None:
        return refused(why)
    why = _unsupported_line(lines)
    if why:
        return refused(why, dtstart)
    series = Series(lines, tz_name, all_day, dtstart)
    try:
        # Parse (and touch) the rule once so a malformed value is reported here.
        rules = series._rules()
        next(iter(rules), None)
    except (ValueError, TypeError, OverflowError, KeyError) as exc:
        return refused(f"the recurrence rule cannot be read: {exc}", dtstart)
    return series


def _dtstart(start: dict, tz_name: str, all_day: bool) -> tuple[Optional[datetime], str]:
    if all_day:
        try:
            return datetime.combine(date.fromisoformat(str(start["date"])), datetime.min.time()), ""
        except (KeyError, ValueError):
            return None, "the series has no readable start date"
    raw = start.get("dateTime")
    try:
        parsed = datetime.fromisoformat(str(raw))
    except ValueError:
        return None, "the series has no readable start time"
    if parsed.utcoffset() is None:
        return None, "the series' start time has no UTC offset"
    if not tz_name:
        return None, ("the series names no time zone, so its occurrences across a DST "
                      "change cannot be placed")
    try:
        zone = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return None, f"the series' time zone {tz_name!r} is unknown"
    return parsed.astimezone(zone), ""


def _unsupported_line(lines: tuple[str, ...]) -> str:
    rrules = 0
    for line in lines:
        name = re.split(r"[;:]", line, maxsplit=1)[0].upper()
        if name not in _LINE_NAMES:
            return f"recurrence line {name!r} is not supported (only RRULE, EXDATE, RDATE)"
        if name != "RRULE":
            continue
        rrules += 1
        if ":" not in line:
            return "an RRULE line has no value"
        parts = dict(_PART.findall(line.split(":", 1)[1].upper()))
        if parts.get("FREQ") not in _FREQUENCIES:
            return (f"recurrence frequency {parts.get('FREQ')!r} is not supported "
                    f"(only {', '.join(sorted(_FREQUENCIES))})")
        if "COUNT" in parts and "UNTIL" in parts:
            return "the RRULE has both COUNT and UNTIL (RFC 5545 forbids it)"
        for name in ("INTERVAL", "COUNT"):
            # dateutil never advances with INTERVAL=0: refuse, never loop.
            if name in parts and not (parts[name].isdigit() and int(parts[name]) >= 1):
                return f"the RRULE's {name} must be a positive integer (got {parts[name]!r})"
    if rrules == 0:
        return "the series has RDATE/EXDATE lines but no RRULE"
    return ""


def window(now: datetime, days: int) -> tuple[datetime, datetime]:
    """``[now, now + days)`` in UTC."""
    start = now.astimezone(UTC)
    return start, start + timedelta(days=days)
