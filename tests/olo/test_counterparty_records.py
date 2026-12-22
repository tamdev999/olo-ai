"""Provider records and their counterparties, end to end (specification section 5, I15, I6).

Every test drives the real path: GcalAdapter against the loopback fake Google server,
run_source (ingest, identity, the calendar stage, the provider records) and the projection
to a fake Hindsight.

* A Calendar event is a provider record whether or not it names a counterparty: one with
  none is recorded with none, and a later verified counterparty is a version of the same
  record (B1).  No contact is created for it.
* A change of counterparty is projected as one document per counterparty: the earlier one
  learns that its association ended and the state the event was in then; the new one learns
  that it began.  No document names, tags or carries two counterparties, and nothing after
  the change reaches the earlier counterparty's documents (B2).
"""
from __future__ import annotations

import json
import re

import pytest

from olo.calendar_commitments import event_key
from olo.commitments import CommitmentStageConfig
from olo.ledger import STATUS_CANCELLED, get_all_versions, get_current_state, utc_instant
from olo.projection import (
    LEDGER_CURRENT_TAG,
    ProjectionConfig,
    ProjectionLimits,
    _fingerprint,
)
from olo.runner import run_source
from olo.store import connect
from tests.olo import google_series_shapes as shapes
from tests.olo.test_calendar_commitments import ALICE, BOB, CAROL, OWNER, calendar, cancelled, event
from tests.olo.test_s5_pipeline import Guard

BANK = "olo-biz"
_CID = re.compile(r"cid_[0-9a-f]+")


# ── helpers ───────────────────────────────────────────────────────────────────

def contact_of(cal, email: str) -> str:
    [(cid,)] = cal.query("SELECT DISTINCT contact_id FROM contact_identifiers"
                         " WHERE identifier_type='email' AND identifier_value=?", (email,))
    return cid


def holders(cal, cid: str) -> list[tuple]:
    """``(change, counterparty)`` of each version."""
    conn = connect(cal.db)
    try:
        return [(v["change"], v["contact_id"]) for v in get_all_versions(conn, cid)]
    finally:
        conn.close()


def record_of(cal, eid: str) -> str:
    return cal.record(eid)


def series_versions(cal, cid: str) -> list[dict]:
    conn = connect(cal.db)
    try:
        return get_all_versions(conn, cid)
    finally:
        conn.close()


def occurrence_outcomes(cal, eid: str) -> list[str]:
    return [r[0] for r in cal.query(
        "SELECT commitment_outcome FROM signal_resolution sr JOIN signals s"
        " ON s.external_id=sr.signal_id AND s.source=sr.source"
        " WHERE json_extract(s.payload, '$.event_id')=? ORDER BY s.id", (eid,))]


def series_view_of(cal, cid: str, contact_id: str) -> dict:
    from datetime import UTC, datetime

    from olo.series_state import series_view
    conn = connect(cal.db)
    try:
        return series_view(conn, cid, get_current_state(conn, cid), contact_id,
                           datetime(2026, 12, 1, tzinfo=UTC), 60)
    finally:
        conn.close()


def assert_carries_nothing_of(cal, occ: str, other: str, other_email: str, series: str) -> None:
    """The occurrence record, its timeline and its Hindsight documents carry no handle, note
    or identity of *other* (another holder of the series): only an instant crosses holders."""
    theirs = [v for v in series_versions(cal, series) if v["contact_id"] == other]
    handles = {v["source_doc_id"] for v in theirs} | {v["notes"] for v in theirs if v["notes"]}
    for v in series_versions(cal, occ):
        assert v["contact_id"] != other
        text = json.dumps(v)
        assert other not in text and other_email not in text
        assert not any(h and h in text for h in handles), v
    docs = ledger_docs(cal, occ)
    assert docs
    assert_isolated(docs)
    for item in docs.values():
        text = json.dumps(item)
        assert other not in text and other_email not in text
        assert not any(h and h in text for h in handles)


def ledger_docs(cal, cid: str) -> dict[str, dict]:
    return {d: item for d, item in cal.hindsight.docs(BANK).items()
            if d.startswith(f"ledger:{cid}:")}


def named(item: dict) -> set[str]:
    """Every contact id a document carries: in its content, metadata, tags or entities."""
    text = json.dumps([item["content"], item["metadata"], item["tags"], item["entities"],
                       item.get("observation_scopes")], sort_keys=True)
    return set(_CID.findall(text))


