"""Calendar events → provider records (olo.calendar_commitments).

The decision table is tested as a pure function; every other test drives the
real path — GcalAdapter against the loopback fake Google server (Calendar
API-shaped event resources), run_source ingest into SQLite, identity, the
deterministic calendar stage, the provider records (olo.ledger) and the
projection to a fake Hindsight.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from olo.adapters.gcal import GcalAdapter
from olo.calendar_commitments import Current, Revision, decide, event_key
from olo.commitments import CommitmentStageConfig
from olo.ledger import STATUS_CANCELLED, STATUS_SCHEDULED, get_all_versions, get_current_state
from olo.projection import ProjectionConfig, ProjectionLimits
from olo.runner import run_source
from olo.store import connect
from tests.olo.fake_google import FakeGoogleServer
from tests.olo.test_s5_pipeline import Guard, Hindsight

OWNER = "owner@biz.example"
ALICE = "alice@customer.example"
BOB = "bob@other.example"
CAROL = "carol@third.example"


def event(eid: str, day: str, *, updated: str, status: str = "confirmed",
          organiser_self: bool = True, guests=((ALICE, "accepted"),),
          my_response: str = "accepted", summary: str = "Site visit", **extra) -> dict:
    """A Calendar API v3 event resource as events.list returns it."""
    attendees = [{"email": OWNER, "self": True, "organizer": organiser_self,
                  "responseStatus": my_response}]
    attendees += [{"email": e, "responseStatus": r, **({"organizer": True}
                   if not organiser_self and i == 0 else {})} for i, (e, r) in enumerate(guests)]
    organiser = ({"email": OWNER, "self": True} if organiser_self
                 else {"email": guests[0][0], "displayName": "Customer"})
    res = {
        "kind": "calendar#event", "id": eid, "status": status, "summary": summary,
        "created": "2026-11-01T09:00:00.000Z", "updated": updated,
        "start": {"dateTime": f"{day}T15:00:00-05:00", "timeZone": "America/New_York"},
        "end": {"dateTime": f"{day}T16:00:00-05:00", "timeZone": "America/New_York"},
        "organizer": organiser, "attendees": attendees, "iCalUID": f"{eid}@google.com",
        "sequence": 0, "reminders": {"useDefault": True},
    }
    res.update(extra)
    return res


def cancelled(eid: str, *, updated: str, **extra) -> dict:
    """The minimal resource incremental sync returns for a deleted event."""
    return {"kind": "calendar#event", "id": eid, "status": "cancelled", "updated": updated, **extra}


class Calendar:
    """One business: the fake Google calendar and its pipeline."""

    def __init__(self, fake: FakeGoogleServer, tmp_path: Path) -> None:
        from olo.google.http import GoogleClient
        client = GoogleClient(fake.make_credentials("biz", gmail_readonly=True))
        client._access_token = fake.tokens.access_token
        self.fake = fake
        self.adapter = GcalAdapter({"account": "biz", "lookback_days": "30"}, client=client)
        self.db = tmp_path / "biz.db"
        self.hindsight = Hindsight()

    def put(self, *resources: dict) -> None:
        for r in resources:
            self.fake.calendar.put_event(r)

    def run(self):
        result = run_source(
            self.adapter, db_path=self.db,
            commitment=CommitmentStageConfig(),
            projection=ProjectionConfig(client=self.hindsight, bank_id="olo-biz",
                                        usage_guard=Guard(), limits=ProjectionLimits()),
        )
        assert result.status == "succeeded", result.error
        return result

    def query(self, sql: str, params: tuple = ()) -> list:
        conn = connect(self.db)
        try:
            return [tuple(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def record(self, eid: str) -> str:
        """The provider record of calendar event *eid*."""
        [(rid,)] = self.query("SELECT id FROM provider_records WHERE provider_key=?",
                              (event_key("primary", eid),))
        return rid

    def state(self, cid: str) -> dict:
        conn = connect(self.db)
        try:
            return get_current_state(conn, cid)
        finally:
            conn.close()

    def versions(self, cid: str) -> list[tuple]:
        """``(change, slot_date)`` of each version: what the provider changed and the event's
        slot in that revision (for an end, the slot it held)."""
        conn = connect(self.db)
        try:
            return [(v["change"], v["slot_date"]) for v in get_all_versions(conn, cid)]
        finally:
            conn.close()

    def outcomes(self) -> list[tuple[str, str]]:
        return self.query(
            "SELECT s.kind, sr.commitment_outcome FROM signal_resolution sr JOIN signals s"
            " ON s.external_id=sr.signal_id AND s.source=sr.source"
            " WHERE s.kind LIKE 'calendar.event.%' ORDER BY s.occurred_at, s.id")


@contextmanager
def calendar(tmp_path: Path):
    with FakeGoogleServer() as fake:
        yield Calendar(fake, tmp_path)


# ── Decision table ────────────────────────────────────────────────────────────

def _rev(**kw) -> Revision:
    base = dict(key="gcal:primary:e1", status="confirmed", updated="2026-11-20T10:00:00.000000Z",
                date="2027-01-15", original_date=None, bound=True, declined=False, series=False)
    return Revision(**{**base, **kw})


def _cur(**kw) -> Current:
    from datetime import UTC, datetime
    base = dict(record_id="c1", status=STATUS_SCHEDULED, date="2027-01-15",
                latest=datetime(2026, 11, 19, tzinfo=UTC))
    return Current(**{**base, **kw})


@pytest.mark.parametrize("rev, cur, outcome, change", [
    (_rev(), None, "applied", "scheduled"),
    (_rev(), _cur(), "no_change", None),
    (_rev(date="2027-01-20"), _cur(), "applied", "rescheduled"),
    (_rev(status="cancelled", date=None), _cur(), "applied", "cancelled"),
    (_rev(status="cancelled", date=None), None, "no_commitment", None),
    (_rev(status="cancelled", date=None), _cur(status=STATUS_CANCELLED, date=None), "no_change", None),
    (_rev(), _cur(status=STATUS_CANCELLED, date=None), "applied", "restored"),
    (_rev(bound=False), None, "no_commitment", None),
    (_rev(status="tentative"), None, "no_commitment", None),
    (_rev(bound=False, declined=True), _cur(), "applied", "declined"),
    # A2: an accepted series master is the recurring agreement (no longer skipped).
    (_rev(series=True, recurrence=("RRULE:FREQ=WEEKLY",)), None, "applied", "scheduled"),
    (_rev(series=True, bound=False, recurrence=("RRULE:FREQ=WEEKLY",)), None, "no_commitment", None),
    (_rev(series=True, recurrence=("RRULE:FREQ=WEEKLY;COUNT=2",)),
     _cur(recurrence=("RRULE:FREQ=WEEKLY",)), "applied", "recurrence_changed"),
    (_rev(series=True, recurrence=("RRULE:FREQ=WEEKLY",)),
     _cur(recurrence=("RRULE:FREQ=WEEKLY",)), "no_change", None),
    (_rev(updated="2026-11-18T10:00:00.000000Z", date="2027-02-01"), _cur(), "stale_revision", None),
    (_rev(updated=None), None, "no_input", None),
    (_rev(date=None), None, "no_input", None),
])
def test_decision_table(rev, cur, outcome, change) -> None:
    step = decide(rev, cur)
    assert (step.outcome, step.change) == (outcome, change), step.reason


def test_a_reschedule_states_the_new_slot_and_a_cancel_the_slot_it_held() -> None:
    """The scheduled slot a reschedule supersedes is the previous version's; a cancellation
    names the slot the business held (and holds no slot after it)."""
    move = decide(_rev(date="2027-01-20"), _cur())
    assert (move.change, move.slot_date) == ("rescheduled", "2027-01-20")
    cancel = decide(_rev(status="cancelled", date=None), _cur())
    assert (cancel.change, cancel.slot_date) == ("cancelled", "2027-01-15")


# ── Adapter → SQLite → ledger → Hindsight ─────────────────────────────────────

class TestCalendarPipeline:
    def test_a_scheduled_meeting_reaches_the_ledger_and_hindsight(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          description="Bring the floor plans."))
            cal.run()
            cid = cal.record("e1")
            st = cal.state(cid)
            assert (st["status"], st["scheduled_date"], st["record_type"]) == (
                STATUS_SCHEDULED, "2027-01-15", "calendar.event")
            assert st["source_doc_id"] == "gcal:primary:e1@2026-11-20T10:00:00.000000Z"
            assert cal.outcomes() == [("calendar.event.changed", "applied")]
            # The full event document is the immutable evidence (description included).
            [(blob,)] = cal.query("SELECT COUNT(*) FROM content_blobs")
            assert blob == 1
            docs = {d["document_id"]: d for d in cal.hindsight.retained["olo-biz"]}
            [sig_doc] = [d for d in docs.values() if d["document_id"].startswith("sig:")]
            assert sig_doc["metadata"]["provider_record_id"] == cid
            assert f"ledger:{cid}:v1" in docs
            assert "held by the business at 2027-01-15" in docs[f"ledger:{cid}:v1"]["content"]

    def test_reschedule_attendee_edit_and_cancellation(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=((ALICE, "needsAction"),)))
            cal.run()
            cal.put(event("e1", "2027-01-20", updated="2026-11-21T10:00:00.000Z",
                          guests=((ALICE, "needsAction"),)))
            cal.run()
            # Alice accepts and the title changes: an attendee edit, not a new version.
            cal.put(event("e1", "2027-01-20", updated="2026-11-22T10:00:00.000Z",
                          summary="Site visit (confirmed)"))
            cal.run()
            cal.put(cancelled("e1", updated="2026-11-23T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            assert cal.versions(cid) == [
                ("scheduled", "2027-01-15"),
                ("rescheduled", "2027-01-20"),
                ("cancelled", "2027-01-20"),
            ]
            assert cal.state(cid)["status"] == STATUS_CANCELLED
            assert [o for _, o in cal.outcomes()] == ["applied", "applied", "no_change", "applied"]
            # Every revision stays as evidence; the cancellation did not erase any.
            [(n,)] = cal.query("SELECT COUNT(*) FROM signals WHERE kind LIKE 'calendar.event.%'")
            assert n == 4

    def test_a_second_customer_on_the_invite_leaves_the_record_with_none(self, tmp_path) -> None:
        """Decision A (X2): an event with several outside attendees is recorded with no
        counterparty, never held for an operator, and never guessed."""
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cal.put(event("e1", "2027-01-18", updated="2026-11-21T10:00:00.000Z",
                          guests=((ALICE, "accepted"), (BOB, "needsAction"))))
            cal.run()
            cid = cal.record("e1")
            assert [v[0] for v in cal.versions(cid)] == [
                "scheduled", "counterparty_changed", "rescheduled"]
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (cid,)) == [("",)]
            [(status, contact)] = cal.query(
                "SELECT identity_status, contact_id FROM signal_resolution sr JOIN signals s"
                " ON s.external_id=sr.signal_id WHERE s.occurred_at LIKE '2026-11-21%'")
            assert (status, contact) == ("resolved", None)

    def test_unrelated_events_on_the_same_day_stay_distinct(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", summary="Visit"),
                    event("e2", "2027-01-15", updated="2026-11-20T11:00:00.000Z", summary="Review"))
            cal.run()
            a, b = cal.record("e1"), cal.record("e2")
            assert a != b
            cal.put(cancelled("e2", updated="2026-11-22T10:00:00.000Z"))
            cal.run()
            assert cal.state(a)["status"] == STATUS_SCHEDULED
            assert cal.state(b)["status"] == STATUS_CANCELLED

    def test_recurring_series_and_its_exceptions(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("s1", "2027-01-08", updated="2026-11-20T10:00:00.000Z",
                          recurrence=["RRULE:FREQ=WEEKLY;COUNT=6"]))
            cal.run()
            # A2: the business's own series is one record.
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(1,)]
            # One occurrence moves a day; another is cancelled.
            moved = event("s1_20270115T200000Z", "2027-01-16", updated="2026-11-21T10:00:00.000Z",
                          recurringEventId="s1",
                          originalStartTime={"dateTime": "2027-01-15T15:00:00-05:00"})
            gone = cancelled("s1_20270122T200000Z", updated="2026-11-21T11:00:00.000Z",
                             recurringEventId="s1",
                             originalStartTime={"dateTime": "2027-01-22T15:00:00-05:00"})
            cal.put(moved, gone)
            cal.run()
            cid = cal.record("s1_20270115T200000Z")
            # The series acceptance held the original slot; the move changes it.
            assert cal.versions(cid) == [("occurrence_covered", "2027-01-15"),
                                         ("rescheduled", "2027-01-16")]
            gone_cid = cal.record("s1_20270122T200000Z")
            assert cal.versions(gone_cid) == [("occurrence_covered", "2027-01-22"),
                                              ("cancelled", "2027-01-22")]
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(3,)]
            assert [o for _, o in cal.outcomes()] == ["applied", "applied", "applied"]

    def test_older_revision_delivered_late_never_rolls_back(self, tmp_path) -> None:
        """It is recorded as history (Fable, X1 decision 2: a late revision is recorded under
        its own counterparty), and the record's current state stays the newer revision's."""
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-20", updated="2026-11-21T10:00:00.000Z"))
            cal.run()
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            assert cal.versions(cid) == [("scheduled", "2027-01-20"), ("scheduled", "2027-01-15")]
            assert cal.state(cid)["scheduled_date"] == "2027-01-20"
            assert [o for _, o in cal.outcomes()] == ["applied", "applied"]

    def test_expired_sync_token_backfills_and_duplicates_are_harmless(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cal.put(event("e1", "2027-01-19", updated="2026-11-21T10:00:00.000Z"))
            cal.fake.calendar.expire_next_sync = True
            cal.run()                           # 410 → full resync delivers the change
            cid = cal.record("e1")
            assert cal.versions(cid)[-2:] == [("scheduled", "2027-01-15"),
                                              ("rescheduled", "2027-01-19")]
            cal.run()                           # the queued revision arrives again
            cal.run()
            assert len(cal.versions(cid)) == 2
            [(n,)] = cal.query("SELECT COUNT(*) FROM signals WHERE kind='calendar.event.changed'")
            assert n == 2

    # ── X0.5: one provider record per key; the counterparty is a versioned attribute ──

    def _contacts(self, cal, cid: str) -> list[tuple]:
        conn = connect(cal.db)
        try:
            return [(v["change"], v["contact_id"]) for v in get_all_versions(conn, cid)]
        finally:
            conn.close()

    def _contact_of(self, cal, email: str) -> str:
        [(cid,)] = cal.query("SELECT DISTINCT contact_id FROM contact_identifiers"
                             " WHERE identifier_type='email' AND identifier_value=?", (email,))
        return cid

    def test_a_changed_customer_is_reassigned_on_the_one_record(self, tmp_path) -> None:
        from olo.executor.ledger_view import ledger_basis
        from olo.health import backlog, processing
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            alice = self._contact_of(cal, ALICE)
            conn = connect(cal.db)
            before = ledger_basis(conn, cid)
            conn.close()
            cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            carol = self._contact_of(cal, CAROL)
            assert alice != carol
            # Exactly one record for the provider key; the current counterparty is Carol.
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(1,)]
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (cid,)) == [(carol,)]
            # Alice stays in its history; the reassignment is a new version, and the event's
            # state the revision shows is recorded with it as Carol's own (Fable, X1 F2: a
            # holder's state comes only from its own versions).
            assert self._contacts(cal, cid) == [("scheduled", alice),
                                                ("counterparty_changed", carol),
                                                ("scheduled", carol)]
            state = cal.state(cid)
            assert state["contact_id"] == carol and state["scheduled_date"] == "2027-01-15"
            conn = connect(cal.db)
            try:
                assert ledger_basis(conn, cid) != before     # a proposal on v1 is refused
                waiting = processing(conn)["awaiting_operator"]
                unprojected = backlog(conn)["ledger_unprojected"]
            finally:
                conn.close()
            assert waiting == {"identity_ambiguous": 0, "identifier_conflicts": 0,
                               "information_gaps": 0, "handoffs": 0, "approvals": 0,
                               "configuration": 0}
            # The change is a memory in each customer's own timeline, never in both
            # (tests/olo/test_counterparty_records.py); v1 stays Alice's.
            docs = cal.hindsight.docs("olo-biz")
            assert docs[f"ledger:{cid}:v2:ended"]["tags"][0] == f"ent:{alice}"
            assert docs[f"ledger:{cid}:v2"]["tags"][0] == f"ent:{carol}"
            assert docs[f"ledger:{cid}:v3"]["tags"][0] == f"ent:{carol}"
            for doc in (f"ledger:{cid}:v1", f"ledger:{cid}:v2:ended", f"ledger:{cid}:v2",
                        f"ledger:{cid}:v3"):
                assert len([t for t in docs[doc]["tags"] if t.startswith("ent:")]) == 1
            assert unprojected == 0
            # The next revision for the new customer applies as usual, to the same record.
            cal.put(event("e1", "2027-01-17", updated="2026-11-22T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(1,)]
            assert cal.versions(cid)[-1] == ("rescheduled", "2027-01-17")
            assert self._contacts(cal, cid)[-1] == ("rescheduled", carol)
            assert [o for _, o in cal.outcomes()] == ["applied", "applied", "applied"]
            assert cal.query("SELECT name FROM sqlite_master WHERE name='unresolved_matches'") == []

    def test_reassignment_and_reschedule_in_one_revision(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            cal.put(event("e1", "2027-01-18", updated="2026-11-21T10:00:00.000Z",
                          guests=((BOB, "accepted"),)))
            cal.run()
            bob = self._contact_of(cal, BOB)
            assert [a for a, _ in self._contacts(cal, cid)] == ["scheduled", "counterparty_changed",
                                                                 "rescheduled"]
            assert self._contacts(cal, cid)[-1] == ("rescheduled", bob)
            assert cal.state(cid)["scheduled_date"] == "2027-01-18"

    def test_a_replayed_revision_reassigns_once(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            cal.fake.calendar.expire_next_sync = True
            cal.run()                           # 410 → full resync delivers it again
            cal.run()
            assert [a for a, _ in self._contacts(cal, cid)] == ["scheduled", "counterparty_changed",
                                                                 "scheduled"]

    def test_a_deletion_stub_after_reassignment_cancels_for_the_current_customer(
            self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            carol = self._contact_of(cal, CAROL)
            # Google's stub for a deleted event names no attendee.
            cal.put(cancelled("e1", updated="2026-11-22T10:00:00.000Z"))
            cal.run()
            assert cal.state(cid)["status"] == STATUS_CANCELLED
            assert self._contacts(cal, cid) == [
                ("scheduled", self._contact_of(cal, ALICE)), ("counterparty_changed", carol),
                ("scheduled", carol), ("cancelled", carol)]
            assert [o for _, o in cal.outcomes()] == ["applied", "applied", "applied"]

    def test_a_stub_left_without_a_customer_still_cancels_for_the_records(self, tmp_path) -> None:
        """A deletion stub whose identity stayed unresolved (before X0.5 a stub could not
        inherit when it arrived) never reassigns the record to no counterparty."""
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            cal.put(cancelled("e1", updated="2026-11-22T10:00:00.000Z"))
            run_source(cal.adapter, db_path=cal.db)          # ingest only
            conn = connect(cal.db)
            n = conn.execute("UPDATE signal_resolution SET identity_status='unresolved',"
                             " contact_id=NULL WHERE commitment_status='pending'").rowcount
            conn.commit()
            assert n == 1
            conn.close()
            cal.run()
            alice = self._contact_of(cal, ALICE)
            assert self._contacts(cal, cid) == [("scheduled", alice), ("cancelled", alice)]
            assert cal.state(cid)["status"] == STATUS_CANCELLED

    def test_an_event_naming_no_customer(self, tmp_path) -> None:
        """A new event with no counterparty is a record with none (the full lifecycle is in
        tests/olo/test_counterparty_records.py); an existing record whose event drops its
        customer is reassigned to none, keeping the earlier customer in history."""
        with calendar(tmp_path) as cal:
            cal.put(event("n1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=()))
            cal.run()
            assert cal.query("SELECT contact_id FROM provider_records") == [("",)]
            assert [o for _, o in cal.outcomes()] == ["applied"]
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z", guests=()))
            cal.run()
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (cid,)) == [("",)]
            assert self._contacts(cal, cid) == [
                ("scheduled", self._contact_of(cal, ALICE)), ("counterparty_changed", None),
                ("scheduled", None)]
            assert cal.state(cid)["contact_id"] is None

    def test_an_invitation_binds_only_once_accepted(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("i1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          organiser_self=False, my_response="needsAction"))
            cal.run()
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(0,)]
            cal.put(event("i1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                          organiser_self=False, my_response="accepted"))
            cal.run()
            assert cal.versions(cal.record("i1")) == [("scheduled", "2027-01-15")]
            cal.put(event("i1", "2027-01-15", updated="2026-11-22T10:00:00.000Z",
                          organiser_self=False, my_response="declined"))
            cal.run()
            assert cal.state(cal.record("i1"))["status"] == STATUS_CANCELLED
            assert cal.versions(cal.record("i1"))[-1] == ("declined", "2027-01-15")

    def test_calendar_signals_from_before_batch_3_are_processed_once(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            run_source(cal.adapter, db_path=cal.db)          # ingest only
            conn = connect(cal.db)
            conn.execute("UPDATE signal_resolution SET commitment_status='skipped'")
            conn.commit()
            conn.close()
            cal.run()
            assert cal.versions(cal.record("e1")) == [("scheduled", "2027-01-15")]


    def test_revisions_held_for_an_operator_before_x05_are_applied_once(self, tmp_path) -> None:
        """Until X0.5 a revision whose verified customer changed was held ('unresolved',
        'ledger_unresolved').  Such calendar rows are re-queued once and reassigned; a held
        row of any other kind is left exactly as it is."""
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            cid = cal.record("e1")
            cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            run_source(cal.adapter, db_path=cal.db)          # ingest only
            conn = connect(cal.db)
            [held] = [r[0] for r in conn.execute(
                "SELECT sr.signal_id FROM signal_resolution sr JOIN signals s"
                " ON s.external_id=sr.signal_id AND s.source=sr.source"
                " WHERE sr.commitment_status='pending'")]
            cols = [r[1] for r in conn.execute("PRAGMA table_info(signals)")
                    if r[1] not in ("id",)]
            sel = ",".join("'email-held'" if c == "external_id" else
                           "'email.content'" if c == "kind" else c for c in cols)
            conn.execute(f"INSERT INTO signals ({','.join(cols)}) SELECT {sel} FROM signals"
                         " WHERE external_id=?", (held,))
            rcols = [r[1] for r in conn.execute("PRAGMA table_info(signal_resolution)")]
            rsel = ",".join("'email-held'" if c == "signal_id" else c for c in rcols)
            conn.execute(f"INSERT INTO signal_resolution ({','.join(rcols)}) SELECT {rsel}"
                         " FROM signal_resolution WHERE signal_id=?", (held,))
            conn.execute("UPDATE signal_resolution SET commitment_status='unresolved',"
                         " commitment_outcome='ledger_unresolved' WHERE signal_id IN (?, ?)",
                         (held, "email-held"))
            conn.commit()
            conn.close()
            cal.run()
            assert [a for a, _ in self._contacts(cal, cid)] == ["scheduled", "counterparty_changed",
                                                                 "scheduled"]
            assert cal.query("SELECT commitment_status, commitment_outcome FROM signal_resolution"
                             " WHERE signal_id=?", (held,)) == [("resolved", "applied")]
            assert cal.query("SELECT commitment_status, commitment_outcome FROM signal_resolution"
                             " WHERE signal_id='email-held'") == [
                ("unresolved", "ledger_unresolved")]
            cal.run()
            assert [a for a, _ in self._contacts(cal, cid)] == ["scheduled", "counterparty_changed",
                                                                 "scheduled"]

# ── Recurring occurrences share the series' iCalUID (live Google, 2026-11-27) ─

SERIES_UID = "s1@google.com"


def _occurrence(day: str, original: str, *, updated: str, hour: int = 15, **extra) -> dict:
    """A moved or cancelled occurrence as live Google returns it: its own id,
    the series id and original slot, and the *series'* iCalUID."""
    eid = f"s1_{original.replace('-', '')}T200000Z"
    return event(eid, day, updated=updated, recurringEventId="s1", iCalUID=SERIES_UID,
                 originalStartTime={"dateTime": f"{original}T15:00:00-05:00"},
                 start={"dateTime": f"{day}T{hour:02d}:00:00-05:00"},
                 end={"dateTime": f"{day}T{hour + 1:02d}:00:00-05:00"}, **extra)


