"""Recurring calendar commitments (A2).

Before A2 an accepted recurring series produced no commitment, so its
ordinary occurrences were invisible to ``olo_customer_context``.  These tests
replay the genuine A2 probe (tests/olo/google_series_shapes.py) through the
real path — fake Google Calendar API, run_source ingest into SQLite,
identity, the deterministic calendar stage, the ledger, the customer brief
and the Hermes tool — then vary it offline.  Offline variations test Olo's
handling only; they are not claims about Google.  In particular the
business re-accepting a moved occurrence was not observed live.
"""
from __future__ import annotations

import copy
import json
import math
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from olo.agent_context import customer_brief
from olo.calendar_commitments import event_key
from olo.ledger import get_all_versions
from olo.store import connect
from tests.olo import google_probe_shapes as a1
from tests.olo import google_series_shapes as shapes
from tests.olo.test_calendar_commitments import BOB, calendar, event

NOW = datetime.fromisoformat(shapes.AFTER)
S1_KEY, S2_KEY = event_key("primary", shapes.S1), event_key("primary", shapes.S2)
OCC2 = f"{shapes.S1}_20261218T160000Z"
ROOT = Path(__file__).resolve().parents[2]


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


def brief(cal, *, now: datetime = NOW, days: int = 40, email: str = shapes.CUSTOMER) -> dict:
    conn = connect(cal.db)
    try:
        return customer_brief(conn, contact_of(cal, email), now=now, horizon_days=days)
    finally:
        conn.close()


def series_entry(b: dict, key: str) -> dict:
    [entry] = [c for c in b["current"] if c["key"] == key]
    return entry


def occurrences(b: dict, key: str) -> list[tuple]:
    return [(o["original_start"], o["status"], o["start"]) for o in
            series_entry(b, key)["recurrence"]["occurrences"]]


def in_force(b: dict) -> list[tuple]:
    return [(s["start"], s["kind"], s["key"]) for s in b["schedule"]["in_force"]]


def versions(cal, cid: str) -> list[tuple]:
    conn = connect(cal.db)
    try:
        return [(v["actor_role"], v["action"], v["is_confirmed"], v["confirmed_date"],
                 v["proposed_date"]) for v in get_all_versions(conn, cid)]
    finally:
        conn.close()


def commitment(cal, key: str) -> str:
    [(cid,)] = cal.query("SELECT id FROM commitments WHERE business_key=?", (key,))
    return cid


def shifted(resources: list[dict], weeks: int) -> list[dict]:
    """The probe's shapes moved by whole weeks (slots and occurrence ids)."""
    def move(raw: str) -> str:
        t = datetime.fromisoformat(raw) + timedelta(weeks=weeks)
        return t.strftime("%Y-%m-%dT%H:%M:%SZ")
    out = copy.deepcopy(resources)
    for r in out:
        assert not any("UNTIL=" in line for line in r.get("recurrence", []))
        for k in ("start", "end", "originalStartTime"):
            if k in r:
                r[k]["dateTime"] = move(r[k]["dateTime"])
        if "originalStartTime" in r:
            o = r["originalStartTime"]["dateTime"]
            r["id"] = f"{r['recurringEventId']}_{o[:10].replace('-', '')}T{o[11:13]}0000Z"
    return out


# ── Failing before A2: accepted ordinary occurrences were invisible ───────────

