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
a day or a BYHOUR/BYMINUTE/BYSECOND part, an RRULE part Olo does not read or
names twice, COUNT together with UNTIL, a COUNT above ``MAX_COUNT`` or not
reached within ``HORIZON``, more than ``MAX_RRULES`` RRULE lines or
``MAX_DATES`` RDATE/EXDATE values, an unknown time zone (Google always names
one for a recurring event), a value dateutil rejects, or more occurrences in a
window than ``MAX_OCCURRENCES``.

Every walk is bounded (independent audit V6: the rule is a customer's
calendar data).  dateutil walks a rule from its start, period by period,
until the rule ends, even when no period yields an occurrence; so before any
walk every RRULE is given an end no later than ``HORIZON`` after the series
starts: COUNT becomes the UNTIL of its last occurrence, and an open or more
distant end becomes the horizon.  With at most one occurrence a day, no walk
takes more than about 36,500 steps, and none keeps the occurrences it passes.
A series still going at the horizon is reported as cut there.  A series has
at most ``MAX_RRULES`` rules (independent audit N3: forty rules made one
``last()`` take 2.5 s), so every walk of it costs at most that many such walks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import islice
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = [
    "HORIZON",
    "MAX_COUNT",
    "MAX_DATES",
    "MAX_OCCURRENCES",
    "MAX_RRULES",
    "Occurrence",
    "Series",
    "occurrence_instant",
    "read_series",
    "window",
]

#: Occurrences returned for one window at most; more is reported, not listed.
MAX_OCCURRENCES = 100
#: The longest COUNT expanded; a longer series is refused, not expanded.
MAX_COUNT = 1000
#: How far after its start a series is expanded (100 years of days).
HORIZON = timedelta(days=36525)
#: RRULE lines read in one series (Google Calendar writes one).
MAX_RRULES = 2
#: RDATE and EXDATE values read in one series.
MAX_DATES = 1000

