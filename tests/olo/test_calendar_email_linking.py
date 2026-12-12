"""Calendar events in one business database (post-audit batch 4).

``Business`` runs the real worker (identity, the deterministic calendar
stage, the provider records) over Calendar API-shaped events, served by a ``Queue``.
"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from olo.adapters import FetchBatch
from olo.adapters.gcal import _event_to_signal
from olo.commitments import CommitmentStageConfig
from olo.ledger import get_all_versions, get_current_state
from olo.runner import run_source
from olo.store import connect
from tests.olo.test_calendar_commitments import event


class Queue:
    def __init__(self, source: str) -> None:
        self.source, self.queue, self.n = source, [], 0

    def fetch(self, cursor, *, limit):
        batch, self.queue = self.queue, []
        self.n += 1
        return FetchBatch(signals=batch, has_more=False, next_cursor=f"c{self.n}")


class Business:
    def __init__(self, tmp_path: Path) -> None:
        self.db = tmp_path / "olo.db"
        self.gcal = Queue("gcal_biz")

    def calendar(self, *resources: dict) -> None:
        fetched = datetime(2026, 11, 26, tzinfo=UTC)
        self.gcal.queue.extend(_event_to_signal(r, "gcal_biz", fetched, "primary") for r in resources)
        assert run_source(self.gcal, db_path=self.db,
                          commitment=CommitmentStageConfig()).status == "succeeded"

    def rows(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = connect(self.db)
        try:
            return [tuple(r) for r in conn.execute(sql, params)]
        finally:
            conn.close()

    def only(self) -> str:
        [(cid,)] = self.rows("SELECT id FROM provider_records")
        return cid

    def state(self, cid: str) -> dict:
        conn = connect(self.db)
        try:
            return get_current_state(conn, cid)
        finally:
            conn.close()

    def versions(self, cid: str) -> list[tuple]:
        conn = connect(self.db)
        try:
            return [(v["source_kind"].split(".")[0], v["change"], v["slot_date"],
                     v["slot_start"]) for v in get_all_versions(conn, cid)]
        finally:
            conn.close()


def test_a_same_day_time_change_is_a_change_of_the_record(tmp_path) -> None:
    from olo.projection import desired_documents
    b = Business(tmp_path)
    b.calendar(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
    b.calendar(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                     start={"dateTime": "2027-01-15T17:00:00-05:00"},
                     end={"dateTime": "2027-01-15T18:00:00-05:00"}))
    cid = b.only()
    assert b.versions(cid) == [
        ("calendar", "scheduled", "2027-01-15", "2027-01-15T15:00:00-05:00"),
        ("calendar", "rescheduled", "2027-01-15", "2027-01-15T17:00:00-05:00")]
    assert b.state(cid)["scheduled_start"] == "2027-01-15T17:00:00-05:00"
    conn = connect(b.db)
    docs = {d["document_id"]: d for d in desired_documents(conn, "gcal_biz")}
    conn.close()
    current = docs[f"ledger:{cid}:v2"]
    assert "at 2027-01-15T17:00:00-05:00" in current["content"]
    assert "CURRENT" in current["content"] and "SUPERSEDED" in docs[f"ledger:{cid}:v1"]["content"]
