"""X1.1 A3: an operator's identity decision on a calendar signal reaches its provider record only
as Fable's ownership-version decision allows.

Everything runs the production path: GcalAdapter against the loopback fake Google server,
run_source (ingest, identity, the calendar stage, projection to a fake Hindsight), and the
operator's own assign_signal_identity.  Fable's acceptance conditions:

* after assigning the newest unowned calendar signal, the signal, the record's current holder,
  the timeline and the projected documents all name the same counterparty;
* no pre-existing version differs in any column;
* assigning an older signal resolves the signal and leaves the record unchanged, with the
  stated reason;
* a later revision naming someone else reassigns normally; one naming no one keeps the
  operator-established holder (and is not made late by the decision's time);
* a failed ledger write leaves the identity unassigned;
* recurring records: the operation applies to exactly the record the signal produced.
"""
from __future__ import annotations

import pytest

from olo.calendar_commitments import event_key
from olo.executor.ledger_view import ledger_basis
from olo.ledger import (
    COUNTERPARTY_CHANGED,
    ApplyResult,
    OutcomeKind,
    get_all_versions,
    utc_instant,
)
from olo.memory.timeline import timeline
from olo.operator import assign_signal_identity, authorize, enroll, operators
from olo.store import connect
from tests.olo import google_series_shapes as shapes
from tests.olo.test_calendar_commitments import ALICE, BOB, CAROL, calendar, event
from tests.olo.test_counterparty_records import (
    _source,
    _unassigned,
    _with_guest,
    assert_isolated,
    contact_of,
    current_docs,
    holders,
    ledger_docs,
)

pytestmark = pytest.mark.not_integration

PASS = "correct horse battery staple"
#: The source kind of an operator's ownership version (olo.ledger.OPERATOR_DECISION).
OPERATOR_DECISION = "operator.identity_decision"
DECIDED = "2026-12-13T10:00:00.000000Z"       # later than every provider revision below


def signals_of(cal, eid: str) -> list[str]:
    """The stored signals of event *eid*, in arrival order."""
    return [r[0] for r in cal.query(
        "SELECT external_id FROM signals WHERE json_extract(payload, '$.event_id')=?"
        " ORDER BY id", (eid,))]


def versions(cal, rid: str) -> list[dict]:
    conn = connect(cal.db)
    try:
        return get_all_versions(conn, rid)
    finally:
        conn.close()


def assign(cal, signal_id: str, contact: str, *, now: str = DECIDED) -> str:
    """Assign as an enrolled operator; returns the decision's recorded result."""
    conn = connect(cal.db)
    try:
        if "ops" not in operators(conn):
            enroll(conn, "ops", PASS, now=now)
        grant = authorize(conn, "ops", PASS, now=now)
        did = assign_signal_identity(conn, grant, _source(cal), signal_id, contact,
                                     reason="the customer confirmed by phone", now=now)
        return conn.execute("SELECT result FROM operator_decisions WHERE id=?", (did,)).fetchone()[0]
    finally:
        conn.close()


def identity_of(cal, signal_id: str) -> tuple:
    [(status, contact)] = cal.query(
        "SELECT identity_status, contact_id FROM signal_resolution WHERE signal_id=?",
        (signal_id,))
    return status, contact


