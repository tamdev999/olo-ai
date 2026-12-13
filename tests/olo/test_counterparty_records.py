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
from olo.ledger import STATUS_CANCELLED, get_all_versions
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


NO_ONE_WAITING = {"identity_ambiguous": 0, "identifier_conflicts": 0}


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

    def test_a_revision_with_several_customers_still_waits_for_identity(self, tmp_path) -> None:
        with calendar(tmp_path) as cal:
            cal.put(event("n1", "2027-01-15", updated="2026-11-20T10:00:00.000Z", guests=()))
            cal.run()
            cid = record_of(cal, "n1")
            cal.put(event("n1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                          guests=((ALICE, "accepted"), (BOB, "accepted"))))
            cal.run()
            assert holders(cal, cid) == [("scheduled", None)]    # never a guess
            waiting, _ = processing_state(cal)
            assert waiting == {"identity_ambiguous": 1, "identifier_conflicts": 0}
            cal.put(event("a1", "2027-01-15", updated="2026-11-20T10:00:00.000Z",
                          guests=((ALICE, "accepted"), (BOB, "accepted"))))
            cal.run()
            assert cal.query("SELECT COUNT(*) FROM provider_records WHERE provider_key=?",
                             (event_key("primary", "a1"),)) == [(0,)]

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
        """An occurrence revision naming Carol found no series of hers; the series becoming
        Carol's, with no change of schedule, decides that revision again.  Carol's acceptance
        of the series is her own version, from the revision that made her its counterparty
        (Fable, X1 F2): a re-queued occurrence revision older than it cannot tell the
        occurrence's state under it and fails closed; the occurrence's next revision is decided
        under Carol's acceptance."""
        s1 = event_key("primary", shapes.S1)
        master = shapes.step("accepted")[0]                     # Alice's series, accepted
        carol_master = dict(shapes.revision(master, updated="2026-11-30T21:50:00.000Z"),
                            organizer={"email": CAROL}, creator={"email": CAROL})
        moved = dict(shapes.step("moved")[1], organizer={"email": CAROL},
                     creator={"email": CAROL})
        with calendar(tmp_path) as cal:
            cal.put(master)
            cal.run()
            series = cal.query("SELECT id FROM provider_records WHERE provider_key=?", (s1,))[0][0]
            cal.put(dict(moved, updated="2026-11-30T21:45:00.000Z"))
            cal.run()
            occ_key = event_key("primary", moved["id"])
            assert cal.query("SELECT COUNT(*) FROM provider_records WHERE provider_key=?",
                             (occ_key,)) == [(0,)]
            [(outcome,)] = cal.query(
                "SELECT commitment_outcome FROM signal_resolution sr JOIN signals s"
                " ON s.external_id=sr.signal_id WHERE json_extract(s.payload, '$.event_id')=?",
                (moved["id"],))
            assert outcome == "no_commitment"
            cal.put(carol_master)
            cal.run()
            carol = contact_of(cal, CAROL)
            assert holders(cal, series)[-2:] == [("counterparty_changed", carol),
                                                 ("scheduled", carol)]
            cal.run()                                   # the re-queued occurrence revision
            assert cal.query("SELECT COUNT(*) FROM provider_records WHERE provider_key=?",
                             (occ_key,)) == [(0,)]
            outcomes = [r[0] for r in cal.query(
                "SELECT commitment_outcome FROM signal_resolution sr JOIN signals s"
                " ON s.external_id=sr.signal_id AND s.source=sr.source"
                " WHERE json_extract(s.payload, '$.event_id')=?", (moved["id"],))]
            assert outcomes == ["stale_revision"]
            cal.put(dict(moved, updated="2026-11-30T21:55:00.000Z"))
            cal.run()
            occ = record_of(cal, moved["id"])
            assert [a for a, _ in holders(cal, occ)] == ["occurrence_covered", "response_awaited"]
            assert {c for _, c in holders(cal, occ)} == {carol}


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
