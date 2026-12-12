"""Recurring calendar series as provider records (A2).

Before A2 an accepted recurring series produced no record, so its
ordinary occurrences were invisible.  These tests
replay the genuine A2 probe (tests/olo/google_series_shapes.py) through the
real path — fake Google Calendar API, run_source ingest into SQLite,
identity, the deterministic calendar stage, the provider records and the
series' occurrences as olo.db holds them (olo.series_state) — then vary it offline.  Offline variations test Olo's
handling only; they are not claims about Google.  In particular the
business re-accepting a moved occurrence was not observed live.
"""
from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta

import pytest

from olo.calendar_commitments import event_key
from olo.ledger import get_all_versions, get_current_state
from olo.series_state import series_view
from olo.store import connect
from tests.olo import google_series_shapes as shapes
from tests.olo.test_calendar_commitments import calendar, event

NOW = datetime.fromisoformat(shapes.AFTER)
S1_KEY, S2_KEY = event_key("primary", shapes.S1), event_key("primary", shapes.S2)
OCC2 = f"{shapes.S1}_20261218T160000Z"


# ── helpers ───────────────────────────────────────────────────────────────────

def play(cal, *names: str) -> None:
    for name in names:
        cal.put(*shapes.step(name))
        cal.run()


ALL_STEPS = [name for name, _ in shapes.STEPS]


def contact_of(cal, email: str = shapes.CUSTOMER) -> str:
    [(cid,)] = cal.query("SELECT contact_id FROM contact_identifiers WHERE identifier_value=?",
                         (email,))
    return cid


def view(cal, key: str, *, now: datetime = NOW, days: int = 40) -> dict:
    """The series *key* and its occurrences in ``[now, now + days)``, read from olo.db."""
    cid = record(cal, key)
    conn = connect(cal.db)
    try:
        return series_view(conn, cid, get_current_state(conn, cid), contact_of(cal), now, days)
    finally:
        conn.close()


def occurrences(rec: dict) -> list[tuple]:
    return [(o["original_start"], o["status"], o["start"]) for o in rec["occurrences"]]


def versions(cal, cid: str, *fields: str) -> list[tuple]:
    """``(change, in_force, slot_date)`` of each version (or the named *fields*)."""
    fields = fields or ("change", "in_force", "slot_date")
    conn = connect(cal.db)
    try:
        return [tuple(v[f] for f in fields) for v in get_all_versions(conn, cid)]
    finally:
        conn.close()


def record(cal, key: str) -> str:
    [(cid,)] = cal.query("SELECT id FROM provider_records WHERE provider_key=?", (key,))
    return cid


# ── The genuine probe, step by step ───────────────────────────────────────────

