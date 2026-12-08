"""The period a customer asks for, read from their own email (M4 Resolution Hardening, phase C).

``olo.request_window.read_period`` is a closed grammar: "next week", "this week", "tomorrow",
with a part of the day.  Anything else that constrains when is never ignored: the request goes
to a person, with why.  The customer's own current appointment may be named.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from olo.request_window import read_period

pytestmark = pytest.mark.not_integration

SENT = date(2026, 12, 5)
#: The appointment the customer has: Tuesday, December 15, 2026, 3:00 PM in New York.
CURRENT = datetime(2026, 12, 15, 15, tzinfo=ZoneInfo("America/New_York"))


def _read(text: str):
    return read_period(text, reference=SENT, current=CURRENT)


@pytest.mark.parametrize(
    "text, window, part",
    [
        # The live request.
        ("Hey, can I reschedule my appointment? Any day any time next week is good.",
         "next_week", None),
        ("Good morning! Could we move it to next week, mornings if possible?",
         "next_week", "morning"),
        ("Next week in the afternoon would be best.", "next_week", "afternoon"),
        ("Can we do tomorrow afternoon instead?", "tomorrow", "afternoon"),
        ("Could we do it later this week?", "this_week", None),
        ("Any evening next week works for me.", "next_week", "evening"),
        # Naming the appointment they have is not a constraint on the new one.
        ("I have an appointment on Tuesday, December 15, 2026 at 3:00 PM. Could we move it "
         "to next week?", "next_week", None),
        ("Can my appointment on the 15th move to next week?", "next_week", None),
    ],
)
def test_a_period_olo_schedules_by_itself_is_read(text, window, part) -> None:
    period, why = _read(text)
    assert period is not None, why
    assert (period.window, period.part) == (window, part)


@pytest.mark.parametrize(
    "text",
    [
        "Could we move it to early next week?",
        "End of next week would be great.",
        "Next week doesn't work, sorry, can we talk?",
        "Not next week, please.",
        "Next week or the week after?",
        "Tomorrow or next week, whichever.",
        "Next week after 3pm please.",
        "Next week before 11 if possible.",
        "Next week around noon?",
        "Next week, Wednesday or Thursday.",
        "Next week, ideally Wednesday.",
        "Next week on the 9th?",
        "Next week, December 9.",
        "Next week at 10:30?",
        "Next week, mornings or afternoons.",
        "Next week, not mornings.",
        "Next week over lunch?",
        "Next week or the weekend.",
        "This morning or next week?",
        "In two weeks, or next week if not.",
    ],
)
def test_a_period_with_a_constraint_olo_does_not_read_is_never_ignored(text) -> None:
    period, why = _read(text)
    assert period is None and why, (text, period)


@pytest.mark.parametrize(
    "text",
    [
        "Can we reschedule? Let me know what works.",
        "Can I move my appointment to another day?",
    ],
)
def test_a_request_naming_no_period_says_nothing(text) -> None:
    assert _read(text) == (None, "")