def unowned_record(cal) -> tuple[str, str, list[str]]:
    """Alice's event, then two revisions naming no one: the provider ends her association and
    the record is the business's own, with no counterparty."""
    cal.put(event("n1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
    cal.run()
    alice = contact_of(cal, ALICE)
    cal.put(event("n1", "2027-01-15", updated="2026-11-21T10:00:00.000Z", guests=()))
    cal.run()
    cal.put(event("n1", "2027-01-16", updated="2026-11-22T10:00:00.000Z", guests=()))
    cal.run()
    rid = cal.record("n1")
    assert cal.query("SELECT contact_id FROM provider_records WHERE id=?", (rid,)) == [("",)]
    return rid, alice, signals_of(cal, "n1")


class TestAssigningTheNewestUnownedRevision:
    def test_everything_names_the_assigned_counterparty_and_history_is_untouched(
            self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            rid, alice, (_, _, s2) = unowned_record(cal)
            assert identity_of(cal, s2) == ("unresolved", None)
            before = versions(cal, rid)
            conn = connect(cal.db)
            basis = ledger_basis(conn, rid)
            conn.close()

            result = assign(cal, s2, alice)
            assert result.startswith("applied; record ") and "assigned" in result

            after = versions(cal, rid)
            assert after[:len(before)] == before                 # no earlier version differs
            own, restated = after[len(before):]
            assert (own["change"], own["contact_id"], own["source_kind"]) == (
                COUNTERPARTY_CHANGED, alice, OPERATOR_DECISION)
            assert own["source_doc_id"].startswith("operator:decision:")
            assert utc_instant(own["occurred_at"]) == utc_instant(DECIDED)
            assert (restated["change"], restated["contact_id"], restated["slot_date"]) == (
                "scheduled", alice, "2027-01-16")
            assert restated["occurred_at"] == before[-1]["occurred_at"]    # the provider's time
            assert identity_of(cal, s2) == ("resolved", alice)
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [(alice,)]
            assert cal.state(rid)["scheduled_date"] == "2027-01-16"
            conn = connect(cal.db)
            try:
                assert ledger_basis(conn, rid) != basis          # executor freshness
                handles = {e.handle for e in timeline(conn, alice)}
            finally:
                conn.close()
            assert {f"ledger:{rid}:v{own['version']}", f"ledger:{rid}:v{restated['version']}"} \
                <= handles

            cal.run()                                            # projection follows
            docs = ledger_docs(cal, rid)
            assert_isolated(docs)
            assigned = docs[f"ledger:{rid}:v{own['version']}"]
            assert "an operator's identity decision says so" in assigned["content"]
            assert f"ent:{alice}" in assigned["tags"]
            assert f"ledger:{rid}:v{own['version']}:ended" not in docs   # no previous holder
            assert current_docs(docs) == [f"ledger:{rid}:v{restated['version']}"]

    def test_an_older_signal_is_resolved_and_the_record_left_as_it_is(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            rid, alice, (_, s1, _s2) = unowned_record(cal)
            before = versions(cal, rid)
            result = assign(cal, s1, alice)
            assert "unchanged: a later revision of it exists (assign that one)" in result
            assert identity_of(cal, s1) == ("resolved", alice)
            assert versions(cal, rid) == before
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [("",)]


class TestLaterRevisions:
    def test_naming_no_one_keeps_the_operator_holder_and_naming_another_reassigns(
            self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            rid, alice, (_, _, s2) = unowned_record(cal)
            assign(cal, s2, alice)
            n = len(versions(cal, rid))
            # A later revision naming no one, sent before the decision was made (provider time
            # 11-25, decision 12-13): applied, not late, and recorded under Alice.
            cal.put(event("n1", "2027-01-17", updated="2026-11-25T10:00:00.000Z", guests=()))
            cal.run()
            assert holders(cal, rid)[n:] == [("rescheduled", alice)]
            assert cal.state(rid)["scheduled_date"] == "2027-01-17"
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [(alice,)]
            # A later revision naming Bob reassigns as the provider rule always did.
            cal.put(event("n1", "2027-01-17", updated="2026-11-26T10:00:00.000Z",
                          guests=((BOB, "accepted"),)))
            cal.run()
            bob = contact_of(cal, BOB)
            assert holders(cal, rid)[n + 1:] == [("counterparty_changed", bob), ("scheduled", bob)]
            docs = ledger_docs(cal, rid)
            assert_isolated(docs)
            assert f"ledger:{rid}:v{n + 2}:ended" in docs        # Alice learns it ended

    def test_a_provider_established_association_still_ends_when_dropped(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("p1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
            cal.run()
            rid = cal.record("p1")
            cal.put(event("p1", "2027-01-15", updated="2026-11-21T10:00:00.000Z", guests=()))
            cal.run()
            assert holders(cal, rid)[-2:] == [("counterparty_changed", None), ("scheduled", None)]


class TestAtomicity:
    def test_a_ledger_refusal_leaves_the_identity_unassigned(self, tmp_path, monkeypatch) -> None:
        import olo.calendar_commitments as cc
        with calendar(tmp_path) as cal:
            rid, alice, (_, _, s2) = unowned_record(cal)
            before = versions(cal, rid)
            monkeypatch.setattr(cc, "assign_by_operator", lambda *a, **k: ApplyResult(
                OutcomeKind.INVALID, None, None, "refused for the test"))
            with pytest.raises(ValueError, match="refused for the test"):
                assign(cal, s2, alice)
            assert identity_of(cal, s2) == ("unresolved", None)
            assert versions(cal, rid) == before
            [(result,)] = cal.query("SELECT result FROM operator_decisions"
                                    " WHERE decision='assign' ORDER BY id DESC LIMIT 1")
            assert result.startswith("refused: the ledger refused")

    def test_a_refused_restatement_rolls_back_the_ownership_version(
            self, tmp_path, monkeypatch) -> None:
        import olo.calendar_commitments as cc
        with calendar(tmp_path) as cal:
            rid, alice, (_, _, s2) = unowned_record(cal)
            before = versions(cal, rid)
            monkeypatch.setattr(cc, "record", lambda *a, **k: ApplyResult(
                OutcomeKind.INVALID, None, None, "state refused for the test"))
            with pytest.raises(ValueError, match="state refused for the test"):
                assign(cal, s2, alice)
            assert identity_of(cal, s2) == ("unresolved", None)
            assert versions(cal, rid) == before
            assert cal.query("SELECT contact_id FROM provider_records WHERE id=?",
                             (rid,)) == [("",)]


class TestRecurringRecords:
    def test_assigning_a_series_does_not_assign_its_occurrence_and_the_reverse(
            self, tmp_path) -> None:
        master = _unassigned(shapes.step("accepted")[0])
        moved = _unassigned(shapes.step("moved")[1])
        s1 = event_key("primary", shapes.S1)
        with calendar(tmp_path) as cal:
            # Carol was on the series once (so she is a party it names), then dropped.
            cal.put(_with_guest(master, CAROL))
            cal.run()
            carol = contact_of(cal, CAROL)
            cal.put(shapes.revision(master, updated="2026-11-30T22:00:00.000Z"))
            cal.run()
            cal.put(moved)
            cal.run()
            [(series,)] = cal.query("SELECT id FROM provider_records WHERE provider_key=?", (s1,))
            occ = cal.record(moved["id"])
            assert cal.query("SELECT contact_id FROM provider_records ORDER BY id") == [("",), ("",)]
            occ_before = versions(cal, occ)
            newest_series_signal = signals_of(cal, shapes.S1)[-1]
            assign(cal, newest_series_signal, carol)
            assert holders(cal, series)[-2:] == [("counterparty_changed", carol),
                                                 ("scheduled", carol)]
            assert versions(cal, occ) == occ_before              # its occurrence is untouched
            series_before = versions(cal, series)
            [occ_signal] = signals_of(cal, moved["id"])
            assign(cal, occ_signal, carol, now="2026-12-13T11:00:00.000000Z")
            assert holders(cal, occ)[len(occ_before):][0] == ("counterparty_changed", carol)
            assert versions(cal, series) == series_before        # and the reverse