@pytest.fixture()
def tool_home(tmp_path, monkeypatch):
    """A HERMES_HOME with the Olo plugin, its olo.db built from calendar events."""
    import hermes_yaml as yaml
    from hermes_cli import plugins
    home = tmp_path / "home"
    shutil.copytree(ROOT / "olo" / "hermes_plugin", home / "plugins" / "olo",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (home / "config.yaml").write_text(yaml.safe_dump({"plugins": {"enabled": ["olo"]}}),
                                      encoding="utf-8")
    (home / "olo").mkdir()
    bundled = tmp_path / "no-bundled-plugins"
    bundled.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_BUNDLED_PLUGINS", str(bundled))
    plugins._reset_plugin_managers_for_tests()
    plugins.discover_plugins()
    yield home
    plugins._reset_plugin_managers_for_tests()


def call_tool(args: dict) -> dict:
    import model_tools
    return json.loads(model_tools.handle_function_call(
        "olo_customer_context", args, task_id="t", session_id="s", tool_call_id="c"))


def test_the_tool_shows_an_accepted_series_ordinary_occurrences(tmp_path, tool_home) -> None:
    """The probe's series, moved to start within a week of the real clock, read
    through the registered Hermes tool exactly as the agent reads it."""
    first = datetime(2026, 12, 11, 16, tzinfo=UTC)
    weeks = max(0, math.ceil((datetime.now(UTC) + timedelta(days=1) - first) / timedelta(weeks=1)))
    with calendar(tmp_path) as cal:
        cal.db = tool_home / "olo" / "olo.db"
        for name in ("invited", "accepted", "moved"):
            cal.put(*shifted(shapes.step(name), weeks))
            cal.run()
        out = call_tool({"customer": contact_of(cal), "horizon_days": 45})
    slots = [s for s in out.get("schedule", {}).get("in_force", [])
             if s.get("kind") == "series_occurrence"]
    # Occurrences 1, 3 and 4 are the business's accepted appointments; 2 was moved.
    assert len(slots) == 3, out.get("current")
    assert all(s["key"] == S1_KEY for s in slots)


def test_the_brief_lists_an_accepted_series(tmp_path) -> None:
    with calendar(tmp_path) as cal:
        play(cal, "invited", "accepted")
        conn = connect(cal.db)
        try:
            b = customer_brief(conn, contact_of(cal))
        finally:
            conn.close()
    series = [c for c in b["current"] if c["key"] == S1_KEY]
    assert len(series) == 1, b["current"]
    assert series[0]["status"] == "scheduled"


# ── The genuine probe, step by step ───────────────────────────────────────────

class TestGenuineProbe:
    def test_an_unaccepted_series_is_no_commitment(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited")
            assert cal.query("SELECT COUNT(*) FROM commitments") == [(0,)]
            b = brief(cal)
            assert b["current"] == [] and b["schedule"]["in_force"] == []

    def test_accepting_the_master_puts_every_ordinary_occurrence_in_force(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted")
            cid = commitment(cal, S1_KEY)
            assert versions(cal, cid) == [("business", "commit", True, "2026-12-11", None)]
            entry = series_entry(brief(cal), S1_KEY)
            assert (entry["kind"], entry["status"], entry["date"]) == ("recurring_series", "scheduled", None)
            rec = entry["recurrence"]
            assert (rec["rule"], rec["organiser"], rec["coverage"]) == (
                ["RRULE:FREQ=WEEKLY;COUNT=4"], "customer", "complete")
            assert rec["acceptance"]["in_force"] and rec["acceptance"]["accepted_at"] == "2026-11-30T21:40:09.263000Z"
            assert rec["first_start"] == "2026-12-11T16:00:00+00:00"
            assert rec["last_start"] == "2027-01-01T16:00:00+00:00"
            assert occurrences(brief(cal), S1_KEY) == [
                (f"{d}T16:00:00+00:00", "in_force", f"{d}T16:00:00+00:00")
                for d in ("2026-12-11", "2026-12-18", "2026-12-25", "2027-01-01")]
            # The default 14-day horizon holds the first occurrence only.
            assert [o[0] for o in occurrences(brief(cal, days=14), S1_KEY)] == [
                "2026-12-11T16:00:00+00:00"]

    def test_a_moved_occurrence_awaits_acceptance_and_only_it_changes(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted", "moved")
            occ = commitment(cal, event_key("primary", OCC2))
            # Its original slot was the business's commitment through the series.
            assert versions(cal, occ) == [
                ("business", "commit", True, "2026-12-18", None),
                ("customer", "request_change", False, None, "2026-12-19")]
            st = cal.state(occ)
            assert (st["status"], st["scheduled_date"], st["withdrawn_date"]) == (
                "reschedule_pending", None, "2026-12-18")
            assert st["source_doc_id"].startswith(f"{S1_KEY}@2026-11-30T21:40:09")
            b = brief(cal)
            assert occurrences(b, S1_KEY) == [
                ("2026-12-11T16:00:00+00:00", "in_force", "2026-12-11T16:00:00+00:00"),
                ("2026-12-18T16:00:00+00:00", "pending", None),
                ("2026-12-25T16:00:00+00:00", "in_force", "2026-12-25T16:00:00+00:00"),
                ("2027-01-01T16:00:00+00:00", "in_force", "2027-01-01T16:00:00+00:00")]
            [pending] = [o for o in series_entry(b, S1_KEY)["recurrence"]["occurrences"]
                         if o["status"] == "pending"]
            assert pending["in_force"] is False
            assert pending["previous_slot"] == {"date": "2026-12-18",
                                                "start": "2026-12-18T16:00:00+00:00",
                                                "in_force": False}
            assert pending["request"] == {"date": "2026-12-19", "start": "2026-12-19T16:00:00+00:00",
                                          "by": "customer", "via": "calendar", "confirmed": False}
            # The occurrence's own entry is the A1 representation.
            entry = series_entry(b, event_key("primary", OCC2))
            assert (entry["kind"], entry["status"], entry["date"]) == (
                "series_occurrence", "reschedule_pending", None)
            assert entry["series"]["series_key"] == S1_KEY
            assert entry["pending_request"]["date"] == "2026-12-19"
            # Neither the old nor the requested slot is in force.
            assert ("2026-12-18T16:00:00+00:00", "series_occurrence", S1_KEY) not in in_force(b)
            assert not [s for s in in_force(b) if s[0].startswith("2026-12-19")]
            assert versions(cal, commitment(cal, S1_KEY)) == [
                ("business", "commit", True, "2026-12-11", None)]

    def test_shortening_the_series_removes_dates_without_cancellations(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted", "moved", "shortened")
            s1 = commitment(cal, S1_KEY)
            assert versions(cal, s1) == [("business", "commit", True, "2026-12-11", None),
                                         ("business", "reaffirm", True, "2026-12-11", None)]
            b = brief(cal)
            assert series_entry(b, S1_KEY)["recurrence"]["rule"] == [shapes.UNTIL_RULE]
            # The rule change is a new version, not a superseded date.
            assert series_entry(b, S1_KEY)["superseded_dates"] == []
            assert [(o[0][:10], o[1]) for o in occurrences(b, S1_KEY)] == [
                ("2026-12-11", "in_force"), ("2026-12-18", "pending"), ("2026-12-25", "in_force")]
            assert not [s for s in in_force(b) if s[0].startswith("2027-01-01T16")]

    def test_a_continuation_series_needs_its_own_acceptance(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted", "moved", "shortened", "continued",
                 "continuation_cancelled")
            assert cal.query("SELECT COUNT(*) FROM commitments WHERE business_key LIKE ?",
                             (f"{S2_KEY}%",)) == [(0,)]
            b = brief(cal)
            assert [c["key"] for c in b["current"] if c["kind"] == "recurring_series"] == [S1_KEY]
            assert not [s for s in in_force(b) if s[0].startswith("2027-01-0")]

    def test_a_cancelled_occurrence_is_out_whatever_its_response(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, *ALL_STEPS)
            cal.run()            # the occurrence revisions the acceptance re-queued
            b = brief(cal)
            assert occurrences(b, S2_KEY) == [
                ("2027-01-01T18:00:00+00:00", "cancelled", None),
                ("2027-01-08T18:00:00+00:00", "in_force", "2027-01-08T18:00:00+00:00")]
            occ = commitment(cal, event_key("primary", f"{shapes.S2}_20270101T180000Z"))
            assert cal.state(occ)["status"] == "cancelled"
            assert [s[0] for s in in_force(b)] == [
                "2026-12-11T16:00:00+00:00", "2026-12-25T16:00:00+00:00",
                "2027-01-08T18:00:00+00:00"]
            # The first series is untouched by the continuation.
            assert [(o[0][:10], o[1]) for o in occurrences(b, S1_KEY)] == [
                ("2026-12-11", "in_force"), ("2026-12-18", "pending"), ("2026-12-25", "in_force")]

    def test_the_full_replay_is_idempotent(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, *ALL_STEPS)
            cal.run()
            before = cal.query("SELECT commitment_id, version, action, source_doc_id"
                               " FROM commitment_versions ORDER BY commitment_id, version")
            first = brief(cal)
            # Every revision delivered again, then every calendar outcome re-decided.
            for _, revisions in shapes.STEPS:
                cal.put(*copy.deepcopy(revisions))
            cal.run()
            conn = connect(cal.db)
            conn.execute("UPDATE signal_resolution SET commitment_status='pending'")
            conn.commit()
            conn.close()
            cal.run()
            after = cal.query("SELECT commitment_id, version, action, source_doc_id"
                              " FROM commitment_versions ORDER BY commitment_id, version")
            assert after == before
            assert brief(cal)["current"] == first["current"]


# ── Offline variations (Olo's handling; not observed against Google) ──────────

class TestOfflineVariations:
    def test_the_business_accepting_the_moved_occurrence(self, tmp_path) -> None:
        """Not verified against Google: the probe stopped before this step."""
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted", "moved", "shortened")
            moved = shapes.step("shortened")[1]
            cal.put(shapes.revision(moved, updated="2026-11-30T21:50:00.000Z", response="accepted"))
            cal.run()
            occ = commitment(cal, event_key("primary", OCC2))
            assert versions(cal, occ)[-1] == ("business", "confirm_change", True, "2026-12-19", None)
            b = brief(cal)
            [o] = [o for o in series_entry(b, S1_KEY)["recurrence"]["occurrences"]
                   if o["original_start"].startswith("2026-12-18")]
            assert (o["status"], o["start"], o["via"]) == ("in_force", "2026-12-19T16:00:00+00:00",
                                                           "occurrence")
            assert ("2026-12-19T16:00:00+00:00", "series_occurrence",
                    event_key("primary", OCC2)) in in_force(b)
            assert not [s for s in in_force(b) if s[0].startswith("2026-12-18")]
            assert "2026-12-18" in series_entry(b, event_key("primary", OCC2))["superseded_dates"]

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
            assert cal.query("SELECT COUNT(*) FROM commitments WHERE business_key=?",
                             (event_key("primary", OCC2),)) == [(0,)]
            b = brief(cal)
            assert [(o[0][:10], o[1]) for o in occurrences(b, S1_KEY)][:2] == [
                ("2026-12-11", "in_force"), ("2026-12-18", "unsettled")]
            assert any("unsettled" in w for w in b["warnings"])
            # Google's next revision of the occurrence settles it.
            cal.put(shapes.revision(early, updated="2026-11-30T21:42:00.000Z"))
            cal.run()
            assert [(o[0][:10], o[1]) for o in occurrences(brief(cal), S1_KEY)][1] == (
                "2026-12-18", "pending")

    def test_the_series_acceptance_withdrawn_puts_no_occurrence_in_force(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted")
            cal.put(shapes.revision(shapes.step("accepted")[0], updated="2026-11-30T22:00:00.000Z",
                                    response="needsAction", start="2026-12-11T17", sequence=1))
            cal.run()
            b = brief(cal)
            entry = series_entry(b, S1_KEY)
            assert entry["status"] == "reschedule_pending"
            assert entry["recurrence"]["coverage"] == "not_in_force"
            assert entry["recurrence"]["occurrences"] == []
            assert b["schedule"]["in_force"] == []

    @pytest.mark.parametrize("change", [{"status": "cancelled"}, {"response": "declined"}])
    def test_a_cancelled_or_declined_series_ends_every_occurrence(self, tmp_path, change) -> None:
        with calendar(tmp_path) as cal:
            play(cal, "invited", "accepted")
            cal.put(shapes.revision(shapes.step("accepted")[0],
                                    updated="2026-11-30T22:00:00.000Z", **change))
            cal.run()
            b = brief(cal)
            assert series_entry(b, S1_KEY)["status"] == "cancelled"
            assert series_entry(b, S1_KEY)["recurrence"]["coverage"] == "not_in_force"
            assert b["schedule"]["in_force"] == []


# ── Conflicts between one-off and recurring commitments ───────────────────────

def _a1_scheduled(cal) -> None:
    """The A1 probe appointment, accepted at 2026-12-11 16:00 UTC."""
    for r in (a1.INVITED, a1.ACCEPTED, a1.MOVED, a1.REACCEPTED):
        cal.put(r)
        cal.run()


class TestConflicts:
    def test_a_one_off_and_an_occurrence_at_the_same_slot_are_flagged(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            _a1_scheduled(cal)
            play(cal, "invited", "accepted")
            b = brief(cal)
            at = [s for s in in_force(b) if s[0] == "2026-12-11T16:00:00+00:00"]
            assert sorted(k for _, k, _ in at) == ["one_off", "series_occurrence"]
            [w] = [w for w in b["warnings"] if w.startswith("same slot")]
            assert "2026-12-11T16:00:00+00:00" in w and S1_KEY in w
            assert event_key("primary", a1.EVENT_ID) in w

    def test_no_clash_from_a_pending_or_cancelled_slot(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            _a1_scheduled(cal)
            play(cal, "invited", "accepted")
            # The A1 appointment moved by the customer: no slot of it is in force.
            cal.put(a1.revision(a1.REACCEPTED, updated="2026-11-30T23:00:00.000Z",
                                response="needsAction", start="2026-12-12T10", sequence=2))
            cal.run()
            assert not [w for w in brief(cal)["warnings"] if w.startswith("same slot")]
            # The A1 appointment accepted again at the series' slot, then the
            # occurrence there cancelled: no clash either.
            cal.put(a1.revision(a1.REACCEPTED, updated="2026-11-30T23:10:00.000Z", sequence=3))
            cal.run()
            assert [w for w in brief(cal)["warnings"] if w.startswith("same slot")]
            cal.put(shapes.occurrence(shapes.S1, "2026-12-11T16", updated="2026-11-30T23:20:00.000Z",
                                      response="accepted", start="2026-12-11T16",
                                      created="2026-11-30T21:39:24.000Z", status="cancelled"))
            cal.run()
            b = brief(cal)
            assert not [w for w in b["warnings"] if w.startswith("same slot")]
            assert [s for s in in_force(b) if s[0] == "2026-12-11T16:00:00+00:00"] == [
                ("2026-12-11T16:00:00+00:00", "one_off", event_key("primary", a1.EVENT_ID))]


# ── Isolation ─────────────────────────────────────────────────────────────────

def test_each_customer_sees_only_their_own_series(tmp_path) -> None:
    with calendar(tmp_path) as cal:
        play(cal, "invited", "accepted")
        bob = shapes.master("a2bobseries0shape0000000xy", updated="2026-11-30T21:41:00.000Z",
                            response="accepted", start="2026-12-11T16", created="2026-11-30T21:40:00.000Z",
                            rule="RRULE:FREQ=WEEKLY;COUNT=4")
        bob["organizer"] = bob["creator"] = {"email": BOB}
        cal.put(bob)
        cal.run()
        alice, bobs = brief(cal), brief(cal, email=BOB)
    assert [c["key"] for c in alice["current"]] == [S1_KEY]
    assert [c["key"] for c in bobs["current"]] == [event_key("primary", bob["id"])]
    assert not [w for w in alice["warnings"] + bobs["warnings"] if w.startswith("same slot")]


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
            assert [o[0][:10] for o in occurrences(brief(cal, now=at, days=7), S1_KEY)] == ["2026-12-11"]
            later = at + timedelta(microseconds=1)
            assert [o[0][:10] for o in occurrences(brief(cal, now=later, days=7), S1_KEY)] == [
                "2026-12-18"]
            assert occurrences(brief(cal, now=later, days=6), S1_KEY) == []
            # No occurrence in the horizon: the series is still listed.
            entry = series_entry(brief(cal, now=datetime(2027, 3, 1, tzinfo=UTC), days=7), S1_KEY)
            assert entry["status"] == "scheduled" and entry["recurrence"]["occurrences"] == []

    def test_a_weekly_series_keeps_its_local_time_across_dst(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            key = _series(cal, rule="RRULE:FREQ=WEEKLY;COUNT=3",
                          start={"dateTime": "2027-03-07T09:00:00-05:00",
                                 "timeZone": "America/New_York"})
            b = brief(cal, now=datetime(2027, 3, 1, tzinfo=UTC), days=21)
            # US DST begins 2027-03-14: 09:00 local stays 09:00, the offset moves.
            assert [o[2] for o in occurrences(b, key)] == [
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
            b = brief(cal, now=datetime(2026, 12, 1, tzinfo=UTC), days=21)
            assert [o[2] for o in occurrences(b, key)] == [
                "2026-12-07T09:00:00-06:00", "2026-12-14T09:00:00-06:00",
                "2026-12-21T09:00:00-06:00"]
            assert series_entry(b, key)["recurrence"]["time_zone"] == "America/Chicago"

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
            b = brief(cal, now=datetime(2026, 12, 1, tzinfo=UTC), days=30)
            rec = series_entry(b, key)["recurrence"]
            assert rec["acceptance"]["in_force"] is True
            assert rec["coverage"] == "unsupported_rule" and rec["occurrences"] == []
            assert b["schedule"]["in_force"] == []
            assert [w for w in b["warnings"] if key in w and "never assume" in w]

    def test_a_series_without_a_time_zone_is_reported(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            key = _series(cal, rule="RRULE:FREQ=WEEKLY;COUNT=3",
                          start={"dateTime": "2026-12-07T09:00:00-05:00"})
            rec = series_entry(brief(cal, now=datetime(2026, 12, 1, tzinfo=UTC)), key)["recurrence"]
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
    cid = commitment(cal, S1_KEY)
    content = next(d["content"] for d in docs if d["document_id"] == f"ledger:{cid}:v1")
    assert "recurring series, first occurrence 2026-12-11" in content
    assert "which occurrences are in force is read from olo.db" in content
    assert ", date 2026-12-11" not in content


def test_a_pre_a2_skipped_series_master_becomes_a_commitment(tmp_path) -> None:
    """An olo.db written before A2 skipped accepted masters as
    'recurring_series'; the next run re-queues them once."""
    with calendar(tmp_path) as cal:
        play(cal, "invited", "accepted")
        conn = connect(cal.db)
        cid = conn.execute("SELECT id FROM commitments").fetchone()[0]
        # Reconstruct the pre-A2 state: no series commitment, outcome skipped.
        conn.execute("DELETE FROM commitment_aliases WHERE commitment_id=?", (cid,))
        conn.execute("DELETE FROM commitment_versions WHERE commitment_id=?", (cid,))
        conn.execute("DELETE FROM commitments WHERE id=?", (cid,))
        conn.execute("UPDATE signal_resolution SET commitment_status='skipped',"
                     " commitment_outcome='recurring_series', commitment_id=NULL")
        conn.commit()
        conn.close()
        cal.run()
        assert [o for _, o in cal.outcomes()] == ["no_commitment", "applied"]
        assert series_entry(brief(cal), S1_KEY)["recurrence"]["coverage"] == "complete"


# ── A1: an unchanged slot awaiting re-acceptance is not a superseded date ─────

def test_the_same_slot_awaiting_reacceptance_is_not_listed_as_superseded(tmp_path) -> None:
    with calendar(tmp_path) as cal:
        for r in (a1.INVITED, a1.ACCEPTED):
            cal.put(r)
            cal.run()
        cal.put(a1.revision(a1.ACCEPTED, updated="2026-11-30T09:00:00.000Z",
                            response="needsAction", start="2026-12-13T10", sequence=1))
        cal.run()
        cal.put(a1.revision(a1.ACCEPTED, updated="2026-11-30T09:10:00.000Z",
                            response="needsAction", sequence=2))
        cal.run()
        conn = connect(cal.db)
        try:
            [entry] = customer_brief(conn, contact_of(cal, a1.CUSTOMER))["current"]
        finally:
            conn.close()
    assert entry["status"] == "reacceptance_pending"
    assert entry["pending_request"]["date"] == "2026-12-10"
    # Before: superseded_dates ["2026-12-10"] while 2026-12-10 was also the request.
    assert "2026-12-10" not in entry["superseded_dates"]
    assert entry["previous_slot"]["same_slot_as_request"] is True
    assert entry["previous_slot"]["version"] == 1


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