def assert_isolated(docs: dict[str, dict]) -> None:
    """Each ledger document belongs to exactly one counterparty and names no other."""
    for doc_id, item in docs.items():
        ents = {t[4:] for t in item["tags"] if t.startswith("ent:")}
        assert len(ents) == 1, (doc_id, item["tags"])
        assert named(item) == ents, (doc_id, named(item))


def current_docs(docs: dict[str, dict]) -> list[str]:
    return sorted(d for d, item in docs.items() if LEDGER_CURRENT_TAG in item["tags"])


def processing_state(cal) -> tuple[dict, int]:
    from olo.health import backlog, processing
    conn = connect(cal.db)
    try:
        return processing(conn)["awaiting_operator"], backlog(conn)["ledger_unprojected"]
    finally:
        conn.close()


#: Every category of work that waits on a person at this layer (I13).
NO_ONE_WAITING = {"identity_ambiguous": 0, "identifier_conflicts": 0, "information_gaps": 0,
                  "handoffs": 0, "approvals": 0, "configuration": 0}


# ── B1: an event naming no counterparty is a provider record ──────────────────

class TestRecordsWithoutCounterparty:
    def test_the_full_lifecycle_of_an_event_first_naming_no_one(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            # An owner-only block: recorded, with no counterparty and no contact created.
            cal.put(event("n1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=()))
            cal.run()
            cid = record_of(cal, "n1")
            assert cal.query("SELECT contact_id FROM provider_records") == [("",)]
            assert holders(cal, cid) == [("scheduled", None)]
            assert cal.state(cid)["scheduled_date"] == "2027-01-15"
            assert cal.query("SELECT COUNT(*) FROM contacts") == [(0,)]
            assert [o for _, o in cal.outcomes()] == ["applied"]
            # A revision still naming no one is a version of it.
            cal.put(event("n1", "2027-01-16", updated="2026-11-21T10:00:00.000Z", guests=()))
            cal.run()
            assert holders(cal, cid) == [("scheduled", None), ("rescheduled", None)]
            # A verified counterparty is assigned to the same record; its history stays.
            cal.put(event("n1", "2027-01-16", updated="2026-11-22T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            carol = contact_of(cal, CAROL)
            assert cal.query("SELECT id, contact_id FROM provider_records") == [(cid, carol)]
            # The revision's state is recorded with the change, as Carol's own (Fable, X1 F2).
            assert holders(cal, cid) == [("scheduled", None), ("rescheduled", None),
                                         ("counterparty_changed", carol), ("scheduled", carol)]
            cal.put(event("n1", "2027-01-18", updated="2026-11-23T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            assert holders(cal, cid)[-1] == ("rescheduled", carol)
            # The counterparty removed: the record stays, with none.
            cal.put(event("n1", "2027-01-18", updated="2026-11-24T10:00:00.000Z", guests=()))
            cal.run()
            assert cal.query("SELECT id, contact_id FROM provider_records") == [(cid, "")]
            assert holders(cal, cid)[-2:] == [("counterparty_changed", None), ("scheduled", None)]
            # Deleted: Google's stub cancels the record for its current counterparty (none).
            cal.put(cancelled("n1", updated="2026-11-25T10:00:00.000Z"))
            cal.run()
            assert holders(cal, cid)[-1] == ("cancelled", None)
            assert cal.state(cid)["status"] == STATUS_CANCELLED
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(1,)]
            assert [o for _, o in cal.outcomes()] == ["applied"] * 6
            assert processing_state(cal) == (NO_ONE_WAITING, 0)
            # Only Carol's span has a memory, and it is hers alone.
            docs = ledger_docs(cal, cid)
            assert_isolated(docs)
            assert {t for d in docs.values() for t in d["tags"] if t.startswith("ent:")} == {
                f"ent:{carol}"}
            assert cal.query("SELECT COUNT(*) FROM contacts") == [(1,)]      # Carol's only

    def test_a_revision_with_several_customers_is_recorded_with_none(self, tmp_path) -> None:
        """Decision A (X2): an event with several outside attendees is recorded with no
        counterparty, not held for an operator."""
        with calendar(tmp_path) as cal:
            cal.put(event("n1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=()))
            cal.run()
            cid = record_of(cal, "n1")
            cal.put(event("n1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                          guests=((ALICE, "accepted"), (BOB, "accepted"))))
            cal.run()
            assert holders(cal, cid) == [("scheduled", None)]    # never a guess
            waiting, _ = processing_state(cal)
            assert waiting == NO_ONE_WAITING
            cal.put(event("a1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=((ALICE, "accepted"), (BOB, "accepted"))))
            cal.run()
            assert holders(cal, record_of(cal, "a1")) == [("scheduled", None)]
            assert processing_state(cal)[0] == NO_ONE_WAITING

    def test_a_revision_skipped_as_no_counterparty_is_recorded_once(self, tmp_path) -> None:
        """At X0.5's first commit a new event naming no one was skipped ('no_counterparty');
        such a row is re-queued once and recorded."""
        with calendar(tmp_path) as cal:
            cal.put(event("n1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=()))
            run_source(cal.adapter, db_path=cal.db)          # ingest and identity only
            conn = connect(cal.db)
            assert conn.execute(
                "UPDATE signal_resolution SET identity_status='unresolved', contact_id=NULL,"
                " commitment_status='skipped', commitment_outcome='no_counterparty'"
            ).rowcount == 1
            conn.commit()
            conn.close()
            cal.run()
            cal.run()
            assert holders(cal, record_of(cal, "n1")) == [("scheduled", None)]
            assert [o for _, o in cal.outcomes()] == ["applied"]


def _unassigned(base: dict) -> dict:
    """A series shape whose organiser is the business itself and which names no guest."""
    out = dict(base)
    out["organizer"] = {"email": OWNER, "self": True}
    out["creator"] = {"email": OWNER, "self": True}
    out["attendees"] = [{"email": OWNER, "self": True, "organizer": True,
                         "responseStatus": "accepted"}]
    return out


def _with_guest(base: dict, email: str) -> dict:
    out = dict(base)
    out["attendees"] = [*base["attendees"], {"email": email, "responseStatus": "accepted"}]
    return out


class TestSeriesWithoutCounterparty:
    def test_an_unassigned_series_its_occurrence_and_their_later_customer(self, tmp_path) -> None:
        master = _unassigned(shapes.step("accepted")[0])
        moved = _unassigned(shapes.step("moved")[1])
        s1 = event_key("primary", shapes.S1)
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            series = cal.query("SELECT id FROM provider_records WHERE provider_key=?", (s1,))[0][0]
            assert holders(cal, series) == [("scheduled", None)]
            # An occurrence moved by the business, still naming no one: the series' acceptance
            # covers its original slot, and the move is a version of the occurrence's record.
            cal.put(moved)
            cal.run()
            occ = record_of(cal, moved["id"])
            assert [a for a, _ in holders(cal, occ)] == ["occurrence_covered", "rescheduled"]
            assert {c for _, c in holders(cal, occ)} == {None}
            assert cal.state(occ)["scheduled_date"] == "2026-12-19"
            # A customer joins the series, then the occurrence: each record is reassigned.
            cal.put(_with_guest(shapes.revision(master, updated="2026-11-30T22:00:00.000Z"),
                                CAROL))
            cal.run()
            carol = contact_of(cal, CAROL)
            assert holders(cal, series) == [("scheduled", None), ("counterparty_changed", carol),
                                            ("scheduled", carol)]
            cal.put(_with_guest(shapes.revision(moved, updated="2026-11-30T22:00:01.000Z"),
                                CAROL))
            cal.run()
            assert holders(cal, occ)[-2:] == [("counterparty_changed", carol), ("scheduled", carol)]
            assert cal.state(occ)["scheduled_date"] == "2026-12-19"
            assert cal.query("SELECT COUNT(*) FROM provider_records") == [(2,)]
            assert processing_state(cal) == (NO_ONE_WAITING, 0)
            for cid in (series, occ):
                assert_isolated(ledger_docs(cal, cid))

    def test_a_reassigned_series_decides_its_new_customers_occurrences(self, tmp_path) -> None:
        """Fable's recurring provider-record decision, the characterized case: Alice's series
        accepted at 21:40, an occurrence revision naming Carol at 21:45, the series reassigned
        to Carol at 21:50.  The occurrence waits until Carol holds the series, then the
        reassignment's re-queue applies it with no newer Google revision: owned by Carol,
        stamped with the business's acceptance (21:40), citing only Carol's series version."""
        s1 = event_key("primary", shapes.S1)
        master = shapes.step("accepted")[0]                     # Alice's series, 21:40:09
        carol_master = dict(shapes.revision(master, updated="2026-11-30T21:50:00.000Z"),
                            organizer={"email": CAROL}, creator={"email": CAROL})
        moved = dict(shapes.step("moved")[1], organizer={"email": CAROL},
                     creator={"email": CAROL}, updated="2026-11-30T21:45:00.000Z")
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            series = cal.query("SELECT id FROM provider_records WHERE provider_key=?", (s1,))[0][0]
            cal.put(moved)
            cal.run()
            occ_key = event_key("primary", moved["id"])
            # Carol holds no series version yet: the occurrence waits.
            assert cal.query("SELECT COUNT(*) FROM provider_records WHERE provider_key=?",
                             (occ_key,)) == [(0,)]
            assert occurrence_outcomes(cal, moved["id"]) == ["no_commitment"]
            cal.put(carol_master)
            cal.run()
            carol, alice = contact_of(cal, CAROL), contact_of(cal, ALICE)
            assert holders(cal, series)[-2:] == [("counterparty_changed", carol),
                                                 ("scheduled", carol)]
            series_before = (series_versions(cal, series), cal.state(series))
            cal.run()                                   # the re-queued occurrence revision
            assert occurrence_outcomes(cal, moved["id"]) == ["applied"]
            occ = record_of(cal, moved["id"])
            assert holders(cal, occ) == [("occurrence_covered", carol), ("response_awaited", carol)]
            [covered, _] = series_versions(cal, occ)
            assert utc_instant(covered["occurred_at"]) == utc_instant(master["updated"])  # 21:40
            carols = [v for v in series_versions(cal, series)
                      if v["contact_id"] == carol and v["change"] == "scheduled"]
            assert covered["source_doc_id"] == f"{carols[0]['source_doc_id']}#{moved['originalStartTime']['dateTime']}"
            assert covered["notes"] == carols[0]["notes"]
            # The series' owner, current state and versions are untouched by the occurrence.
            assert (series_versions(cal, series), cal.state(series)) == series_before
            assert_carries_nothing_of(cal, occ, alice, ALICE, series)
            # The read view stays counterparty-scoped (D18): Carol's acceptance is her own.
            accepted_at = series_view_of(cal, series, carol)["acceptance"]["accepted_at"]
            assert utc_instant(accepted_at) == utc_instant(carol_master["updated"])



# ── B2: projection keeps each counterparty's memory its own ──────────────────

def _reassigned(cal) -> tuple[str, str, str]:
    """e1 for Alice on the 15th, then the same slot for Carol: (record, alice, carol)."""
    cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
    cal.run()
    cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                  guests=((CAROL, "accepted"),)))
    cal.run()
    return cal.record("e1"), contact_of(cal, ALICE), contact_of(cal, CAROL)


class TestReassignmentProjection:
    def test_initial_assignment_is_the_new_customers_alone(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("n1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=()))
            cal.run()
            cid = record_of(cal, "n1")
            assert ledger_docs(cal, cid) == {}              # no one's memory yet
            cal.put(event("n1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            carol = contact_of(cal, CAROL)
            docs = ledger_docs(cal, cid)
            assert sorted(docs) == [f"ledger:{cid}:v2", f"ledger:{cid}:v3"]
            assigned = docs[f"ledger:{cid}:v2"]
            assert assigned["metadata"]["kind"] == "provider_record.counterparty"
            assert assigned["metadata"]["record_id"] == cid
            assert assigned["metadata"]["counterparty_role"] == "assigned"
            assert assigned["content"].startswith("COUNTERPARTY ASSIGNED")
            # Carol's state is her own version, recorded with the change (Fable, X1 F2).
            assert "held by the business at 2027-01-15" in docs[f"ledger:{cid}:v3"]["content"]
            assert current_docs(docs) == [f"ledger:{cid}:v3"]
            assert_isolated(docs)
            assert named(assigned) == named(docs[f"ledger:{cid}:v3"]) == {carol}

    def test_reassignment_ends_one_customers_memory_and_begins_the_others(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid, alice, carol = _reassigned(cal)
            docs = ledger_docs(cal, cid)
            assert sorted(docs) == [f"ledger:{cid}:v1", f"ledger:{cid}:v2",
                                    f"ledger:{cid}:v2:ended", f"ledger:{cid}:v3"]
            assert_isolated(docs)
            v1, ended, assigned = (docs[f"ledger:{cid}:v1"], docs[f"ledger:{cid}:v2:ended"],
                                   docs[f"ledger:{cid}:v2"])
            # Alice keeps her history and learns that it ended (``:ended``, Fable F2); it is
            # not CURRENT, and the marker names nothing of the incoming side.
            assert named(v1) == named(ended) == {alice}
            assert LEDGER_CURRENT_TAG not in v1["tags"]
            assert v1["content"].startswith("ENDED: version 1")
            assert "(that ended at version 2)" in v1["content"]
            assert v1["metadata"]["ledger_role"] == "ended"
            assert "current_version" not in v1["metadata"]
            assert ended["content"].startswith("COUNTERPARTY ENDED")
            assert ended["metadata"]["counterparty_role"] == "ended"
            assert carol not in ended["content"] and "Supporting" not in ended["content"]
            # Carol learns that it began (``ledger:<id>:v2``); her own state is CURRENT.
            assert named(assigned) == named(docs[f"ledger:{cid}:v3"]) == {carol}
            assert current_docs(docs) == [f"ledger:{cid}:v3"]
            assert docs[f"ledger:{cid}:v3"]["content"].startswith("CURRENT: version 3")
            # Scoped recall finds each customer's own documents only.
            for mine, other in ((alice, carol), (carol, alice)):
                found = cal.hindsight.recall("x", bank_id=BANK, tags=[f"ent:{mine}"])["results"]
                assert found and all(other not in r["text"] for r in found)
                assert all(f"ent:{other}" not in r["tags"] for r in found)
            assert processing_state(cal) == (NO_ONE_WAITING, 0)

    def test_later_changes_never_reach_the_earlier_customers_memory(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid, alice, carol = _reassigned(cal)
            before = {d: item for d, item in ledger_docs(cal, cid).items()
                      if named(item) == {alice}}
            cal.put(event("e1", "2027-01-20", updated="2026-11-22T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            cal.put(event("e1", "2027-01-22", updated="2026-11-23T10:00:00.000Z",
                          guests=((CAROL, "accepted"),)))
            cal.run()
            docs = ledger_docs(cal, cid)
            assert_isolated(docs)
            # Alice's documents are exactly as they were when her association ended.
            assert {d: docs[d] for d in before} == before
            assert all("2027-01-2" not in item["content"] for item in before.values())
            # Carol's timeline is current: v5 is CURRENT, v4 and v3 superseded, the assignment
            # (which states no slot) unchanged.
            assert current_docs(docs) == [f"ledger:{cid}:v5"]
            assert docs[f"ledger:{cid}:v5"]["content"].startswith("CURRENT: version 5")
            assert docs[f"ledger:{cid}:v4"]["content"].startswith("SUPERSEDED: version 4")
            # The first state of Carol's own follows none of Alice's versions.
            assert "follows version" not in docs[f"ledger:{cid}:v3"]["content"]
            assert docs[f"ledger:{cid}:v3"]["metadata"]["previous_version"] == ""
            assert docs[f"ledger:{cid}:v4"]["metadata"]["previous_version"] == "3"
            assert "2027-01-2" not in docs[f"ledger:{cid}:v2"]["content"]
            assert cal.state(cid)["version"] == 5
            # Back to Alice: her marker stays as it was; Carol's association ends.
            cal.put(event("e1", "2027-01-22", updated="2026-11-24T10:00:00.000Z"))
            cal.run()
            docs = ledger_docs(cal, cid)
            assert_isolated(docs)
            assert docs[f"ledger:{cid}:v2:ended"] == before[f"ledger:{cid}:v2:ended"]
            assert named(docs[f"ledger:{cid}:v6:ended"]) == {carol}     # Carol's ended
            assert named(docs[f"ledger:{cid}:v6"]) == {alice}
            assert named(docs[f"ledger:{cid}:v7"]) == {alice}
            assert current_docs(docs) == [f"ledger:{cid}:v7"]
            assert docs[f"ledger:{cid}:v5"]["content"].startswith("ENDED: version 5")

    def test_repeated_projection_changes_nothing(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cid, _, _ = _reassigned(cal)
            sent = len(cal.hindsight.retained[BANK])
            docs = ledger_docs(cal, cid)
            cal.run()
            cal.run()
            assert len(cal.hindsight.retained[BANK]) == sent
            assert ledger_docs(cal, cid) == docs

    def test_documents_projected_by_the_first_x05_commit_are_corrected(self, tmp_path) -> None:
        """e098 projected one reassignment document scoped to both customers, and left
        Alice's v1 CURRENT.  The outbox fingerprint differs from the desired document, so
        the stage resubmits it, replacing the server's copy in place."""
        with calendar(tmp_path) as cal:
            cid, alice, carol = _reassigned(cal)
            docs = ledger_docs(cal, cid)
            leaky = {
                f"ledger:{cid}:v2": dict(
                    docs[f"ledger:{cid}:v2"],
                    content=f"COUNTERPARTY CHANGED: from {alice} to {carol}",
                    tags=[f"ent:{alice}", f"ent:{carol}", "kind:ledger.counterparty"],
                    entities=[{"text": alice, "type": "person"},
                              {"text": carol, "type": "person"}]),
                f"ledger:{cid}:v1": dict(
                    docs[f"ledger:{cid}:v1"], content="CURRENT: version 1 is the latest",
                    tags=[f"ent:{alice}", "kind:ledger.state", LEDGER_CURRENT_TAG]),
            }
            self._as_projected(cal, leaky, drop=[f"ledger:{cid}:v2:ended", f"ledger:{cid}:v3"])
            cal.run()
            assert ledger_docs(cal, cid) == docs
            assert_isolated(ledger_docs(cal, cid))

    def test_reconciliation_corrects_a_drifted_server_copy(self, tmp_path) -> None:
        """The outbox says confirmed and unchanged, but the server's copy carries the leaked
        tags: the bank reconciliation finds it drifted and the stage resubmits it."""
        with calendar(tmp_path) as cal:
            cid, _, carol = _reassigned(cal)
            docs = ledger_docs(cal, cid)
            good = docs[f"ledger:{cid}:v2:ended"]                # Alice's marker
            cal.hindsight.retained[BANK].append(
                dict(good, tags=[*good["tags"], f"ent:{carol}"]))
            for _ in range(2):
                result = run_source(
                    cal.adapter, db_path=cal.db, commitment=CommitmentStageConfig(),
                    projection=ProjectionConfig(
                        client=cal.hindsight, bank_id=BANK, usage_guard=Guard(),
                        limits=ProjectionLimits(reconcile_every_hours=0)))
                assert result.status == "succeeded", result.error
            assert ledger_docs(cal, cid)[f"ledger:{cid}:v2:ended"]["tags"] == good["tags"]
            assert_isolated(ledger_docs(cal, cid))

    @staticmethod
    def _as_projected(cal, items: dict[str, dict], drop: list[str]) -> None:
        """Hindsight and the outbox as an earlier render left them."""
        store = cal.hindsight.retained[BANK]
        store[:] = [d for d in store if d["document_id"] not in drop]
        store.extend(items.values())
        conn = connect(cal.db)
        try:
            for doc_id, item in items.items():
                conn.execute("UPDATE hindsight_projection SET content_sha256=?"
                             " WHERE bank_id=? AND signal_id=?",
                             (_fingerprint(item), BANK, doc_id))
            for doc_id in drop:
                conn.execute("DELETE FROM hindsight_projection WHERE bank_id=? AND signal_id=?",
                             (BANK, doc_id))
            conn.commit()
        finally:
            conn.close()


@pytest.mark.parametrize("guests", [(), ((CAROL, "accepted"),)])
def test_executor_basis_moves_with_every_counterparty_change(tmp_path, guests) -> None:
    """A proposal approved on the version before any change of counterparty is stale."""
    from olo.executor.ledger_view import ledger_basis
    with calendar(tmp_path) as cal:
        cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
        cal.run()
        cid = cal.record("e1")
        conn = connect(cal.db)
        before = ledger_basis(conn, cid)
        conn.close()
        cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z", guests=guests))
        cal.run()
        conn = connect(cal.db)
        try:
            assert ledger_basis(conn, cid) != before
        finally:
            conn.close()


# ── Fable's recurring provider-record decision: the business's uninterrupted acceptance ──

def _as(base: dict, email: str, updated: str, **changes) -> dict:
    """A revision of a series shape whose organiser (its counterparty) is *email*."""
    return dict(shapes.revision(base, updated=updated, **changes),
                organizer={"email": email}, creator={"email": email})


def _occurrence(email: str, updated: str, original: str = "2026-12-18T16",
                start: str = "2026-12-19T16") -> dict:
    return _as(shapes.occurrence(shapes.S1, original, updated=updated, response="needsAction",
                                 start=start, created="2026-11-30T21:39:24.000Z"),
               email, updated)


def _source(cal) -> str:
    [(src,)] = cal.query("SELECT DISTINCT source FROM signal_resolution")
    return src


def _resolution(cal, eid: str) -> list[tuple]:
    return cal.query(
        "SELECT sr.commitment_status, sr.commitment_outcome, sr.updated_at FROM signal_resolution sr"
        " JOIN signals s ON s.external_id=sr.signal_id AND s.source=sr.source"
        " WHERE json_extract(s.payload, '$.event_id')=? ORDER BY s.id", (eid,))


def _requeue(cal) -> int:
    from olo.calendar_commitments import requeue_misjudged_occurrences
    conn = connect(cal.db)
    try:
        return requeue_misjudged_occurrences(conn, _source(cal), "2026-12-01T00:00:00.000000Z")
    finally:
        conn.close()


class TestRecurringAcceptanceAcrossCounterparties:
    def test_the_holders_own_version_is_cited_when_it_held_the_series_then(self, tmp_path) -> None:
        """Carol held the series at the occurrence revision's time: the coverage cites that
        version of hers, and is stamped with the business's acceptance (Alice's 21:40)."""
        master = shapes.step("accepted")[0]
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            series = cal.record(shapes.S1)
            cal.put(_as(master, CAROL, "2026-11-30T21:42:00.000Z"))
            cal.run()
            cal.put(_as(master, CAROL, "2026-11-30T21:44:00.000Z", summary="Weekly, renamed"))
            cal.run()
            moved = _occurrence(CAROL, "2026-11-30T21:43:00.000Z")
            cal.put(moved)
            cal.run()
            carol, alice = contact_of(cal, CAROL), contact_of(cal, ALICE)
            occ = record_of(cal, moved["id"])
            [covered, *_] = series_versions(cal, occ)
            assert covered["change"] == "occurrence_covered" and covered["contact_id"] == carol
            assert utc_instant(covered["occurred_at"]) == utc_instant(master["updated"])
            [in_force_then] = [v for v in series_versions(cal, series)
                               if v["contact_id"] == carol and v["change"] != "counterparty_changed"
                               and utc_instant(v["occurred_at"]) <= utc_instant(moved["updated"])]
            assert covered["source_doc_id"].startswith(in_force_then["source_doc_id"] + "#")
            assert_carries_nothing_of(cal, occ, alice, ALICE, series)

    def test_an_occurrence_older_than_a_genuine_interruption_stays_stale(self, tmp_path) -> None:
        """A decline interrupts the business's acceptance: an occurrence revision older than the
        re-acceptance is stale, and one after it applies."""
        master = shapes.step("accepted")[0]
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            cal.put(shapes.revision(master, updated="2026-11-30T21:42:00.000Z", response="declined"))
            cal.run()
            cal.put(shapes.revision(master, updated="2026-11-30T21:44:00.000Z", response="accepted"))
            cal.run()
            older = _occurrence(ALICE, "2026-11-30T21:43:00.000Z")
            cal.put(older)
            cal.run()
            assert occurrence_outcomes(cal, older["id"]) == ["stale_revision"]
            assert cal.query("SELECT COUNT(*) FROM provider_records WHERE provider_key=?",
                             (event_key("primary", older["id"]),)) == [(0,)]
            newer = _occurrence(ALICE, "2026-11-30T21:46:00.000Z")
            cal.put(newer)
            cal.run()
            occ = record_of(cal, newer["id"])
            [covered, *_] = series_versions(cal, occ)
            assert utc_instant(covered["occurred_at"]) == utc_instant("2026-11-30T21:44:00.000Z")

    def test_an_interruption_before_a_reassignment_still_makes_it_stale(self, tmp_path) -> None:
        """Alice declined at 21:42, the series became Carol's (accepted) at 21:50: Carol's 21:45
        occurrence revision waits for Carol's version, then is stale — and stays stale, never
        re-queued again by the correction, however often the stage runs."""
        master = shapes.step("accepted")[0]
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            cal.put(shapes.revision(master, updated="2026-11-30T21:42:00.000Z", response="declined"))
            cal.run()
            moved = _occurrence(CAROL, "2026-11-30T21:45:00.000Z")
            cal.put(moved)
            cal.run()
            assert occurrence_outcomes(cal, moved["id"]) == ["no_commitment"]
            cal.put(_as(master, CAROL, "2026-11-30T21:50:00.000Z", response="accepted"))
            cal.run()
            cal.run()
            assert occurrence_outcomes(cal, moved["id"]) == ["stale_revision"]
            settled = _resolution(cal, moved["id"])
            assert _requeue(cal) == 0
            cal.run()
            cal.run()
            assert _resolution(cal, moved["id"]) == settled
            assert cal.query("SELECT COUNT(*) FROM provider_records WHERE provider_key=?",
                             (event_key("primary", moved["id"]),)) == [(0,)]

    def test_coverage_uses_the_recurrence_rule_in_force_at_the_revisions_time(self, tmp_path) -> None:
        """The series was shortened at 21:41:24 (UNTIL drops the 1 January occurrence).  A
        revision of that occurrence from 21:41:00, when the four-week rule was in force, is
        covered; one from after the shortening is not."""
        master = shapes.step("accepted")[0]
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            cal.put(shapes.step("shortened")[0])
            cal.run()
            then = _occurrence(ALICE, "2026-11-30T21:41:00.000Z", original="2027-01-01T16",
                               start="2027-01-02T16")
            cal.put(then)
            cal.run()
            assert occurrence_outcomes(cal, then["id"]) == ["applied"]
            assert holders(cal, record_of(cal, then["id"]))[0][0] == "occurrence_covered"

    def test_a_revision_after_the_rule_dropped_the_slot_is_not_covered(self, tmp_path) -> None:
        master = shapes.step("accepted")[0]
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            cal.put(shapes.step("shortened")[0])
            cal.run()
            after = _occurrence(ALICE, "2026-11-30T21:42:00.000Z", original="2027-01-01T16",
                                start="2027-01-02T16")
            cal.put(after)
            cal.run()
            versions = cal.query(
                "SELECT v.change FROM provider_record_versions v JOIN provider_records r"
                " ON r.id=v.record_id WHERE r.provider_key=?",
                (event_key("primary", after["id"]),))
            assert ("occurrence_covered",) not in versions

    def test_a_misjudged_stale_occurrence_is_re_queued_once(self, tmp_path) -> None:
        """An occurrence revision the earlier rule left ``stale_revision`` (Carol's acceptance
        read from her own versions) is re-queued once through the series' re-queue and applied;
        further runs re-queue nothing and change nothing."""
        master = shapes.step("accepted")[0]
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            series = cal.record(shapes.S1)
            moved = _occurrence(CAROL, "2026-11-30T21:45:00.000Z")
            cal.put(moved)
            cal.run()
            cal.put(_as(master, CAROL, "2026-11-30T21:50:00.000Z"))
            cal.run()
            # As the earlier rule decided it (a deployment upgraded from 8b4cfa5ea2).
            conn = connect(cal.db)
            with conn:
                conn.execute("UPDATE signal_resolution SET commitment_status='skipped',"
                             " commitment_outcome='stale_revision' WHERE signal_id IN (SELECT"
                             " external_id FROM signals WHERE json_extract(payload, '$.event_id')=?)",
                             (moved["id"],))
            conn.close()
            assert occurrence_outcomes(cal, moved["id"]) == ["stale_revision"]
            series_before = (series_versions(cal, series), cal.state(series))
            assert _requeue(cal) == 1
            assert _requeue(cal) == 0                      # already pending
            cal.run()
            assert occurrence_outcomes(cal, moved["id"]) == ["applied"]
            occ = record_of(cal, moved["id"])
            versions = series_versions(cal, occ)
            settled = _resolution(cal, moved["id"])
            for _ in range(3):
                assert _requeue(cal) == 0
                cal.run()
            assert series_versions(cal, occ) == versions
            assert _resolution(cal, moved["id"]) == settled
            assert (series_versions(cal, series), cal.state(series)) == series_before