def _series(cal) -> None:
    cal.put(event("s1", "2026-12-04", updated="2026-11-20T10:00:00.000Z", iCalUID=SERIES_UID,
                  recurrence=["RRULE:FREQ=WEEKLY;COUNT=6"]))
    cal.run()


class TestRecurringOccurrenceIdentity:
    def test_cancelling_one_occurrence_never_cancels_another(self, tmp_path) -> None:
        """Live C5: the 18 Dec occurrence's cancellation was recorded on the
        11 Dec occurrence's record through the shared iCalUID."""
        with calendar(tmp_path) as cal:
            _series(cal)
            cal.put(_occurrence("2026-12-12", "2026-12-11", updated="2026-11-21T10:00:00.000Z"))
            cal.run()
            moved = cal.record("s1_20261211T200000Z")
            # Live shape: the cancelled occurrence is a full resource (title, start, UID).
            cal.put(_occurrence("2026-12-18", "2026-12-18", updated="2026-11-21T11:00:00.000Z",
                                status="cancelled"))
            cal.run()
            assert cal.state(moved)["status"] == STATUS_SCHEDULED
            # A2: its history starts at the slot the series acceptance held.
            assert cal.versions(moved) == [("occurrence_covered", "2026-12-11"),
                                           ("rescheduled", "2026-12-12")]
            assert cal.state(cal.record("s1_20261218T200000Z"))["status"] == STATUS_CANCELLED
            assert [o for _, o in cal.outcomes()] == ["applied", "applied", "applied"]
            assert cal.query("SELECT COUNT(*) FROM provider_record_aliases"
                             " WHERE alias LIKE 'ical:%'") == [(0,)]

    def test_a_minimal_cancellation_stub_finds_only_its_own_occurrence(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            _series(cal)
            cal.put(_occurrence("2026-12-12", "2026-12-11", updated="2026-11-21T10:00:00.000Z"),
                    _occurrence("2026-12-19", "2026-12-18", updated="2026-11-21T10:01:00.000Z"))
            cal.run()
            a, b = cal.record("s1_20261211T200000Z"), cal.record("s1_20261218T200000Z")
            # A stub: id, status and updated only — no title, series or UID.
            cal.put(cancelled("s1_20261218T200000Z", updated="2026-11-22T10:00:00.000Z"))
            cal.run()
            assert cal.state(b)["status"] == STATUS_CANCELLED
            assert cal.state(a)["status"] == STATUS_SCHEDULED

    def test_two_occurrences_on_one_day_stay_two_records(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            _series(cal)
            morning = _occurrence("2026-12-11", "2026-12-11", updated="2026-11-21T10:00:00.000Z",
                                  hour=9)
            evening = dict(_occurrence("2026-12-11", "2026-12-11", updated="2026-11-21T10:01:00.000Z",
                                       hour=17), id="s1_20261211T220000Z",
                           originalStartTime={"dateTime": "2026-12-11T17:00:00-05:00"})
            cal.put(morning, evening)
            cal.run()
            m, e = cal.record("s1_20261211T200000Z"), cal.record("s1_20261211T220000Z")
            assert m != e
            cal.put(dict(evening, status="cancelled", updated="2026-11-22T10:00:00.000Z"))
            cal.run()
            assert cal.state(e)["status"] == STATUS_CANCELLED
            assert cal.state(m)["status"] == STATUS_SCHEDULED

    def test_rescheduling_an_occurrence_twice_updates_only_it(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            _series(cal)
            cal.put(_occurrence("2026-12-12", "2026-12-11", updated="2026-11-21T10:00:00.000Z"),
                    _occurrence("2026-12-18", "2026-12-18", updated="2026-11-21T10:01:00.000Z",
                                hour=16))
            cal.run()
            other = cal.record("s1_20261218T200000Z")
            cal.put(_occurrence("2026-12-14", "2026-12-11", updated="2026-11-22T10:00:00.000Z"))
            cal.run()
            moved = cal.record("s1_20261211T200000Z")
            # A2: each history starts at the slot the series acceptance held.
            assert cal.versions(moved) == [("occurrence_covered", "2026-12-11"),
                                           ("rescheduled", "2026-12-12"),
                                           ("rescheduled", "2026-12-14")]
            # Moved an hour the same day: a change of start, original slot kept.
            assert cal.versions(other) == [("occurrence_covered", "2026-12-18"),
                                           ("rescheduled", "2026-12-18")]
            # The series association is kept apart from the occurrence's identity.
            series = cal.query("SELECT alias, record_id, basis FROM provider_record_aliases"
                               " WHERE alias LIKE 'series:%' ORDER BY alias")
            assert series == [
                ("series:gcal:primary:s1@2026-12-11T15:00:00-05:00", moved, "series_occurrence"),
                ("series:gcal:primary:s1@2026-12-18T15:00:00-05:00", other, "series_occurrence")]

    def test_a_single_event_still_links_by_its_ical_uid(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("e1", "2026-12-10", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            assert cal.query("SELECT alias, record_id FROM provider_record_aliases"
                             " WHERE alias LIKE 'ical:%'") == [("ical:e1@google.com", cal.record("e1"))]
