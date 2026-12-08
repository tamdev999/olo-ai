"""olo/request_window.py — the period a customer asks to move their appointment into, read from
their own email by a closed grammar, never by a model.

A request that names no date may name a period instead: "next week", "this week" (what is
left of it) or "tomorrow", optionally with a part of the day ("mornings", "in the afternoon",
"evening").  ``read_period`` finds exactly that, or says why it cannot:

* a period narrowed in a way the grammar does not read ("early next week", "end of this
  week"), set aside ("next week doesn't work"), or two periods named;
* a part of the day set aside, several named, or one that means today ("this morning");
* anything else in the email that constrains when: a date ("the 9th"), a weekday, a clock time, "noon",
  "lunch", "weekend", "today", "in two weeks", "after 3" — unless it is the customer's current
  appointment, which they may name ("my Tuesday, December 15 appointment at 3:00 PM").

What it cannot read goes to a person: it is never ignored.  "Good morning" is a greeting,
and "any day", "any time" constrain nothing.  The days a period covers depend on the
business's time zone and are counted by the executor (``olo.executor.scheduling``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

__all__ = ["Period", "read_period"]


@dataclass(frozen=True)
class Period:
    """A period a customer asked for: one of ``olo.executor.scheduling.WINDOWS``, and the part
    of the day (``morning``, ``afternoon``, ``evening``) or None, each as they wrote it."""

    window: str
    words: str
    part: Optional[str] = None
    part_words: str = ""


_WINDOWS = re.compile(
    r"\b(?P<next_week>next\s+week)\b|\b(?P<this_week>(?:later\s+|rest\s+of\s+)?this\s+week)\b"
    r"|\b(?P<tomorrow>tomorrow)\b",
    re.IGNORECASE,
)
_NARROWED = re.compile(
    r"\b(?:early|late|end|beginning|start|middle|mid|first\s+half|second\s+half|half)"
    r"(?:\s+of)?(?:\s+the)?[\s-]*$",
    re.IGNORECASE,
)
_PARTS = re.compile(r"\b(?P<part>morning|afternoon|evening)s?\b", re.IGNORECASE)
_GREETING = re.compile(r"\bgood\s+(?:morning|afternoon|evening)\b", re.IGNORECASE)
_TODAY_PART = re.compile(r"\b(?:this|yesterday)\s+$", re.IGNORECASE)
#: Words that deny what follows in their clause, and what denies what precedes it.
_DENIED_BEFORE = re.compile(
    r"\b(?:not|no|never|except|other\s+than|instead\s+of|rather\s+than|besides)\b|n['’]t\b",
    re.IGNORECASE,
)
_DENIED_AFTER = re.compile(
    r"\s*(?:is|are|would\s+be)?\s*(?:not|no\s+longer|n['’]t|bad|out|impossible|tricky|hard)\b"
    r"|\s*(?:won['’]t|doesn['’]t|don['’]t|can['’]t|cannot)\b",
    re.IGNORECASE,
)
_CLAUSE = re.compile(r"[.!?;\n—–]|,\s*(?:but|and)\b", re.IGNORECASE)
#: How far before a phrase a word denying it is looked for: the few words right before it.
_DENIAL_REACH = 25
_WEEKDAY = re.compile(r"\b(?P<d>mon|tues|wednes|thurs|fri|satur|sun)days?\b", re.IGNORECASE)
_WEEKDAY_NUMBER = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_CLOCK = re.compile(
    r"\b(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?\s*(?P<ap>[ap])\.?\s?m\b\.?"
    r"|\b(?P<h24>[01]?\d|2[0-3]):(?P<m24>[0-5]\d)\b",
    re.IGNORECASE,
)
_WHEN = re.compile(
    r"\b(?:noon|midday|midnight|lunch(?:time)?|tonight|today|weekends?|o['’]?clock"
    r"|fortnight|months?|weeks?|(?:january|february|march|april|june|july|august|september"
    r"|october|november|december)\b)",
    re.IGNORECASE,
)
#: A day of the month written alone ("the 9th"): a date, unless it is the current appointment's.
_ORDINAL = re.compile(r"\b(?P<n>[0-3]?\d)(?:st|nd|rd|th)\b", re.IGNORECASE)
#: A time given as a bound ("after 3", "before 10am"): never the current appointment's.
_BOUND = re.compile(r"\b(?:after|before|until|till|between|around|by|from)\s+\d", re.IGNORECASE)


def _clause_start(text: str, at: int) -> int:
    return max((m.end() for m in _CLAUSE.finditer(text, 0, at)), default=0)


def _denied(text: str, start: int, end: int) -> bool:
    reach = max(_clause_start(text, start), start - _DENIAL_REACH)
    return bool(_DENIED_BEFORE.search(text, reach, start) or _DENIED_AFTER.match(text, end))


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    out = list(text)
    for a, b in spans:
        out[a:b] = " " * (b - a)
    return "".join(out)


def _windows(text: str) -> tuple[list[tuple[str, re.Match[str]]], str]:
    found = []
    for m in _WINDOWS.finditer(text):
        window = next(k for k, v in m.groupdict().items() if v)
        if _NARROWED.search(text, _clause_start(text, m.start()), m.start()):
            return [], f"'{text[_clause_start(text, m.start()):m.end()].strip()}' narrows the period"
        if _denied(text, m.start(), m.end()):
            return [], f"the customer sets '{m.group(0)}' aside"
        found.append((window, m))
    if len({w for w, _ in found}) > 1:
        return [], f"several periods are named ({', '.join(m.group(0) for _, m in found)})"
    return found, ""


def _parts(text: str) -> tuple[list[tuple[str, re.Match[str]]], str]:
    found = []
    for m in _PARTS.finditer(text):
        today = _TODAY_PART.search(text, max(0, m.start() - 12), m.start())
        if today:
            return [], f"'{today.group(0)}{m.group(0)}' is not a later day"
        if _denied(text, m.start(), m.end()):
            return [], f"the customer sets '{m.group(0)}' aside"
        found.append((m["part"].lower(), m))
    if len({p for p, _ in found}) > 1:
        return [], f"several parts of the day are named ({', '.join(m.group(0) for _, m in found)})"
    return found, ""


def _residue(text: str, current: Optional[datetime], reference: Optional[date]) -> str:
    """What else *text* writes that constrains when, other than the current appointment."""
    from olo.extractor import dated_spans

    allowed = {current.date().isoformat()} if current is not None else set()
    spans = []
    for start, end, dates in dated_spans(text, reference):
        if not dates or not dates <= allowed:
            return f"it also names a date ('{text[start:end].strip()}')"
        spans.append((start, end))
    text = _mask(text, spans)
    bound = _BOUND.search(text)
    if bound:
        return f"it also bounds the time ('{bound.group(0).strip()}...')"
    for m in _ORDINAL.finditer(text):
        if current is None or int(m["n"]) != current.day:
            return f"it also names a date ('{m.group(0).strip()}')"
    for m in _WEEKDAY.finditer(text):
        day = _WEEKDAY_NUMBER[m["d"][:3].lower()]
        if current is None or day != current.weekday():
            return f"it also names a weekday ('{m.group(0).strip()}')"
    for m in _CLOCK.finditer(text):
        h, mm = (m["h"], m["m"]) if m["h"] else (m["h24"], m["m24"])
        hour = int(h) % 12 + (12 if (m["ap"] or "").lower() == "p" else 0) if m["ap"] else int(h)
        if current is None or (hour, int(mm or 0)) != (current.hour, current.minute):
            return f"it also names a time ('{m.group(0).strip()}')"
    other = _WHEN.search(_CLOCK.sub(" ", text))
    return f"it also says '{other.group(0).strip()}'" if other else ""


def read_period(
    text: str, *, reference: Optional[date], current: Optional[datetime] = None
) -> tuple[Optional[Period], str]:
    """The period *text* (a customer's own words) asks for, and ""; or None and why it names
    none Olo can read ("" when it names none at all).  *reference* is the day it was sent, for
    a date written without its year; *current* the appointment's start on its own clock, which
    the customer may name."""
    text = _mask(text, [m.span() for m in _GREETING.finditer(text)])
    windows, why = _windows(text)
    if why or not windows:
        return None, why
    parts, why = _parts(text)
    if why:
        return None, why
    spans = [m.span() for _, m in windows] + [m.span() for _, m in parts]
    why = _residue(_mask(text, spans), current, reference)
    if why:
        return None, why
    (window, first), part = windows[0], parts[0] if parts else None
    return Period(window, first.group(0), part[0] if part else None,
                  part[1].group(0) if part else ""), ""
