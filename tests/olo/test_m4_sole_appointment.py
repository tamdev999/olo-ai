"""A change request naming no appointment (M4 Resolution Hardening, phase B; authorised
2026-12-08): the verified customer's only eligible upcoming appointment is the one they mean.
Zero or several, one of another type, one only a recurring series has, or one of theirs still
awaiting an operator: unresolved, never a guess.  A cancellation, or a change to a delivery,
naming nothing still matches nothing.
"""

from __future__ import annotations

import sqlite3

import pytest

from olo.ledger import (
    STATUS_CANCELLED,
    STATUS_SCHEDULED,
    LedgerEvent,
    OutcomeKind,
    apply_event,
    get_current_state,
    migrate,
)

pytestmark = pytest.mark.not_integration

T = "2026-12-05T00:15:00+00:00"
#: The customer's email: Friday evening, December 4, 2026, in New York.
SENT = "2026-12-05T00:12:13+00:00"


@pytest.fixture()
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    migrate(conn)
    return conn


def _booked(db, key: str, day: str, *, start: str | None = "15:00", kind="meeting",
            contact="cid_a") -> str:
    """The business's commitment *key* on *day* (at *start*, New York; date only if None)."""
    result = apply_event(db, LedgerEvent(
        event_type=kind, contact_id=contact, business_key=key, source_doc_id=f"book:{key}",
        source_kind="email.sent", occurred_at="2026-11-20T00:00:00+00:00",
        actor_role="business", action="commit", confirmed_date=day,
        confirmed_start=f"{day}T{start}:00-05:00" if start else None,
    ), recorded_at=T)
    assert result.outcome == OutcomeKind.CREATED, result
    return result.commitment_id


def _asks(db, action="request_change", *, kind="meeting", doc="req1", contact="cid_a"):
    """The customer's email asking to change their appointment, naming none."""
    return apply_event(db, LedgerEvent(
        event_type=kind, contact_id=contact, business_key="", source_doc_id=doc,
        source_kind="email.received", occurred_at=SENT, actor_role="customer",
        action=action,
    ), recorded_at=T)


def test_the_only_upcoming_appointment_is_the_one_the_customer_means(db) -> None:
    apt = _booked(db, "APT-1", "2026-12-15")
    _booked(db, "APT-0", "2026-11-30")             # past: not eligible
    _booked(db, "APT-X", "2026-12-20", contact="cid_b")  # another customer's
    result = _asks(db)
    assert result.outcome == OutcomeKind.UPDATED and result.commitment_id == apt, result
    assert "only upcoming appointment" in result.message
    state = get_current_state(db, apt)
    assert (state["status"], state["pending_action"], state["pending_proposed_date"]) == (
        STATUS_SCHEDULED, "request_change", None)
    assert state["scheduled_date"] == "2026-12-15"  # a request, nothing moved


def test_a_date_only_appointment_is_eligible_from_its_date(db) -> None:
    apt = _booked(db, "APT-1", "2026-12-15", start=None)
    assert _asks(db).commitment_id == apt


def test_several_upcoming_appointments_are_never_guessed_between(db) -> None:
    _booked(db, "APT-1", "2026-12-15")
    _booked(db, "APT-2", "2026-12-22")
    result = _asks(db)
    assert result.outcome == OutcomeKind.UNRESOLVED and result.commitment_id is None
    assert "2 eligible upcoming appointment(s)" in result.message


def test_upcoming_commitments_of_any_type_count(db) -> None:
    _booked(db, "APT-1", "2026-12-15")
    _booked(db, "ORD-1", "2026-12-18", kind="delivery")
    assert _asks(db).outcome == OutcomeKind.UNRESOLVED


def test_no_upcoming_appointment_matches_nothing(db) -> None:
    _booked(db, "APT-0", "2026-12-04", start="09:00")  # earlier the day they wrote
    result = _asks(db)
    assert result.outcome == OutcomeKind.UNRESOLVED
    assert "0 eligible upcoming appointment(s)" in result.message


def test_the_only_one_of_another_type_is_not_matched(db) -> None:
    _booked(db, "ORD-1", "2026-12-18", kind="delivery")
    result = _asks(db)
    assert result.outcome == OutcomeKind.UNRESOLVED
    assert "of another type than meeting" in result.message


def test_a_cancelled_appointment_is_not_eligible(db) -> None:
    gone = _booked(db, "APT-2", "2026-12-22")
    cancelled = apply_event(db, LedgerEvent(
        event_type="meeting", contact_id="cid_a", business_key="APT-2",
        source_doc_id="cancel:APT-2", source_kind="email.sent",
        occurred_at="2026-11-25T00:00:00+00:00", actor_role="business", action="cancel",
    ), recorded_at=T)
    assert get_current_state(db, cancelled.commitment_id)["status"] == STATUS_CANCELLED
    apt = _booked(db, "APT-1", "2026-12-15")
    assert gone != apt and _asks(db).commitment_id == apt


def test_a_recurring_series_is_never_the_only_appointment(db) -> None:
    apt = _booked(db, "APT-1", "2026-12-15")
    db.execute("INSERT INTO commitment_aliases VALUES"
               " ('recurring:gcal:cal:series1', ?, 'series_occurrence', 'series1', ?)", (apt, T))
    result = _asks(db)
    assert result.outcome == OutcomeKind.UNRESOLVED
    assert "0 eligible" in result.message


def test_a_commitment_awaiting_an_operator_blocks_the_match(db) -> None:
    apt = _booked(db, "APT-1", "2026-12-15")
    # A second keyless delivery on the same past date waits for an operator (L5).
    _booked(db, "", "2026-11-28", kind="delivery")
    waiting = apply_event(db, LedgerEvent(
        event_type="delivery", contact_id="cid_a", business_key="", source_doc_id="d2",
        source_kind="email.sent", occurred_at="2026-11-21T00:00:00+00:00",
        actor_role="business", action="commit", confirmed_date="2026-11-28",
    ), recorded_at=T)
    assert waiting.outcome == OutcomeKind.UNRESOLVED
    result = _asks(db)
    assert result.outcome == OutcomeKind.UNRESOLVED and apt != result.commitment_id
    assert "1 awaiting an operator" in result.message


def test_a_delivery_is_never_matched_without_naming_it(db) -> None:
    _booked(db, "ORD-1", "2026-12-18", kind="delivery")
    result = _asks(db, kind="delivery")
    assert result.outcome == OutcomeKind.UNRESOLVED and result.commitment_id is None


def test_a_cancellation_naming_nothing_still_matches_nothing(db) -> None:
    _booked(db, "APT-1", "2026-12-15")
    result = _asks(db, "cancel")
    assert result.outcome == OutcomeKind.UNRESOLVED and result.commitment_id is None


def test_replaying_the_request_records_it_once(db) -> None:
    apt = _booked(db, "APT-1", "2026-12-15")
    assert _asks(db).outcome == OutcomeKind.UPDATED
    again = _asks(db)
    assert again.outcome == OutcomeKind.UNCHANGED and again.commitment_id == apt
