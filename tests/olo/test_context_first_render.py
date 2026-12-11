"""What code writes and checks without reading meaning: labels, the day table, placeholders,
and whether a quote is the customer's own words."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from olo import quotes
from olo.context_first import render

NY = ZoneInfo("America/New_York")


def test_a_slot_is_labelled_on_the_business_clock() -> None:
    start = datetime(2026, 12, 16, 20, 0, tzinfo=UTC)
    end = datetime(2026, 12, 16, 21, 0, tzinfo=UTC)
    assert render.slot_label(start, end, NY) == "Wednesday, December 16, 2026, 3:00 PM - 4:00 PM"


def test_the_day_table_marks_weeks_and_crosses_the_year() -> None:
    table = render.day_table(date(2026, 12, 30), 7)
    assert table[0] == "Wed 30 Dec 2026 (today)"
    assert "Fri 1 Jan 2027" in table
    assert table.index("-- week of Mon 4 Jan 2027 --") == table.index("Mon 4 Jan 2027") - 1


def test_placeholders_are_filled_and_unknown_ones_named() -> None:
    assert render.fill("Now {{new_time}}, was {{ old_date }}.",
                       {"new_time": "A", "old_date": "B"}) == "Now A, was B."
    with pytest.raises(render.Unfilled, match=r"\{\{offer_2\}\}"):
        render.fill("{{offer_1}} or {{offer_2}}?", {"offer_1": "A"})


@pytest.mark.parametrize("quote, found", [
    ("the day after", True),
    ("The Day After", True),
    ("“afternoons are best.”", True),                 # curly quotes and edge punctuation
    ("can't make our appointment", True),             # typed with a straight apostrophe
    ("the  day\nafter", True),                        # spacing
    ("the week after", False),
    ("an", False),                                    # too short to be evidence
])
def test_a_quote_counts_only_as_the_customers_own_words(quote, found) -> None:
    message = ("Something came up and I can’t make our appointment. Could we move it to the "
               "day after instead? Afternoons are best.")
    assert quotes.verbatim(message, quote) is found
