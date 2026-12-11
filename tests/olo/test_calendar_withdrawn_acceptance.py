"""Withdrawn calendar acceptance (pre-M4 A1).

The genuine Google probe (tests/olo/google_probe_shapes.py) showed: when the
customer moved an appointment the business had accepted, Google reset the
business's response to ``needsAction``.  Olo then kept reporting the old
slot as the scheduled, confirmed appointment.  These tests drive the real
path (fake Google Calendar API → run_source → identity → the deterministic
calendar stage → ledger → projection) with the probe's
own sanitized revisions, then with offline variations of the same signal
(time-only and same-slot changes, repeated moves, decline, cancellation),
which test Olo's handling only: Google was observed resetting acceptance for
a date-and-time move, not for those edit types.
"""
from __future__ import annotations

import pytest

from olo.calendar_commitments import decide, event_key
from olo.ledger import (
    STATUS_CANCELLED,
    STATUS_REACCEPTANCE_PENDING,
    STATUS_RESCHEDULE_PENDING,
    STATUS_SCHEDULED,
    LedgerEvent,
    apply_event,
    get_all_versions,
    get_current_state,
    migrate,
)
from olo.store import connect
from tests.olo import google_probe_shapes as probe
from tests.olo.test_calendar_commitments import ALICE, _cur, _rev, calendar, cancelled, event

KEY = event_key("primary", probe.EVENT_ID)


def _versions(cal, cid: str) -> list[tuple]:
    conn = connect(cal.db)
    try:
        return [(v["actor_role"], v["action"], v["is_confirmed"], v["confirmed_date"],
                 v["proposed_date"], v["proposed_start"]) for v in get_all_versions(conn, cid)]
    finally:
        conn.close()


def _probe_cid(cal) -> str:
    [(cid,)] = cal.query("SELECT id FROM commitments WHERE business_key=?", (KEY,))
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
            assert cal.query("SELECT COUNT(*) FROM commitments") == [(0,)]
            cal.put(probe.ACCEPTED)
            cal.run()
            cid = _probe_cid(cal)
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"]) == (STATUS_SCHEDULED, "2026-12-10")

            cal.put(probe.MOVED)                       # sequence 1, needsAction
            cal.run()
            st = cal.state(cid)
            # Before A1: status 'scheduled', scheduled_date 2026-12-10, no pending request.
            assert st["status"] == STATUS_RESCHEDULE_PENDING
            assert (st["scheduled_date"], st["scheduled_start"]) == (None, None)
            assert (st["withdrawn_date"], st["withdrawn_start"]) == ("2026-12-10", "2026-12-10T14:00:00+00:00")
            assert (st["revision_date"], st["revision_start"]) == ("2026-12-11", "2026-12-11T16:00:00+00:00")
            assert st["confirmed_date"] == "2026-12-10"     # the last agreement, kept as history
            assert _versions(cal, cid) == [
                ("business", "commit", True, "2026-12-10", None, None),
                ("customer", "request_change", False, None, "2026-12-11", "2026-12-11T16:00:00+00:00")]


            cal.put(probe.REACCEPTED)                  # the business accepts the revision
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"], st["scheduled_start"]) == (
                STATUS_SCHEDULED, "2026-12-11", "2026-12-11T16:00:00+00:00")
            assert st["pending_action"] is None and st["withdrawn_date"] is None
            assert _versions(cal, cid)[-1] == ("business", "confirm_change", True, "2026-12-11", None, None)
            assert [o for _, o in cal.outcomes()] == ["no_commitment", "applied", "applied", "applied"]

    def test_the_projected_current_version_says_it_is_not_in_force(self, tmp_path) -> None:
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
            content = docs[f"ledger:{cid}:v1"]["content"]
            assert content.startswith("NOT IN FORCE: version 1 is the last confirmed state")
            assert "changed the calendar event to 2026-12-11" in content
            assert "CURRENT:" not in content


