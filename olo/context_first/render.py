"""Times and days as Olo writes them, in the business's time zone: the one place they are
written for the agent, the operator and the customer.

The model never computes a weekday or writes a time a customer reads: the run context gives it
a day table to read dates from, every slot a tool returns carries its label, and a reply names
times only through placeholders (``{{new_time}}``, ``{{old_time}}``, ``{{offer_1}}``...) that
``fill`` replaces with labels of the slots the proposal names.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, tzinfo

__all__ = ["PLACEHOLDER", "Unfilled", "day_label", "day_table", "fill", "range_echo",
           "slot_label", "start_label"]

PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


class Unfilled(ValueError):
    """A reply names a placeholder the proposal gives no value for."""


def _clock(at: datetime) -> str:
    return f"{at:%I:%M %p}".lstrip("0")


def day_label(day: date) -> str:
    """``Wed 16 Dec 2026``."""
    return f"{day:%a} {day.day} {day:%b %Y}"


def start_label(start: datetime, zone: tzinfo) -> str:
    """``Wednesday, December 16, 2026, 3:00 PM``, on the business's clock."""
    at = start.astimezone(zone)
    return f"{at:%A, %B} {at.day}, {at.year}, {_clock(at)}"


def slot_label(start: datetime, end: datetime, zone: tzinfo) -> str:
    """``Wednesday, December 16, 2026, 3:00 PM - 4:00 PM``, on the business's clock."""
    return f"{start_label(start, zone)} - {_clock(end.astimezone(zone))}"


def range_echo(first: date, last: date) -> str:
    """``Mon 14 Dec 2026 to Fri 18 Dec 2026``: the days a search covered, as the agent asked."""
    return f"{day_label(first)} to {day_label(last)}"


def day_table(today: date, days: int = 28) -> list[str]:
    """One line per day from *today*, weeks starting on Monday marked, for the model to read
    weekdays and dates from instead of computing them."""
    lines = []
    for n in range(days):
        day = today + timedelta(days=n)
        if day.weekday() == 0 and n:
            lines.append(f"-- week of {day_label(day)} --")
        lines.append(day_label(day) + (" (today)" if n == 0 else ""))
    return lines


def fill(body: str, values: dict[str, str]) -> str:
    """*body* with each placeholder replaced by its value; Unfilled names any without one."""
    missing = sorted({m.group(1) for m in PLACEHOLDER.finditer(body)} - set(values))
    if missing:
        raise Unfilled(", ".join("{{" + m + "}}" for m in missing))
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], body)
