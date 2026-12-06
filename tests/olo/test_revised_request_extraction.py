"""A customer revises their own pending reschedule (EXTRACTION_ACTIVATION.md §7.12).

Live on 2026-12-05: with December 15 confirmed and their request for December 17
still open, the customer wrote *"I have an appointment with you on Tuesday,
December 15, 2026 at 10:00 AM. Instead of December 17, could we move it to
Friday, December 18, 2026 at 10:00 AM?"*.  The model answered correctly (prior
December 15, proposed December 18), but the verifier counted December 17 as a
competing date and refused the request.

A date the author sets aside ("instead of", "rather than", "no longer works",
"from X to" the new date) is the date being replaced, not a competitor; it is never the new date.  Any other date in the
sentence, an alternative or a range is still refused.
"""

from __future__ import annotations

import pytest

from olo.ledger import get_current_state
from olo.store import connect
from tests.olo.test_calendar_commitments import calendar
from tests.olo.test_live_reschedule_extraction import (
    BOTH,
    CONFIRMED_15,
    CURRENT,
    LIVE_BODY,
    PENDING_17,
    Business,
    request,
)

pytestmark = pytest.mark.not_integration

REVISION = (
    "Instead of December 17, could we move it to Friday, December 18, 2026 at 10:00 AM?"
)
REVISED = f"{CURRENT} {REVISION}"
PENDING_18 = ("customer", "request_change", None, "2026-12-15", "2026-12-18", False)


@pytest.fixture()
def biz(tmp_path):
    with calendar(tmp_path) as cal:
        yield Business(cal, tmp_path)


def _pending_17(biz) -> None:
    row = biz.receive("r1", LIVE_BODY, request(BOTH))
    assert row["commitment_outcome"] == "applied"
    assert biz.versions() == [CONFIRMED_15, PENDING_17]


def _state(biz) -> tuple:
    state = get_current_state(connect(biz.cal.db), biz.appointment)
    return state["scheduled_date"], state["pending_proposed_date"]


@pytest.mark.parametrize(
    "revision",
    [
        REVISION,
        "Rather than the December 17 date, could we move it to Friday, December 18, 2026 at 10:00 AM?",
        "Instead of Thursday, December 17, could we move it to Friday, December 18, 2026?",
        "Could we move it from December 17 to Friday, December 18, 2026 at 10:00 AM?",
        "December 17 no longer works for me, could we do Friday, December 18, 2026 at 10:00 AM?",
        "Thursday, December 17 doesn't work after all, could we do Friday, December 18, 2026?",
    ],
)
def test_a_customer_revising_their_pending_request_replaces_it(biz, revision) -> None:
    _pending_17(biz)
    body = f"Hi, {CURRENT} {revision} Thanks, Joe"
    row = biz.receive(
        "r2", body, request(f"{CURRENT} {revision}", proposed="2026-12-18")
    )
    assert (row["commitment_outcome"], row["commitment_id"]) == (
        "applied",
        biz.appointment,
    )
    assert biz.versions() == [CONFIRMED_15, PENDING_17, PENDING_18]
    assert _state(biz) == ("2026-12-15", "2026-12-18")  # December 15 stays booked


@pytest.mark.parametrize(
    "body, reply, why",
    [
        # The model takes the set-aside date for the new one.
        (
            f"Hi, {REVISED} Thanks, Joe",
            request(REVISED, proposed="2026-12-17"),
            "sets aside",
        ),
        # A third date in the sentence still competes.
        (
            f"Hi, {CURRENT} Instead of December 17, could we move it to Friday, December 18, 2026, "
            "since December 16 is a holiday? Thanks, Joe",
            request(
                f"{CURRENT} Instead of December 17, could we move it to Friday, December 18, "
                "2026, since December 16 is a holiday?",
                proposed="2026-12-18",
            ),
            "compete",
        ),
        # Alternatives after the set-aside date are still alternatives.
        (
            f"Hi, {CURRENT} Instead of December 17, could we do December 18, 2026 or "
            "December 19, 2026? Thanks, Joe",
            request(
                f"{CURRENT} Instead of December 17, could we do December 18, 2026 or "
                "December 19, 2026?",
                proposed="2026-12-18",
            ),
            "alternative",
        ),
        # A date that is not set aside is not the one being replaced.
        (
            f"Hi, {CURRENT} On December 17 I am away, could we move it to Friday, December 18, "
            "2026? Thanks, Joe",
            request(
                f"{CURRENT} On December 17 I am away, could we move it to Friday, December 18, "
                "2026?",
                proposed="2026-12-18",
            ),
            "compete",
        ),
        # "From X to Y" sets X aside only when Y is the new date, not in a range.
        (
            f"Hi, {CURRENT} I am away from December 17 to December 19, could we move it to "
            "Friday, December 18, 2026? Thanks, Joe",
            request(
                f"{CURRENT} I am away from December 17 to December 19, could we move it to "
                "Friday, December 18, 2026?",
                proposed="2026-12-18",
            ),
            "compete",
        ),
        # The model takes the date the customer says no longer works for the new one.
        (
            f"Hi, {CURRENT} Friday, December 18, 2026 no longer works, could we keep "
            "December 17? Thanks, Joe",
            request(
                f"{CURRENT} Friday, December 18, 2026 no longer works, could we keep "
                "December 17?",
                proposed="2026-12-18",
            ),
            "sets aside",
        ),
    ],
)
def test_anything_but_a_set_aside_date_is_still_refused(biz, body, reply, why) -> None:
    _pending_17(biz)
    row = biz.receive("r2", body, reply)
    assert (
        row["commitment_outcome"] == "rejected" and why in row["commitment_reason"]
    ), row
    assert biz.versions() == [CONFIRMED_15, PENDING_17]
    assert _state(biz) == ("2026-12-15", "2026-12-17")