_LINE_NAMES = frozenset({"RRULE", "EXDATE", "RDATE"})
_FREQUENCIES = frozenset({"DAILY", "WEEKLY", "MONTHLY", "YEARLY"})
# The parts read at each frequency.  Never BYHOUR, BYMINUTE or BYSECOND (each
# adds occurrences within a day).  A daily or weekly rule takes no limiting
# part but plain weekdays (BYDAY=MO,TU,WE,TH,FR: Google's "every weekday"), so
# every week has an occurrence: dateutil checks UNTIL only against an
# occurrence, and a period-by-period walk that finds none runs to the year 9999
# (about 2 s daily).  These are the shapes Google Calendar writes.
_BASE_PARTS = frozenset({"FREQ", "INTERVAL", "COUNT", "UNTIL", "WKST"})
_RRULE_PARTS = {
    "DAILY": _BASE_PARTS | {"BYDAY"},
    "WEEKLY": _BASE_PARTS | {"BYDAY"},
    "MONTHLY": _BASE_PARTS | {"BYDAY", "BYMONTHDAY", "BYMONTH", "BYSETPOS"},
    "YEARLY": _BASE_PARTS | {"BYDAY", "BYMONTHDAY", "BYMONTH", "BYSETPOS", "BYYEARDAY",
                             "BYWEEKNO"},
}
_WEEKDAYS = frozenset({"MO", "TU", "WE", "TH", "FR", "SA", "SU"})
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
    walk: tuple[str, ...] = ()    # ``lines`` with every RRULE ended by the horizon
    cut: bool = False             # the series goes on past the horizon

    @property
    def first(self) -> Optional[Occurrence]:
        return None if self.dtstart is None else self._occurrence(self.dtstart)

    @property
    def horizon(self) -> datetime:
        return self.dtstart + HORIZON

    def ends(self) -> dict:
        """``{"count": n}``, ``{"until": "…"}`` or ``{}`` (no end) from the RRULE."""
        for line in self.lines:
            if line.upper().startswith("RRULE:"):
                parts = dict(_PART.findall(line[6:].upper()))
                if parts.get("COUNT", "").isdigit():
                    return {"count": int(parts["COUNT"])}
                if "UNTIL" in parts:
                    return {"until": parts["UNTIL"]}
        return {}

    def between(self, start: datetime, end: datetime) -> tuple[list[Occurrence], bool]:
        """Occurrences with ``start <= slot < end`` (UTC instants; for an
        all-day series, the dates from ``start``'s to ``end``'s), and whether
        the list was cut (at MAX_OCCURRENCES, or at the horizon)."""
        rules = self._rules()
        lo, hi = self._bound(start), self._bound(end)
        out: list[Occurrence] = []
        for slot in rules.xafter(lo, count=MAX_OCCURRENCES + 1, inc=True):
            if slot >= hi:
                break
            out.append(self._occurrence(slot))
        cut = len(out) > MAX_OCCURRENCES or (self.cut and hi > self.horizon)
        return out[:MAX_OCCURRENCES], cut

    def last(self) -> Optional[Occurrence]:
        """The final occurrence of a bounded series (COUNT or UNTIL), else None
        (also when that end lies past the horizon)."""
        if not self.ends() or self.cut:
            return None
        final = None
        for final in self._rules():
            pass
        return None if final is None else self._occurrence(final)

    def includes(self, original_start: str) -> bool:
        """The rule produces an occurrence at *original_start* (an
        occurrence's ``originalStartTime``: a dateTime with offset, or a
        date for an all-day series).  A slot before the series or past its
        horizon is not looked for."""
        slot = self._slot(original_start)
        if slot is None or not self.dtstart <= slot <= self.horizon:
            return False
        return slot in self._rules()

    def _occurrence(self, slot: datetime) -> Occurrence:
        """One slot, in the series' own time zone (an RDATE may be in UTC)."""
        if self.all_day:
            return Occurrence(slot.date().isoformat(), None, None)
        local = slot.astimezone(self.dtstart.tzinfo)
        return Occurrence(local.date().isoformat(), local.isoformat(), local.astimezone(UTC))

    def _rules(self):
        from dateutil.rrule import rrulestr
        return rrulestr("\n".join(self.walk), dtstart=self.dtstart, forceset=True)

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
    try:
        from dateutil.rrule import rrulestr
        rrulestr("\n".join(lines), dtstart=dtstart, forceset=True)  # parses; walks nothing
        walk, cut, why = _bounded(lines, dtstart)
        if why:
            return refused(why, dtstart)
        series = Series(lines, tz_name, all_day, dtstart, walk=walk, cut=cut)
        # Parse (and touch) the rule once so a malformed value is reported here.
        next(iter(series._rules()), None)
    except (ValueError, TypeError, OverflowError, KeyError) as exc:
        return refused(f"the recurrence rule cannot be read: {exc}", dtstart)
    return series


