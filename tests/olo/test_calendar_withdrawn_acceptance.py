"""Withdrawn calendar acceptance (pre-M4 A1).

The genuine Google probe (tests/olo/google_probe_shapes.py) showed: when the
customer moved an appointment the business had accepted, Google reset the
business's response to ``needsAction``.  Olo then kept reporting the old
slot as the scheduled, confirmed appointment.  Since X1 that state is provider
state: the event at its current slot, awaiting the business's response
(``awaiting_response``), with the last slot the business held as history only.
These tests drive the real path (fake Google Calendar API → run_source →
identity → the deterministic calendar stage → provider records → projection)
with the probe's
own sanitized revisions, then with offline variations of the same signal
(time-only and same-slot changes, repeated moves, decline, cancellation),
which test Olo's handling only: Google was observed resetting acceptance for
a date-and-time move, not for those edit types.
"""
from __future__ import annotations

import pytest

from olo.calendar_commitments import decide, event_key
from olo.ledger import (
    STATUS_AWAITING_RESPONSE,
    STATUS_CANCELLED,
    STATUS_SCHEDULED,
    get_all_versions,
)
from olo.store import connect
from tests.olo import google_probe_shapes as probe
from tests.olo.test_calendar_commitments import ALICE, _cur, _rev, calendar, cancelled, event

KEY = event_key("primary", probe.EVENT_ID)


def _versions(cal, cid: str) -> list[tuple]:
    """``(change, in_force, slot_date, slot_start, organizer)`` of each version."""
    conn = connect(cal.db)
    try:
        return [(v["change"], v["in_force"], v["slot_date"], v["slot_start"], v["organizer"])
                for v in get_all_versions(conn, cid)]
    finally:
        conn.close()


def _probe_cid(cal) -> str:
    [(cid,)] = cal.query("SELECT id FROM provider_records WHERE provider_key=?", (KEY,))
    return cid


def _accepted(cal) -> str:
    cal.put(probe.INVITED)
    cal.run()
    cal.put(probe.ACCEPTED)
    cal.run()
    return _probe_cid(cal)


class TestGenuineProbeSequence:
    """The four business-copy revisions Google returned, in order."""

    def test_the_moved_slot_awaits_acceptance_and_the_old_slot_is_not_in_force(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(probe.INVITED)
            cal.run()
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(0,)]
            cal.put(probe.ACCEPTED)
            cal.run()
            cid = _probe_cid(cal)
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"]) == (STATUS_SCHEDULED, "2026-12-10")

            cal.put(probe.MOVED)                       # sequence 1, needsAction
            cal.run()
            st = cal.state(cid)
            # Before A1: status 'scheduled', scheduled_date 2026-12-10, nothing awaited.
            assert st["status"] == STATUS_AWAITING_RESPONSE
            assert (st["scheduled_date"], st["scheduled_start"]) == (None, None)
            # The last slot the business held, kept as history (not in force).
            assert (st["held_date"], st["held_start"]) == ("2026-12-10", "2026-12-10T14:00:00+00:00")
            # The event's current slot, awaiting the business's response.
            assert (st["slot_date"], st["slot_start"]) == ("2026-12-11", "2026-12-11T16:00:00+00:00")
            assert _versions(cal, cid) == [
                ("scheduled", True, "2026-12-10", "2026-12-10T14:00:00+00:00", "counterparty"),
                ("response_awaited", False, "2026-12-11", "2026-12-11T16:00:00+00:00",
                 "counterparty")]

            cal.put(probe.REACCEPTED)                  # the business accepts the revision
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"], st["scheduled_start"]) == (
                STATUS_SCHEDULED, "2026-12-11", "2026-12-11T16:00:00+00:00")
            assert (st["held_date"], st["held_start"]) == (None, None)
            assert _versions(cal, cid)[-1] == (
                "rescheduled", True, "2026-12-11", "2026-12-11T16:00:00+00:00", "counterparty")
            assert [o for _, o in cal.outcomes()] == ["no_commitment", "applied", "applied", "applied"]

    def test_the_projected_state_says_no_slot_is_in_force(self, tmp_path) -> None:
        from olo.projection import desired_documents
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            cal.run()
            conn = connect(cal.db)
            try:
                docs = {d["document_id"]: d for d in desired_documents(conn, "gcal_biz")}
            finally:
                conn.close()
            held = docs[f"ledger:{cid}:v1"]["content"]
            assert held.startswith("SUPERSEDED: version 1 is history, not the current state")
            assert "Current state (version 2): the event is at 2026-12-11" in held
            assert "CURRENT:" not in held
            awaited = docs[f"ledger:{cid}:v2"]
            assert awaited["content"].startswith("CURRENT: version 2")
            assert ("awaits the business's response; the business holds no slot of it"
                    in awaited["content"])
            assert awaited["metadata"]["in_force"] == "false"
            assert awaited["metadata"]["change"] == "response_awaited"
            # Provider state, not a customer request.
            for text in (held, awaited["content"]):
                assert "request" not in text and "confirmed by" not in text