class TestOfflineVariations:
    """Olo's handling of the same signal for edit types Google was not observed on."""

    def test_a_time_only_change_the_same_day(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.revision(probe.ACCEPTED, updated="2026-11-30T09:00:00.000Z",
                                   response="needsAction", start="2026-12-10T17", sequence=1))
            cal.run()
            st = cal.state(cid)
            assert st["status"] == STATUS_RESCHEDULE_PENDING
            assert (st["revision_date"], st["revision_start"]) == ("2026-12-10", "2026-12-10T17:00:00+00:00")
            cal.put(probe.revision(probe.ACCEPTED, updated="2026-11-30T09:10:00.000Z",
                                   start="2026-12-10T17", sequence=1))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"], st["scheduled_start"]) == (
                STATUS_SCHEDULED, "2026-12-10", "2026-12-10T17:00:00+00:00")
            assert _versions(cal, cid)[-1][:2] == ("business", "confirm_change")

    def test_the_same_slot_awaiting_reacceptance(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.revision(probe.ACCEPTED, updated="2026-11-30T09:00:00.000Z",
                                   response="needsAction", location="Their office", sequence=1))
            cal.run()
            st = cal.state(cid)
            assert st["status"] == STATUS_REACCEPTANCE_PENDING
            assert st["scheduled_date"] is None
            assert st["revision_date"] == st["withdrawn_date"] == "2026-12-10"
            cal.put(probe.revision(probe.ACCEPTED, updated="2026-11-30T09:10:00.000Z",
                                   location="Their office", sequence=1))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"]) == (STATUS_SCHEDULED, "2026-12-10")
            assert _versions(cal, cid)[-1][:3] == ("business", "reaffirm", True)

    def test_repeated_moves_supersede_and_returning_never_implies_acceptance(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            cal.run()
            cal.put(probe.revision(probe.MOVED, updated="2026-11-30T09:00:00.000Z",
                                   start="2026-12-12T10", sequence=2))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["revision_date"], st["pending_proposed_date"]) == (
                STATUS_RESCHEDULE_PENDING, "2026-12-12", "2026-12-12")
            # Back to the originally accepted slot: still unaccepted.
            cal.put(probe.revision(probe.MOVED, updated="2026-11-30T09:10:00.000Z",
                                   start="2026-12-10T14", sequence=3))
            cal.run()
            st = cal.state(cid)
            assert st["status"] == STATUS_REACCEPTANCE_PENDING
            assert st["scheduled_date"] is None
            # A notes-only edit of the pending revision adds nothing.
            cal.put(probe.revision(probe.MOVED, updated="2026-11-30T09:20:00.000Z",
                                   start="2026-12-10T14", sequence=3, description="Parking at the back"))
            cal.run()
            assert [v[1] for v in _versions(cal, cid)] == [
                "commit", "request_change", "request_change", "request_change"]
            assert [o for _, o in cal.outcomes()][-1] == "no_change"

    def test_a_decline_ends_it_without_resurrecting_the_old_slot(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            cal.run()
            cal.put(probe.revision(probe.MOVED, updated="2026-11-30T09:00:00.000Z", response="declined"))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"], st["prior_confirmed_date"]) == (
                STATUS_CANCELLED, None, "2026-12-10")
            assert _versions(cal, cid)[-1][:3] == ("business", "cancel", True)

    def test_the_customer_deleting_it_is_the_customers_confirmed_cancellation(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid = _accepted(cal)
            cal.put(probe.MOVED)
            cal.run()
            # Incremental sync's deletion stub names no organiser.
            cal.put(cancelled(probe.EVENT_ID, updated="2026-11-30T09:00:00.000Z"))
            cal.run()
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"]) == (STATUS_CANCELLED, None)
            assert _versions(cal, cid)[-1][:3] == ("customer", "cancel", True)

    def test_a_business_organised_event_deleted_is_the_business_cancellation(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("b1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cal.put(cancelled("b1", updated="2026-11-21T10:00:00.000Z"))
            cal.run()
            [(cid,)] = cal.query("SELECT id FROM commitments")
            assert _versions(cal, cid)[-1][:3] == ("business", "cancel", True)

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
            [(cid,)] = cal.query("SELECT id FROM commitments")
            assert cal.state(cid)["status"] == STATUS_RESCHEDULE_PENDING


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
            assert cal.state(cid)["status"] == STATUS_RESCHEDULE_PENDING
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
            assert cal.state(cid)["status"] == STATUS_RESCHEDULE_PENDING


# ── Decision table rows (pure) ────────────────────────────────────────────────

@pytest.mark.parametrize("rev, cur, action, actor", [
    (_rev(bound=False), _cur(), "request_change", "customer"),
    (_rev(bound=False, date="2027-01-20"), _cur(), "request_change", "customer"),
    (_rev(bound=False, date="2027-01-20"), _cur(revision=("2027-01-20", None)), None, "business"),
    (_rev(), _cur(revision=("2027-01-20", None)), "reaffirm", "business"),
    (_rev(date="2027-01-20"), _cur(revision=("2027-01-20", None)), "confirm_change", "business"),
    (_rev(status="cancelled", date=None, organiser="customer"), _cur(), "cancel", "customer"),
    (_rev(status="cancelled", date=None, organiser="business"), _cur(), "cancel", "business"),
    (_rev(bound=False, declined=True, organiser="customer"), _cur(), "cancel", "business"),
    (_rev(status="tentative"), _cur(), None, "business"),
])
def test_withdrawal_decisions(rev, cur, action, actor) -> None:
    step = decide(rev, cur)
    assert (step.action, step.actor) == (action, actor), step.reason


def test_an_email_change_request_never_withdraws_a_confirmed_slot(tmp_path) -> None:
    """Rule 7: an ordinary customer request leaves the confirmed slot in force."""
    conn = connect(tmp_path / "olo.db")
    try:
        migrate(conn)
        common = dict(event_type="meeting", contact_id="cid_alice", business_key="MTG-1",
                      thread_id="t1")
        r = apply_event(conn, LedgerEvent(**common, source_doc_id="gmail:m1", source_kind="email.content",
                                          occurred_at="2026-11-20T10:00:00+00:00", actor_role="business",
                                          action="commit", confirmed_date="2027-01-15"),
                        recorded_at="2026-11-20T10:00:00+00:00")
        apply_event(conn, LedgerEvent(**common, source_doc_id="gmail:m2", source_kind="email.content",
                                      occurred_at="2026-11-21T10:00:00+00:00", actor_role="customer",
                                      action="request_change", proposed_date="2027-01-20",
                                      prior_confirmed_date="2027-01-15"),
                    recorded_at="2026-11-21T10:00:00+00:00")
        st = get_current_state(conn, r.commitment_id)
        assert (st["status"], st["scheduled_date"], st["pending_proposed_date"]) == (
            STATUS_SCHEDULED, "2027-01-15", "2027-01-20")
        assert st["withdrawn_date"] is None
    finally:
        conn.close()