def _stamp(t: datetime) -> str:
    """An RRULE UNTIL no earlier than *t*: UTC for a timed series, floating
    for an all-day one (dateutil requires each to match DTSTART)."""
    if t.microsecond:
        t = t.replace(microsecond=0) + timedelta(seconds=1)
    if t.tzinfo is None:
        return t.strftime("%Y%m%dT%H%M%S")
    return t.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _bounded(lines: tuple[str, ...], dtstart: datetime) -> tuple[tuple[str, ...], bool, str]:
    """*lines* with every RRULE ended by ``dtstart + HORIZON`` at the latest;
    whether the series continues past it; or why it cannot be bounded."""
    from dateutil.rrule import rrulestr
    horizon = dtstart + HORIZON
    walk: list[str] = []
    cut = False
    for line in lines:
        if re.split(r"[;:]", line, maxsplit=1)[0].upper() != "RRULE":
            walk.append(line)
            continue
        fields = [p for p in line.split(":", 1)[1].split(";") if p]
        named = {p.split("=", 1)[0].upper(): p.partition("=")[2] for p in fields}
        kept = [p for p in fields if p.split("=", 1)[0].upper() not in ("COUNT", "UNTIL")]
        # The one walk that may find nothing (a monthly or yearly rule for a date
        # that never comes: at most about 0.3 s, to the year 9999), done here once
        # so that no later walk can.
        probe = rrulestr("RRULE:" + ";".join([*kept, f"UNTIL={_stamp(horizon)}"]),
                         dtstart=dtstart)
        count = int(named["COUNT"]) if "COUNT" in named else 1
        nth = next(islice(probe, count - 1, None), None)
        if nth is None:
            what = f"its COUNT={count} is not reached" if "COUNT" in named else (
                "it produces no occurrence")
            return (), False, (f"the RRULE cannot be expanded: {what} within "
                               f"{HORIZON.days // 365} years of the series' start")
        if "COUNT" in named:
            # COUNT is the UNTIL of its last occurrence.
            end = _stamp(nth)
        elif "UNTIL" in named and named["UNTIL"][:8] <= _stamp(horizon)[:8]:
            walk.append(line)
            continue
        else:
            end, cut = _stamp(horizon), True
        walk.append("RRULE:" + ";".join([*kept, f"UNTIL={end}"]))
    return tuple(walk), cut, ""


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
    rrules = dates = 0
    for line in lines:
        name = re.split(r"[;:]", line, maxsplit=1)[0].upper()
        if name not in _LINE_NAMES:
            return f"recurrence line {name!r} is not supported (only RRULE, EXDATE, RDATE)"
        if name != "RRULE":
            dates += len(line.split(":", 1)[-1].split(","))
            if dates > MAX_DATES:
                return f"the series has more than {MAX_DATES} RDATE/EXDATE values"
            continue
        rrules += 1
        if rrules > MAX_RRULES:
            return f"the series has more than {MAX_RRULES} RRULE lines"
        if not line[:6].upper() == "RRULE:":
            return "an RRULE line with parameters, or with no value, is not supported"
        fields = [f for f in line[6:].upper().split(";") if f]
        unread = [f for f in fields if not _PART.fullmatch(f)]
        if unread:
            return f"the RRULE part {unread[0]!r} cannot be read"
        names = [f.split("=", 1)[0] for f in fields]
        if len(set(names)) != len(names):
            return "the RRULE names a part more than once"
        parts = dict(f.split("=", 1) for f in fields)
        freq = parts.get("FREQ")
        if freq not in _FREQUENCIES:
            return (f"recurrence frequency {freq!r} is not supported "
                    f"(only {', '.join(sorted(_FREQUENCIES))})")
        other = sorted(set(parts) - _RRULE_PARTS[freq])
        if other:
            return f"the RRULE part {other[0]} is not supported with FREQ={freq}"
        if freq == "DAILY" and "BYDAY" in parts and parts.get("INTERVAL", "1") != "1":
            # Every 7th day from a Tuesday is never a Monday: no week would have one.
            return "the RRULE part BYDAY is not supported with FREQ=DAILY and an INTERVAL"
        if freq in ("DAILY", "WEEKLY") and not set(
                parts.get("BYDAY", "MO").split(",")) <= _WEEKDAYS:
            # RFC 5545: a numbered BYDAY only with MONTHLY or YEARLY.
            return f"the RRULE's BYDAY={parts['BYDAY']} is not supported with FREQ={freq}"
        if "COUNT" in parts and "UNTIL" in parts:
            return "the RRULE has both COUNT and UNTIL (RFC 5545 forbids it)"
        for name in ("INTERVAL", "COUNT"):
            # dateutil never advances with INTERVAL=0: refuse, never loop.
            if name in parts and not (parts[name].isdigit() and int(parts[name]) >= 1):
                return f"the RRULE's {name} must be a positive integer (got {parts[name]!r})"
        if "COUNT" in parts and int(parts["COUNT"]) > MAX_COUNT:
            return (f"the RRULE's COUNT={parts['COUNT']} is more than the {MAX_COUNT} "
                    "occurrences Olo expands")
    if rrules == 0:
        return "the series has RDATE/EXDATE lines but no RRULE"
    return ""


def window(now: datetime, days: int) -> tuple[datetime, datetime]:
    """``[now, now + days)`` in UTC."""
    start = now.astimezone(UTC)
    return start, start + timedelta(days=days)