class TestOfflineVariations:
    """Olo's handling of the same signal for edit types Google was not observed on."""

    def test_a_time_only_change_the_same_day(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.revision(probe.ACCEPTED, updated="2026-11-30T09:00:00.000Z",
                                   response="needsAction", start="2026-12-10T17", sequence=1))
            cal.run()
            st = cal.state(cid)
            assert st["status"] == STATUS_AWAITING_RESPONSE
            assert (st["slot_date"], st["slot_start"]) == ("2026-12-10", "2026-12-10T17:00:00+00:00")
            cal.put(probe.revision(probe.ACCEPTED, updated="2026-11-30T09:10:00.000Z",
                                   start="2026-12-10T17", sequence=1))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"], st["scheduled_start"]) == (
                STATUS_SCHEDULED, "2026-12-10", "2026-12-10T17:00:00+00:00")
            assert _versions(cal, cid)[-1][:2] == ("rescheduled", True)

    def test_the_same_slot_awaiting_reacceptance(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.revision(probe.ACCEPTED, updated="2026-11-30T09:00:00.000Z",
                                   response="needsAction", location="Their office", sequence=1))
            cal.run()
            st = cal.state(cid)
            assert st["status"] == STATUS_AWAITING_RESPONSE
            assert st["scheduled_date"] is None
            assert st["slot_date"] == st["held_date"] == "2026-12-10"
            cal.put(probe.revision(probe.ACCEPTED, updated="2026-11-30T09:10:00.000Z",
                                   location="Their office", sequence=1))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"]) == (STATUS_SCHEDULED, "2026-12-10")
            assert _versions(cal, cid)[-1][:3] == ("response_restored", True, "2026-12-10")

    def test_repeated_moves_supersede_and_returning_never_implies_acceptance(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            cal.run()
            cal.put(probe.revision(probe.MOVED, updated="2026-11-30T09:00:00.000Z",
                                   start="2026-12-12T10", sequence=2))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["slot_date"], st["held_date"]) == (
                STATUS_AWAITING_RESPONSE, "2026-12-12", "2026-12-10")
            # Back to the originally accepted slot: still unaccepted.
            cal.put(probe.revision(probe.MOVED, updated="2026-11-30T09:10:00.000Z",
                                   start="2026-12-10T14", sequence=3))
            cal.run()
            st = cal.state(cid)
            assert st["status"] == STATUS_AWAITING_RESPONSE
            assert st["scheduled_date"] is None
            assert st["slot_date"] == st["held_date"] == "2026-12-10"
            # A notes-only edit of the pending revision adds nothing.
            cal.put(probe.revision(probe.MOVED, updated="2026-11-30T09:20:00.000Z",
                                   start="2026-12-10T14", sequence=3, description="Parking at the back"))
            cal.run()
            assert [v[0] for v in _versions(cal, cid)] == [
                "scheduled", "response_awaited", "response_awaited", "response_awaited"]
            assert [o for _, o in cal.outcomes()][-1] == "no_change"

    def test_a_decline_ends_it_without_resurrecting_the_old_slot(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            cal.run()
            cal.put(probe.revision(probe.MOVED, updated="2026-11-30T09:00:00.000Z", response="declined"))
            cal.run()
            st = cal.state(cid)
            # The slot the decline ended is the one the business last held.
            assert (st["status"], st["scheduled_date"], st["slot_date"]) == (
                STATUS_CANCELLED, None, "2026-12-10")
            assert _versions(cal, cid)[-1][:3] == ("declined", False, "2026-12-10")

    def test_the_counterparty_deleting_its_event_is_a_cancellation(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            cal.run()
            # Incremental sync's deletion stub names no organiser: it takes the event's.
            cal.put(cancelled(probe.EVENT_ID, updated="2026-11-30T09:00:00.000Z"))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"]) == (STATUS_CANCELLED, None)
            last = _versions(cal, cid)[-1]
            assert (last[:3], last[4]) == (("cancelled", False, "2026-12-10"), "counterparty")

    def test_a_business_organised_event_deleted_is_the_business_cancellation(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("b1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cal.put(cancelled("b1", updated="2026-11-21T10:00:00.000Z"))
            cal.run()
            [(cid,)] = cal.query("SELECT id FROM provider_records")
            last = _versions(cal, cid)[-1]
            assert (last[:3], last[4]) == (("cancelled", False, "2027-01-15"), "business")

    def test_the_customer_moving_an_accepted_invitation_from_the_suites_fixture(self, tmp_path) -> None:
        """The same rule on the suite's own invitation shape (organiser also an attendee)."""
        with calendar(tmp_path) as cal:
            cal.put(event("i1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          organiser_self=False, my_response="accepted"))
            cal.run()
            cal.put(event("i1", "2027-01-16", updated="2026-11-21T10:00:00.000Z",
                          organiser_self=False, my_response="needsAction",
                          guests=((ALICE, "accepted"),), sequence=1))
            cal.run()
            [(cid,)] = cal.query("SELECT id FROM provider_records")
            assert cal.state(cid)["status"] == STATUS_AWAITING_RESPONSE


class TestRecoveryAndReplay:
    def test_an_interrupted_write_rolls_back_and_applies_once_on_retry(self, tmp_path) -> None:
        import olo.commitments as stage
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            real = stage._record
            calls = {"n": 0}

            def crash(*a, **kw):
                calls["n"] += 1
                raise RuntimeError("worker killed before the commit")

            stage._record = crash
            try:
                from olo.runner import run_source
                with pytest.raises(RuntimeError, match="worker killed"):
                    run_source(cal.adapter, db_path=cal.db,
                               commitment=stage.CommitmentStageConfig())
            finally:
                stage._record = real
            assert calls["n"] == 1
            assert cal.state(cid)["status"] == STATUS_SCHEDULED     # nothing half-written
            assert len(_versions(cal, cid)) == 1
            cal.run()
            assert cal.state(cid)["status"] == STATUS_AWAITING_RESPONSE
            assert len(_versions(cal, cid)) == 2

    def test_replayed_and_resynced_revisions_are_idempotent(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            cal.run()
            cal.fake.calendar.expire_next_sync = True        # 410 → full resync
            cal.run()
            cal.run()
            assert len(_versions(cal, cid)) == 2
            conn = connect(cal.db)
            try:
                conn.execute("UPDATE signal_resolution SET commitment_status='pending'")
                conn.commit()
            finally:
                conn.close()
            cal.run()                                       # every revision re-processed
            assert len(_versions(cal, cid)) == 2
            assert cal.state(cid)["status"] == STATUS_AWAITING_RESPONSE


# ── Decision table rows (pure) ────────────────────────────────────────────────

@pytest.mark.parametrize("rev, cur, change, slot_date", [
    (_rev(bound=False), _cur(), "response_awaited", "2027-01-15"),
    (_rev(bound=False, date="2027-01-20"), _cur(), "response_awaited", "2027-01-20"),
    (_rev(bound=False, date="2027-01-20"), _cur(awaiting=("2027-01-20", None)), None, None),
    (_rev(), _cur(awaiting=("2027-01-20", None)), "response_restored", "2027-01-15"),
    (_rev(date="2027-01-20"), _cur(awaiting=("2027-01-20", None)), "rescheduled", "2027-01-20"),
    (_rev(status="cancelled", date=None, organiser="counterparty"), _cur(), "cancelled",
     "2027-01-15"),
    (_rev(status="cancelled", date=None, organiser="business"), _cur(), "cancelled",
     "2027-01-15"),
    (_rev(bound=False, declined=True, organiser="counterparty"), _cur(), "declined",
     "2027-01-15"),
    (_rev(status="tentative"), _cur(), None, None),
])
def test_withdrawal_decisions(rev, cur, change, slot_date) -> None:
    step = decide(rev, cur)
    assert (step.change, step.slot_date) == (change, slot_date), step.reason