class TestGenuineProbe:
    def test_an_unaccepted_series_is_no_record(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited")
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(0,)]

    def test_accepting_the_master_puts_every_ordinary_occurrence_in_force(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted")
            cid = record(cal, S1_KEY)
            assert versions(cal, cid) == [("scheduled", True, "2026-12-11")]
            assert cal.state(cid)["status"] == "scheduled"
            rec = view(cal, S1_KEY)
            assert (rec["rule"], rec["organiser"], rec["coverage"]) == (
                ["RRULE:FREQ=WEEKLY;COUNT=4"], "counterparty", "complete")
            assert rec["acceptance"]["in_force"] and rec["acceptance"]["accepted_at"] == "2026-11-30T21:40:09.263000Z"
            assert rec["first_start"] == "2026-12-11T16:00:00+00:00"
            assert rec["last_start"] == "2027-01-01T16:00:00+00:00"
            assert occurrences(view(cal, S1_KEY)) == [
                (f"{d}T16:00:00+00:00", "in_force", f"{d}T16:00:00+00:00")
                for d in ("2026-12-11", "2026-12-18", "2026-12-25", "2027-01-01")]
            # The default 14-day horizon holds the first occurrence only.
            assert [o[0] for o in occurrences(view(cal, S1_KEY, days=14))] == [
                "2026-12-11T16:00:00+00:00"]

    def test_a_moved_occurrence_awaits_acceptance_and_only_it_changes(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted", "moved")
            occ = record(cal, event_key("primary", OCC2))
            # Its original slot was held by the business through the series.
            assert versions(cal, occ) == [
                ("occurrence_covered", True, "2026-12-18"),
                ("response_awaited", False, "2026-12-19")]
            st = cal.state(occ)
            assert (st["status"], st["scheduled_date"], st["held_date"], st["slot_date"]) == (
                "awaiting_response", None, "2026-12-18", "2026-12-19")
            # The slot it held is cited to the series acceptance.
            [(held_by,), _] = versions(cal, occ, "source_doc_id")
            assert held_by.startswith(f"{S1_KEY}@2026-11-30T21:40:09")
            rec = view(cal, S1_KEY)
            assert occurrences(rec) == [
                ("2026-12-11T16:00:00+00:00", "in_force", "2026-12-11T16:00:00+00:00"),
                ("2026-12-18T16:00:00+00:00", "pending", None),
                ("2026-12-25T16:00:00+00:00", "in_force", "2026-12-25T16:00:00+00:00"),
                ("2027-01-01T16:00:00+00:00", "in_force", "2027-01-01T16:00:00+00:00")]
            [pending] = [o for o in rec["occurrences"] if o["status"] == "pending"]
            assert pending["in_force"] is False
            assert pending["previous_slot"] == {"date": "2026-12-18",
                                                "start": "2026-12-18T16:00:00+00:00",
                                                "in_force": False}
            assert pending["record_status"] == "awaiting_response"
            assert pending["awaiting"] == {"date": "2026-12-19",
                                           "start": "2026-12-19T16:00:00+00:00",
                                           "via": "calendar", "in_force": False}
            assert versions(cal, record(cal, S1_KEY)) == [("scheduled", True, "2026-12-11")]

    def test_shortening_the_series_removes_dates_without_cancellations(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted", "moved", "shortened")
            s1 = record(cal, S1_KEY)
            assert versions(cal, s1) == [("scheduled", True, "2026-12-11"),
                                         ("recurrence_changed", True, "2026-12-11")]
            rec = view(cal, S1_KEY)
            assert rec["rule"] == [shapes.UNTIL_RULE]
            assert [(o[0][:10], o[1]) for o in occurrences(rec)] == [
                ("2026-12-11", "in_force"), ("2026-12-18", "pending"), ("2026-12-25", "in_force")]

    def test_a_continuation_series_needs_its_own_acceptance(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted", "moved", "shortened", "continued",
                 "continuation_cancelled")
            assert cal.query("SELECT COUNT(*) FROM provider_records WHERE provider_key LIKE ?",
                             (f"{S2_KEY}%",)) == [(0,)]

    def test_a_cancelled_occurrence_is_out_whatever_its_response(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, *ALL_STEPS)
            cal.run()            # the occurrence revisions the acceptance re-queued
            assert occurrences(view(cal, S2_KEY)) == [
                ("2027-01-01T18:00:00+00:00", "cancelled", None),
                ("2027-01-08T18:00:00+00:00", "in_force", "2027-01-08T18:00:00+00:00")]
            occ = record(cal, event_key("primary", f"{shapes.S2}_20270101T180000Z"))
            assert cal.state(occ)["status"] == "cancelled"
            # The first series is untouched by the continuation.
            assert [(o[0][:10], o[1]) for o in occurrences(view(cal, S1_KEY))] == [
                ("2026-12-11", "in_force"), ("2026-12-18", "pending"), ("2026-12-25", "in_force")]

    def test_the_full_replay_is_idempotent(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, *ALL_STEPS)
            cal.run()
            before = cal.query("SELECT record_id, version, change, source_doc_id"
                               " FROM provider_record_versions ORDER BY record_id, version")
            # Every revision delivered again, then every calendar outcome re-decided.
            for _, revisions in shapes.STEPS:
                cal.put(*copy.deepcopy(revisions))
            cal.run()
            conn = connect(cal.db)
            conn.execute("UPDATE signal_resolution SET commitment_status='pending'")
            conn.commit()
            conn.close()
            cal.run()
            after = cal.query("SELECT record_id, version, change, source_doc_id"
                              " FROM provider_record_versions ORDER BY record_id, version")
            assert after == before


# ── Offline variations (Olo's handling; not observed against Google) ──────────

class TestOfflineVariations:
    def test_the_business_accepting_the_moved_occurrence(self, tmp_path) -> None:
        """Not verified against Google: the probe stopped before this step."""
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted", "moved", "shortened")
            moved = shapes.step("shortened")[1]
            cal.put(shapes.revision(moved, updated="2026-11-30T21:50:00.000Z", response="accepted"))
            cal.run()
            occ = record(cal, event_key("primary", OCC2))
            assert versions(cal, occ)[-1] == ("rescheduled", True, "2026-12-19")
            [o] = [o for o in view(cal, S1_KEY)["occurrences"]
                   if o["original_start"].startswith("2026-12-18")]
            assert (o["status"], o["start"], o["via"]) == ("in_force", "2026-12-19T16:00:00+00:00",
                                                           "occurrence")

    def test_an_occurrence_revision_older_than_the_acceptance_is_never_in_force(self, tmp_path) -> None:
        """Out of order: the moved occurrence arrives before the series is
        accepted, and the acceptance is newer than it."""
        with calendar(tmp_path) as cal:
            play(cal, "invited")
            early = shapes.step("moved")[1]          # needsAction at 21:40:38
            cal.put(early)
            cal.run()
            cal.put(shapes.revision(shapes.step("accepted")[0], updated="2026-11-30T21:41:00.000Z"))
            cal.run()
            cal.run()                                # the re-queued occurrence revision
            assert cal.query("SELECT COUNT(*) FROM provider_records WHERE provider_key=?",
                             (event_key("primary", OCC2),)) == [(0,)]
            assert [(o[0][:10], o[1]) for o in occurrences(view(cal, S1_KEY))][:2] == [
                ("2026-12-11", "in_force"), ("2026-12-18", "unsettled")]
            # Google's next revision of the occurrence settles it.
            cal.put(shapes.revision(early, updated="2026-11-30T21:42:00.000Z"))
            cal.run()
            assert [(o[0][:10], o[1]) for o in occurrences(view(cal, S1_KEY))][1] == (
                "2026-12-18", "pending")

    def test_the_series_acceptance_withdrawn_puts_no_occurrence_in_force(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted")
            cal.put(shapes.revision(shapes.step("accepted")[0], updated="2026-11-30T22:00:00.000Z",
                                    response="needsAction", start="2026-12-11T17", sequence=1))
            cal.run()
            assert cal.state(record(cal, S1_KEY))["status"] == "awaiting_response"
            rec = view(cal, S1_KEY)
            assert rec["coverage"] == "not_in_force"
            assert rec["occurrences"] == []

    @pytest.mark.parametrize("change", [{"status": "cancelled"}, {"response": "declined"}])
    def test_a_cancelled_or_declined_series_ends_every_occurrence(self, tmp_path, change) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted")
            cal.put(shapes.revision(shapes.step("accepted")[0],
                                    updated="2026-11-30T22:00:00.000Z", **change))
            cal.run()
            assert cal.state(record(cal, S1_KEY))["status"] == "cancelled"
            assert view(cal, S1_KEY)["coverage"] == "not_in_force"


# ── Horizon, time zones and rules ─────────────────────────────────────────────

def _series(cal, *, rule: str, start: dict, updated: str = "2026-11-20T10:00:00.000Z",
            sid: str = "zone0series0shape000000xyz") -> str:
    cal.put(event(sid, "2026-10-01", updated=updated, organiser_self=False,
                  guests=((shapes.CUSTOMER, "accepted"),), start=start,
                  end=start, recurrence=[rule]))
    cal.run()
    return event_key("primary", sid)


class TestHorizonZonesAndRules:
    def test_the_horizon_includes_its_start_and_excludes_its_end(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted")
            at = datetime(2026, 12, 11, 16, tzinfo=UTC)
            # [12-11 16:00, 12-18 16:00): the slot at the start is in, the one at the end out.
            assert [o[0][:10] for o in occurrences(view(cal, S1_KEY, now=at, days=7))] == ["2026-12-11"]
            later = at + timedelta(microseconds=1)
            assert [o[0][:10] for o in occurrences(view(cal, S1_KEY, now=later, days=7))] == [
                "2026-12-18"]
            assert occurrences(view(cal, S1_KEY, now=later, days=6)) == []
            # No occurrence in the horizon: the series is still in force.
            rec = view(cal, S1_KEY, now=datetime(2027, 3, 1, tzinfo=UTC), days=7)
            assert cal.state(record(cal, S1_KEY))["status"] == "scheduled" and rec["occurrences"] == []

    def test_a_weekly_series_keeps_its_local_time_across_dst(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            key = _series(cal, rule="RRULE:FREQ=WEEKLY;COUNT=3",
                          start={"dateTime": "2027-03-07T09:00:00-05:00",
                                 "timeZone": "America/New_York"})
            rec = view(cal, key, now=datetime(2027, 3, 1, tzinfo=UTC), days=21)
            # US DST begins 2027-03-14: 09:00 local stays 09:00, the offset moves.
            assert [o[2] for o in occurrences(rec)] == [
                "2027-03-07T09:00:00-05:00", "2027-03-14T09:00:00-04:00",
                "2027-03-21T09:00:00-04:00"]

    def test_a_time_zone_change_accepted_by_the_business(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            sid = "zone0series0shape000000xyz"
            key = _series(cal, rule="RRULE:FREQ=WEEKLY;COUNT=3",
                          start={"dateTime": "2026-12-07T09:00:00-05:00",
                                 "timeZone": "America/New_York"})
            start = {"dateTime": "2026-12-07T09:00:00-06:00", "timeZone": "America/Chicago"}
            cal.put(event(sid, "2026-10-01", updated="2026-11-21T10:00:00.000Z",
                          organiser_self=False, guests=((shapes.CUSTOMER, "accepted"),),
                          start=start, end=start, recurrence=["RRULE:FREQ=WEEKLY;COUNT=3"]))
            cal.run()
            rec = view(cal, key, now=datetime(2026, 12, 1, tzinfo=UTC), days=21)
            assert [o[2] for o in occurrences(rec)] == [
                "2026-12-07T09:00:00-06:00", "2026-12-14T09:00:00-06:00",
                "2026-12-21T09:00:00-06:00"]
            assert rec["time_zone"] == "America/Chicago"

    @pytest.mark.parametrize("rule", [
        "RRULE:FREQ=WEEKLY;BYDAY=XX",
        "RRULE:FREQ=HOURLY;COUNT=5",
        "RRULE:FREQ=WEEKLY;COUNT=3;UNTIL=20270101T000000Z",
        "EXRULE:FREQ=WEEKLY",
        "RRULE:FREQ=WEEKLY;INTERVAL=0",
    ])
    def test_an_unreadable_rule_is_reported_never_guessed(self, tmp_path, rule) -> None:
        with calendar(tmp_path) as cal:
            key = _series(cal, rule=rule, start={"dateTime": "2026-12-07T09:00:00-05:00",
                                                 "timeZone": "America/New_York"})
            rec = view(cal, key, now=datetime(2026, 12, 1, tzinfo=UTC), days=30)
            assert rec["acceptance"]["in_force"] is True
            assert rec["coverage"] == "unsupported_rule" and rec["occurrences"] == []

    def test_a_series_without_a_time_zone_is_reported(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            key = _series(cal, rule="RRULE:FREQ=WEEKLY;COUNT=3",
                          start={"dateTime": "2026-12-07T09:00:00-05:00"})
            rec = view(cal, key, now=datetime(2026, 12, 1, tzinfo=UTC))
            assert rec["coverage"] == "unsupported_rule" and rec["occurrences"] == []


# ── Hindsight stays derived; pre-A2 databases ────────────────────────────────

def test_the_projection_never_states_a_series_as_one_date(tmp_path) -> None:
    from olo.projection import desired_documents
    with calendar(tmp_path) as cal:
        play(cal, "invited", "accepted")
        conn = connect(cal.db)
        try:
            docs = desired_documents(conn, "gcal_biz")
        finally:
            conn.close()
    cid = record(cal, S1_KEY)
    content = next(d["content"] for d in docs if d["document_id"] == f"ledger:{cid}:v1")
    assert "recurring series, first occurrence 2026-12-11" in content
    assert "which occurrences are in force is read from olo.db" in content
    assert ", date 2026-12-11" not in content


def test_a_pre_a2_skipped_series_master_becomes_a_record(tmp_path) -> None:
    """An olo.db written before A2 skipped accepted masters as
    'recurring_series'; the next run re-queues them once."""
    with calendar(tmp_path) as cal:
        play(cal, "invited", "accepted")
        conn = connect(cal.db)
        cid = conn.execute("SELECT id FROM provider_records").fetchone()[0]
        # Reconstruct the pre-A2 state: no series record, outcome skipped.
        conn.execute("DELETE FROM provider_record_aliases WHERE record_id=?", (cid,))
        conn.execute("DELETE FROM provider_record_versions WHERE record_id=?", (cid,))
        conn.execute("DELETE FROM provider_records WHERE id=?", (cid,))
        conn.execute("UPDATE signal_resolution SET commitment_status='skipped',"
                     " commitment_outcome='recurring_series', commitment_id=NULL")
        conn.commit()
        conn.close()
        cal.run()
        assert [o for _, o in cal.outcomes()] == ["no_commitment", "applied"]
        assert view(cal, S1_KEY)["coverage"] == "complete"


# ── olo.recurrence on its own ─────────────────────────────────────────────────

def test_exdate_rdate_and_membership() -> None:
    from olo.recurrence import read_series
    series = read_series({"start": {"dateTime": "2026-12-07T09:00:00-05:00",
                                    "timeZone": "America/New_York"},
                          "recurrence": ["RRULE:FREQ=WEEKLY;COUNT=3",
                                         "EXDATE;TZID=America/New_York:20261214T090000",
                                         "RDATE:20261215T140000Z"]})
    assert series.error == ""
    got, cut = series.between(datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC))
    # COUNT counts the excluded date (RFC 5545); the added date is listed.
    assert [o.start for o in got] == ["2026-12-07T09:00:00-05:00", "2026-12-15T09:00:00-05:00",
                                      "2026-12-21T09:00:00-05:00"] and not cut
    assert series.includes("2026-12-21T14:00:00Z") and not series.includes("2026-12-14T14:00:00Z")
    assert series.ends() == {"count": 3} and series.last().start == "2026-12-21T09:00:00-05:00"
    # dateutil 2.9 reads no TZID on RDATE: refused with its reason, never guessed.
    zoned = read_series({"start": {"dateTime": "2026-12-07T09:00:00-05:00",
                                   "timeZone": "America/New_York"},
                         "recurrence": ["RRULE:FREQ=WEEKLY;COUNT=3",
                                        "RDATE;TZID=America/New_York:20261215T090000"]})
    assert "unsupported RDATE parm" in zoned.error


def test_an_all_day_series_expands_by_date() -> None:
    from olo.recurrence import read_series
    series = read_series({"start": {"date": "2026-12-07"},
                          "recurrence": ["RRULE:FREQ=DAILY;INTERVAL=2;COUNT=3"]})
    got, _ = series.between(datetime(2026, 12, 7, 12, tzinfo=UTC), datetime(2026, 12, 12, tzinfo=UTC))
    assert [(o.date, o.start) for o in got] == [("2026-12-07", None), ("2026-12-09", None),
                                                ("2026-12-11", None)]
    assert series.includes("2026-12-09") and not series.includes("2026-12-08")
