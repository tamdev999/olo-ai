"""X1 technical-foundation remediation: one regression per finding of Neon's second audit
(F1–F8, D1–D5), each the audit's reproduction turned into the behaviour the remediation
guarantees.  Synthetic data and in-process doubles only.

Fable's decisions these encode: one projection lease per business (F1); a version belongs to the
counterparty recorded on it and the earlier holder sees only ``:ended`` (F2/F5); budget and caps
are business totals and every model-triggering request is guarded and accounted (F6); signals are
``sig:<source>:<external id>`` (F8); the exact owner-stated profile name is the only exemption in
the business bank's gate (F4)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from olo.hindsight.client import HindsightAPIError, HindsightError
from olo.ledger import ProviderRevision, get_current_state, reassign, record
from olo.memory import documents, timeline
from olo.memory.documents import BUSINESS_SCOPE_TAG
from olo.memory.recall import recall_business
from olo.memory.vault import VaultRefused, state_fact
from olo.projection import ProjectionConfig, ProjectionLimits, run_projection_stage
from olo.signals import ContentBlob, NormalizedSignal
from olo.store import acquire_run, connect, ensure_signal_resolution, ingest_batch
from tests.olo.memory.test_business_bank_stage import TwoBanks
from tests.olo.memory.test_recall import Recaller, item, observation
from tests.olo.memory.test_vault import executor_config
from tests.olo.memory.world import (
    ALICE,
    BOB,
    EVENT,
    NOW,
    OWNER,
    SOURCE,
    build,
    owner_fact,
    schedule,
)
from tests.olo.test_s5_pipeline import Guard

pytestmark = pytest.mark.not_integration

CP, BIZ = "olo-cp", "olo-biz"
CAROL = "cid_carol0003"


def run_business(*args, **kw):
    """The scheduled entry point (imported here so each test reports on its own against a
    tree that predates it)."""
    from olo.projection import run_business_projection
    return run_business_projection(*args, **kw)


def at(hour: int = 12, day: int = 11) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=UTC)


def clock(hour: int = 12, day: int = 11):
    return lambda: at(hour, day)


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    c.execute("INSERT INTO olo_bindings VALUES ('business_id', 'biz', ?)", (NOW,))
    c.commit()
    yield c
    c.close()


def business_cfg(hs, tmp_path, guard=None, **limits) -> ProjectionConfig:
    return ProjectionConfig(client=hs, bank_id=BIZ, usage_guard=guard or Guard(),
                            role="business", enforced_config=executor_config(tmp_path),
                            limits=ProjectionLimits(**limits), await_commitment=False)


def both_cfg(hs, tmp_path, cp_guard=None, biz_guard=None, **limits) -> ProjectionConfig:
    business = business_cfg(hs, tmp_path, biz_guard, **limits)
    return ProjectionConfig(client=hs, bank_id=CP, usage_guard=cp_guard or Guard(),
                            limits=ProjectionLimits(**limits), await_commitment=False,
                            business=business)


def add_signal(conn, source: str, external_id: str, direction: str, body: str, contact: str):
    raw = body.encode()
    sha = hashlib.sha256(raw).hexdigest()
    sig = NormalizedSignal(
        source=source, external_id=external_id,
        kind="email.content", occurred_at=at(10, 10), subject=f"sub-{source}",
        payload={"direction": direction, "content_refs": [
            {"sha256": sha, "media_type": "text/plain", "size": len(raw), "role": "body"}]},
        blobs=(ContentBlob(sha, "text/plain", raw),))
    run = acquire_run(source, "test", conn)
    ingest_batch(source, run, (sig,), None, None, conn)
    from olo.store import finish_run
    finish_run(source, run, "succeeded", conn)
    conn.execute("BEGIN IMMEDIATE")
    ensure_signal_resolution(conn, [sig], source, NOW)
    conn.execute("UPDATE signal_resolution SET identity_status='resolved', contact_id=?"
                 " WHERE signal_id=? AND source=?", (contact, external_id, source))
    conn.execute("COMMIT")


def seed_outcome(conn, oid: str = "o1", with_ref: bool = True) -> None:
    """An outcome record written directly (as a database from another version holds it)."""
    cols = ("id, contact_id, action_type, facets, proposal, decision, result, source_handle,"
            " decided_at, recorded_at" + (", business_ref" if with_ref else ""))
    values = [oid, ALICE, "message.reply", '{"message_role": "answer"}', "p", "approved",
              "verified", "sig:gmail_biz:m-a1", "2026-12-07T10:00:00+00:00", NOW]
    if with_ref:
        values.append(hashlib.sha256(oid.encode()).hexdigest()[:32])
    conn.execute(f"INSERT INTO outcome_records ({cols}) VALUES ({','.join('?' * len(values))})",
                 values)
    conn.commit()


# ── F1: one projection lease per business ────────────────────────────────────

def test_f1_concurrent_sources_submit_each_document_once(conn, tmp_path) -> None:
    """REPRO 1 inverted: while one source's run projects, another source's run (its own
    connection, its own thread) finds the business's lease held, reports busy and submits
    nothing; each desired document is submitted once and the window cap holds."""
    owner_fact(conn, "hours", "We open at nine.")
    other = connect(tmp_path / "olo.db")
    hs = TwoBanks()
    cfg = business_cfg(hs, tmp_path, max_docs_per_window=50)
    inside, other_done = threading.Event(), threading.Event()
    real_retain, calls = hs.retain, []

    def retain(items, **kw):
        calls.append([i["document_id"] for i in items])
        inside.set()
        other_done.wait(10)
        return real_retain(items, **kw)
    hs.retain = retain
    results: dict = {}
    first = threading.Thread(target=lambda: results.__setitem__("gmail", run_business(
        conn, "gmail_biz", cfg, clock(), owner="t:gmail")))
    first.start()
    assert inside.wait(10)
    results["gcal"] = run_business(other, "gcal_biz", cfg, clock(), owner="t:gcal")
    other_done.set()
    first.join(10)
    other.close()
    assert results["gcal"]["busy"] == 1 and "submitted" not in results["gcal"]
    assert results["gmail"].get("busy") is None
    docs = [d for batch in calls for d in batch]
    assert len(docs) == len(set(docs)) and "fact:hours" in docs


def test_f1_scheduled_and_manual_operations_cannot_race(conn, tmp_path) -> None:
    from olo.hindsight.lease import ProjectionBusy, projection_lease
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    manual = connect(tmp_path / "olo.db")
    with projection_lease(manual, "operator:test", clock=clock()):
        got = run_business(conn, SOURCE, business_cfg(hs, tmp_path), clock(),
                                      owner="runner")
        assert got["busy"] == 1 and hs.docs(BIZ) == {}
    with projection_lease(conn, "runner", clock=clock()):
        with pytest.raises(ProjectionBusy):
            with projection_lease(manual, "operator:test", clock=clock()):
                pass
    manual.close()
    # Busy is not a failure: health does not count it as degraded.
    from olo.health import PROJECTION_DEGRADED, _nonzero
    assert _nonzero({"busy": 1, "busy_holder": "x"}, PROJECTION_DEGRADED) == {}


def test_f1_a_superseded_holder_stops_before_its_next_call(conn, tmp_path) -> None:
    """A holder whose lease expired and was taken cannot make another Hindsight call, and its
    release does not report success (R1: the run it finishes was abandoned to the successor)."""
    from olo.hindsight.lease import FencedClient, projection_lease
    from olo.store import LeaseLost
    hs = TwoBanks()
    stale = connect(tmp_path / "olo.db")
    with pytest.raises(LeaseLost, match="before it finished"):
        with projection_lease(stale, "slow", clock=clock(12), ttl=60) as lease:
            fenced = FencedClient(hs, lease)
            fenced.ensure_bank(BIZ)                       # held: goes through
            with projection_lease(conn, "next", clock=clock(13), ttl=60):
                before = list(hs.retained.get(BIZ, []))
                lease.clock = clock(13)
                with pytest.raises(LeaseLost):
                    fenced.retain([{"document_id": "x", "content": "y"}], operation_id="o",
                                  async_=True, bank_id=BIZ)
                assert hs.retained.get(BIZ, []) == before
    stale.close()


def test_f1_every_bank_mutation_happens_under_the_lease(conn, tmp_path) -> None:
    """Retains, retirement, holds, consolidation and mental-model requests all go through the
    fenced client: each call sees the business's lease held by the running projection."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    watcher = connect(tmp_path / "olo.db")
    seen: list[tuple[str, bool]] = []

    class Watched:
        def __getattr__(self, name):
            attr = getattr(hs, name)
            if not callable(attr):
                return attr

            def call(*a, **kw):
                held = watcher.execute("SELECT 1 FROM source_leases WHERE source="
                                       "'projection:biz'").fetchone() is not None
                seen.append((name, held))
                return attr(*a, **kw)
            return call
    cfg = business_cfg(Watched(), tmp_path)
    run_business(conn, SOURCE, cfg, clock(12), owner="runner")
    owner_fact(conn, "hours", "We open at nine.", retract=True,
               stated_at="2026-12-11T13:00:00+00:00")
    run_business(conn, SOURCE, cfg, clock(14), owner="runner")
    watcher.close()
    names = {n for n, _ in seen}
    assert {"retain", "create_mental_model", "delete_document"} <= names
    assert all(held for _, held in seen)


def test_f1_an_interrupted_run_releases_or_expires_and_the_next_recovers(conn, tmp_path) -> None:
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    cfg = business_cfg(hs, tmp_path)

    def crash(point):
        if point == "after_projection_enqueue":
            raise RuntimeError("killed")
    with pytest.raises(RuntimeError):
        run_business(conn, SOURCE, cfg, clock(12), owner="runner", _fault=crash)
    assert conn.execute("SELECT COUNT(*) FROM source_leases WHERE source='projection:biz'"
                        ).fetchone()[0] == 0
    got = run_business(conn, SOURCE, cfg, clock(13), owner="runner")
    assert got.get("busy") is None and "fact:hours" in hs.docs(BIZ)
    # A process that died holding the lease: it expires, and the next holder proceeds.
    acquire_run("projection:biz", "dead", conn, clock=clock(13), ttl=60)
    assert run_business(conn, SOURCE, cfg, clock(13), owner="r")["busy"] == 1
    assert run_business(conn, SOURCE, cfg, clock(14), owner="r").get("busy") is None


# ── F6: aggregate budget, every model request guarded and accounted ──────────

def test_f6_mental_models_are_not_created_over_budget(conn, tmp_path) -> None:
    """REPRO 4 inverted."""
    owner_fact(conn, "hours", "We open at nine.")
    hs, guard = TwoBanks(), Guard()
    guard.hours["2026-12-11T12:00:00Z"] = (0, 10_000_000)
    counts = run_projection_stage(conn, SOURCE, business_cfg(hs, tmp_path, guard), clock())
    assert counts["budget_exceeded"] == 1 and counts["submitted"] == 0
    assert set(counts["mental_models"].values()) == {"deferred: budget"}
    assert hs.models == {}


def test_f6_unreadable_usage_submits_nothing(conn, tmp_path) -> None:
    owner_fact(conn, "hours", "We open at nine.")
    hs, guard = TwoBanks(), Guard()
    guard.unavailable = True
    counts = run_projection_stage(conn, SOURCE, business_cfg(hs, tmp_path, guard), clock())
    assert counts["submitted"] == 0 and hs.models == {} and hs.docs(BIZ) == {}


def test_f6_caps_and_spend_are_business_totals(conn, tmp_path) -> None:
    """Enabling the business bank never raises what the business may submit or spend: the
    counterparty bank's submissions fill the window cap the business bank then meets, and the
    counterparty bank's spend stops the business bank."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    counts = run_business(conn, SOURCE, both_cfg(hs, tmp_path,
                                                            max_docs_per_window=4), clock(),
                                     owner="r")
    submitted = counts["submitted"] + counts["business_bank"]["submitted"]
    assert submitted <= 4 and counts["business_bank"]["deferred"] >= 1
    spent = Guard()
    spent.hours["2026-12-11T12:00:00Z"] = (0, 10_000_000)
    hs2 = TwoBanks()
    db2 = tmp_path / "second"
    db2.mkdir()
    c2 = build(db2)
    owner_fact(c2, "hours", "We open at nine.")
    got = run_business(c2, SOURCE, both_cfg(hs2, db2, cp_guard=spent), clock(),
                                  owner="r")
    c2.close()
    assert got["business_bank"]["budget_exceeded"] == 1
    assert got["business_bank"]["submitted"] == 0 and hs2.models == {}


def test_f6_model_requests_are_accounted_and_a_lost_reply_is_adopted(conn, tmp_path) -> None:
    """The intent is persisted before the request is sent; the returned id replaces it; a
    request whose reply was lost stays submitted and is adopted from the server's listing."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    watcher = connect(tmp_path / "olo.db")
    intents_at_send: list[int] = []
    real_create = hs.create_mental_model

    def create(model, bank_id=None):
        intents_at_send.append(watcher.execute(
            "SELECT COUNT(*) FROM hindsight_operations WHERE kind='mental_model'"
            " AND status='submitted' AND operation_id LIKE 'intent:%'").fetchone()[0])
        if model["id"] == "olo-owner-responses":
            real_create(model, bank_id=bank_id)
            raise HindsightError("connection reset")        # reply lost
        return real_create(model, bank_id=bank_id)
    hs.create_mental_model = create
    cfg = business_cfg(hs, tmp_path)
    run_projection_stage(conn, SOURCE, cfg, clock(12))
    watcher.close()
    assert intents_at_send == [1, 1]
    rows = dict(conn.execute("SELECT operation_id, status FROM hindsight_operations"
                             " WHERE kind='mental_model'").fetchall())
    assert rows.get("mm-olo-business-operations") == "completed"
    [lost] = [op for op in rows if op.startswith("intent:")]
    hs.ops["srv-refresh-1"] = "processing"
    # As Hindsight 1.2.1 lists them: newest first, each naming its model and creation time.
    hs.listed = [{"id": "srv-refresh-1", "task_type": "refresh_mental_model",
                  "status": "processing", "mental_model_id": "olo-owner-responses",
                  "created_at": "2026-12-11T12:00:01Z"}]
    _listing(hs)
    run_projection_stage(conn, SOURCE, cfg, clock(12, 11))
    ids = {r[0] for r in conn.execute("SELECT operation_id FROM hindsight_operations"
                                      " WHERE kind='mental_model'")}
    assert lost not in ids and "srv-refresh-1" in ids


def _listing(hs) -> None:
    hs.list_operations = lambda limit=10, status=None, bank_id=None, offset=0, task_type=None: {
        "operations": [o for o in hs.listed if status in (None, o["status"])
                       and task_type in (None, o["task_type"])][offset:offset + limit],
        "total": len(hs.listed)}


def test_f6_a_lost_reply_is_adopted_even_when_its_operation_already_finished(conn,
                                                                             tmp_path) -> None:
    """A request whose reply was lost is matched to the server operation for the same model
    that it did not list before — never another model's, never an older one — even when that
    operation completed before the next poll; it then settles completed, not lost."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    real_create = hs.create_mental_model

    def create(model, bank_id=None):
        if model["id"] == "olo-owner-responses":
            real_create(model, bank_id=bank_id)
            raise HindsightError("connection reset")        # reply lost
        return real_create(model, bank_id=bank_id)
    hs.create_mental_model = create
    old = {"id": "srv-old", "task_type": "refresh_mental_model", "status": "completed",
           "mental_model_id": "olo-owner-responses", "created_at": "2026-12-11T11:00:00Z"}
    hs.listed = [old]
    _listing(hs)
    cfg = business_cfg(hs, tmp_path)
    run_projection_stage(conn, SOURCE, cfg, clock(12))
    [lost] = [r[0] for r in conn.execute("SELECT operation_id FROM hindsight_operations"
                                         " WHERE operation_id LIKE 'intent:%'")]
    hs.ops.update({"srv-other": "completed", "srv-old": "completed", "srv-mine": "completed"})
    hs.listed = [
        {"id": "srv-other", "task_type": "refresh_mental_model", "status": "completed",
         "mental_model_id": "olo-business-operations", "created_at": "2026-12-11T12:00:03Z"},
        {"id": "srv-mine", "task_type": "refresh_mental_model", "status": "completed",
         "mental_model_id": "olo-owner-responses", "created_at": "2026-12-11T12:00:02Z"}, old]
    run_projection_stage(conn, SOURCE, cfg, clock(12, 11))
    rows = dict(conn.execute("SELECT operation_id, status FROM hindsight_operations"
                             " WHERE kind='mental_model'").fetchall())
    assert lost not in rows and rows.get("srv-mine") == "completed"
    assert "srv-other" not in rows and "srv-old" not in rows


def test_f6_an_in_flight_refresh_is_never_doubled_and_never_cancelled(conn, tmp_path) -> None:
    """A refresh owed after a deletion is requested once while it runs; past its timeout it is
    reported overdue, not cancelled (Hindsight ends a stalled refresh itself: §5 Unsettled
    operations, X2 ruling A2), and none is requested beside it until it has ended."""
    from tests.olo.test_x2_async_operations import at
    _f6_refresh_overdue(conn, tmp_path, at)


def _f6_refresh_overdue(conn, tmp_path, at) -> None:
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    cfg = business_cfg(hs, tmp_path, operation_timeout_minutes=30)
    run_projection_stage(conn, SOURCE, cfg, clock(12))
    owner_fact(conn, "hours", "We open at nine.", retract=True,
               stated_at="2026-12-11T12:10:00+00:00")
    hs.refresh_status = "processing"
    run_projection_stage(conn, SOURCE, cfg, clock(13))
    first = len(hs.refreshes)
    assert first == 2 and conn.execute(
        "SELECT COUNT(*) FROM hindsight_operations WHERE kind='mental_model'"
        " AND status='submitted'").fetchone()[0] == 2
    again = run_projection_stage(conn, SOURCE, cfg,
                                 lambda: datetime(2026, 12, 11, 13, 10, tzinfo=UTC))
    assert len(hs.refreshes) == first and again["mental_models_refresh"] == "requested"
    later = run_projection_stage(conn, SOURCE, cfg, clock(15))
    assert later["operations_overdue"] == 2 and later["mental_model_cancelled"] == 0
    assert not [op for op in hs.cancelled if op.startswith("refresh-")]
    assert len(hs.refreshes) == first                      # it may still write: none beside it
    for op in [o for o in hs.ops if o.startswith("refresh-")]:
        hs.ops[op] = "failed"                              # Hindsight ended it
    run_projection_stage(conn, SOURCE, cfg, lambda: at(200))
    assert len(hs.refreshes) == first + 2                  # requested again once it has ended



def test_f6_a_refresh_whose_reply_was_lost_settles_what_is_owed(conn, tmp_path) -> None:
    """A refresh request whose reply was lost was made: once its operation is adopted and has
    completed, the owed refresh is settled — the models are not refreshed a second time."""
    owner_fact(conn, "hours", "We open at nine.")
    hs = TwoBanks()
    cfg = business_cfg(hs, tmp_path)
    run_projection_stage(conn, SOURCE, cfg, clock(12))
    owner_fact(conn, "hours", "We open at nine.", retract=True,
               stated_at="2026-12-11T12:10:00+00:00")
    real = hs.refresh_mental_model
    hs.refreshed_at = "2026-12-11T13:01:00Z"

    def lost(model_id, bank_id=None):
        real(model_id, bank_id=bank_id)
        raise HindsightError("connection reset")            # sent; reply lost
    hs.refresh_mental_model = lost
    run_projection_stage(conn, SOURCE, cfg, clock(13))
    hs.refresh_mental_model = real
    assert len(hs.refreshes) == 2
    hs.listed = [{"id": f"refresh-{m}-{n}", "task_type": "refresh_mental_model",
                  "status": "completed", "mental_model_id": m,
                  "created_at": "2026-12-11T13:00:01Z"}
                 for n, (_, m) in enumerate(hs.refreshes, 1)]
    _listing(hs)
    seen = [run_projection_stage(conn, SOURCE, cfg, lambda m=minute: datetime(
        2026, 12, 11, 13, m, tzinfo=UTC)).get("mental_models_refresh") for minute in (5, 10)]
    assert seen == ["done", None]
    assert len(hs.refreshes) == 2
    assert conn.execute("SELECT COUNT(*) FROM hindsight_refresh_due").fetchone()[0] == 0

def test_d3_cancellation_follows_every_page() -> None:
    """The extra repro inverted: every pending operation is cancelled once, across pages."""
    from olo.hindsight.client import HindsightClient, HindsightConfig
    client = HindsightClient(HindsightConfig(host="127.0.0.1", port=9))
    ops = [{"id": f"op-{i}", "status": "pending"} for i in range(5)]
    cancelled: list[str] = []

    def listing(limit=10, status=None, bank_id=None, offset=0, task_type=None):
        rows = [o for o in ops if o["status"] == status and o["id"] not in cancelled]
        return {"total": len(rows), "operations": rows[offset:offset + limit]}
    client.list_operations = listing
    client.cancel_operation = lambda op, bank_id=None: cancelled.append(op) or {}
    client.cancel_bank_pending_operations(CP, page_size=2)
    assert sorted(cancelled) == [f"op-{i}" for i in range(5)]
    assert len(cancelled) == 5
    from olo.hindsight.client import iter_operations
    assert [o["id"] for o in iter_operations(client, status="pending", bank_id=CP,
                                             page_size=2)] == []


# ── F2/F5: ownership, ordering, ended markers; D4 ────────────────────────────

def _reassign(conn, rid, contact, n, hour, notes=""):
    return reassign(conn, rid, contact, source_doc_id=f"{EVENT}@{n}#cp",
                    source_kind="calendar.event.changed",
                    occurred_at=f"2026-12-{hour:02d}T10:00:00+00:00", recorded_at=NOW,
                    notes=notes)


def _rev(contact, n, day, change="rescheduled", slot="2027-01-25", notes=""):
    return ProviderRevision(provider_key=EVENT, contact_id=contact, change=change,
                            source_doc_id=f"{EVENT}@{n}", source_kind="calendar.event.changed",
                            occurred_at=f"2026-12-{day:02d}T10:00:00+00:00", slot_date=slot,
                            organizer="business", notes=notes)


def test_f2_nothing_reachable_from_the_earlier_timeline_names_the_incoming_side(conn) -> None:
    """REPRO 2 inverted: follow every handle (and its original) of Alice's timeline through
    the counterparty-scoped reader: none names Bob, his signal or later state."""
    rid = schedule(conn)
    _reassign(conn, rid, BOB, 3, 9, notes="sig:gmail_biz:m-b2")
    record(conn, _rev(BOB, 4, 10), recorded_at=NOW)
    conn.commit()
    opened = []
    for entry in timeline.timeline(conn, ALICE):
        for handle in (entry.handle, entry.original):
            opened.append(timeline.read_scoped(conn, ALICE, handle))
    text = json.dumps(opened, default=str)
    assert BOB not in text and "m-b2" not in text and "2027-01-25" not in text
    ended = timeline.read_scoped(conn, ALICE, f"ledger:{rid}:v3:ended")
    assert ended["original"] == f"ledger:{rid}:v3:ended"
    assert set(ended["record"]) == {"record_id", "provider_key", "version", "occurred_at",
                                    "association"}
    with pytest.raises(timeline.UnknownHandle):
        timeline.read_scoped(conn, ALICE, f"ledger:{rid}:v3")
    with pytest.raises(timeline.UnknownHandle):
        timeline.read_scoped(conn, ALICE, "sig:gmail_biz:m-b2")
    # The worker keeps full traceability through the privileged reader.
    assert timeline.read_handle(conn, f"ledger:{rid}:v3")["original"] == "sig:gmail_biz:m-b2"


def test_f2_the_ended_marker_document_carries_nothing_of_the_incoming_side(conn) -> None:
    from olo.projection import _ledger_documents
    rid = schedule(conn)
    _reassign(conn, rid, BOB, 3, 9, notes="sig:gmail_biz:m-b2")
    conn.commit()
    docs = {d["document_id"]: d for d in _ledger_documents(conn)}
    ended = docs[f"ledger:{rid}:v3:ended"]
    assert BOB not in json.dumps(ended) and "m-b2" not in json.dumps(ended)
    assert not ended["metadata"].get("supporting_documents")
    assert f"ent:{ALICE}" in ended["tags"]
    assert f"ent:{BOB}" in docs[f"ledger:{rid}:v3"]["tags"]
    assert not any(d.endswith(":assigned") for d in docs)


def test_f5_late_revisions_around_several_reassignments(conn) -> None:
    """A late older revision is recorded under its own counterparty, never reassigns and never
    becomes current; current state is the holder's own applied versions only."""
    rid = schedule(conn)                                   # Alice v1 (5th), v2 (6th)
    _reassign(conn, rid, BOB, 3, 8)                        # Bob from the 8th
    record(conn, _rev(BOB, 4, 9, slot="2027-02-01"), recorded_at=NOW)
    late_alice = record(conn, _rev(ALICE, 5, 7, slot="2027-03-03"), recorded_at=NOW)
    assert late_alice.version == 5
    _reassign(conn, rid, CAROL, 6, 10)                     # Carol from the 10th, no state yet
    late_bob = record(conn, _rev(BOB, 7, 9, slot="2027-04-04"), recorded_at=NOW)
    conn.commit()
    from olo.ledger import counterparty
    assert counterparty(conn, rid) == CAROL
    state = get_current_state(conn, rid)                   # reassignment without state
    assert state["contact_id"] == CAROL and state["change"] is None
    assert state["slot_date"] is None
    record(conn, _rev(CAROL, 8, 11, slot="2027-05-05"), recorded_at=NOW)
    conn.commit()
    assert get_current_state(conn, rid)["slot_date"] == "2027-05-05"
    rows = conn.execute("SELECT version, contact_id FROM provider_record_versions"
                        " WHERE record_id=? ORDER BY version", (rid,)).fetchall()
    assert dict(rows)[late_alice.version] == ALICE and dict(rows)[late_bob.version] == BOB
    # A late reassignment is refused.
    refused = _reassign(conn, rid, ALICE, 9, 6)
    assert refused.outcome.value == "invalid"
    assert counterparty(conn, rid) == CAROL


def test_f5_equal_timestamps_apply_in_version_order(conn) -> None:
    rid = schedule(conn)
    record(conn, _rev(ALICE, 3, 6, slot="2027-06-06"), recorded_at=NOW)   # same time as v2
    conn.commit()
    assert get_current_state(conn, rid)["slot_date"] == "2027-06-06"


def test_f5_an_unassigned_record_has_no_ended_marker(conn) -> None:
    from olo.projection import ledger_document_owners
    first = record(conn, _rev("", 1, 5, change="scheduled"), recorded_at=NOW)
    _reassign(conn, first.record_id, ALICE, 2, 6)
    conn.commit()
    owners = ledger_document_owners(conn)
    assert "" not in owners.values()
    assert not any(d.endswith(":ended") for d in owners)


def test_d4_a_refused_state_rolls_the_calendar_reassignment_back(tmp_path,
                                                                 monkeypatch) -> None:
    """A Calendar revision that changes the counterparty and whose state the ledger refuses
    leaves the record exactly as it was: no change of counterparty without its state."""
    from olo import calendar_commitments as cc
    from olo.ledger import ApplyResult, OutcomeKind
    from tests.olo.test_calendar_commitments import CAROL as GUEST, calendar, event
    with calendar(tmp_path) as cal:
        cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
        cal.run()
        cid = cal.record("e1")
        before = cal.query("SELECT contact_id FROM provider_records WHERE id=?", (cid,))
        versions = cal.query("SELECT COUNT(*) FROM provider_record_versions")
        monkeypatch.setattr(cc, "record", lambda *a, **k: ApplyResult(
            outcome=OutcomeKind.INVALID, record_id=cid, version=None, message="refused"))
        cal.put(event("e1", "2027-01-18", updated="2026-11-21T10:00:00.000Z",
                      guests=((GUEST, "accepted"),)))
        cal.run()
        assert cal.query("SELECT contact_id FROM provider_records WHERE id=?", (cid,)) == before
        assert cal.query("SELECT COUNT(*) FROM provider_record_versions") == versions


# ── F3: authoritative business recall ────────────────────────────────────────

def test_f3_held_documents_and_ghost_profiles_are_refused(conn, tmp_path) -> None:
    """REPRO 3 inverted: a fact held by the gate, a derived item citing it, and a profile that
    does not exist are refused, even with valid-looking tags and a failed server deletion."""
    hs = TwoBanks()
    cfg = business_cfg(hs, tmp_path)
    owner_fact(conn, "hours", "We open at nine.")
    run_projection_stage(conn, SOURCE, cfg, clock(12))
    owner_fact(conn, "hours", "Alice Archer gets 8am opening.",
               stated_at="2026-12-11T13:00:00+00:00")
    hs.delete_document = lambda doc, bank_id=None: (_ for _ in ()).throw(
        HindsightAPIError("unavailable", status_code=503))
    counts = run_projection_stage(conn, SOURCE, cfg, clock(13))
    assert counts["retire_failed"] >= 1
    tag = [BUSINESS_SCOPE_TAG]
    client = Recaller([item("fact:hours", tag, text="stale"),
                       observation("obs-hours", tag, "fh"),
                       item("profile:business", tag, text="ghost")],
                      {"fh": {"document_id": "fact:hours"}})
    got = recall_business(conn, client, BIZ, "hours?")
    assert got.items == [] and got.dropped == 3
    # Recovery after the owner corrects it.
    owner_fact(conn, "hours", "We open at eight.", stated_at="2026-12-11T14:00:00+00:00")
    del hs.delete_document
    run_projection_stage(conn, SOURCE, cfg, clock(14))
    got = recall_business(conn, client, BIZ, "hours?", enforced_config=cfg.enforced_config)
    assert [i.document_id for i in got.items] == ["fact:hours", None]
    # Without the executor's configuration, config:enforced's current rendering is unknown, so
    # the bank's learned memory is withheld (§5 Derived invalidation); the fact still passes.
    got = recall_business(conn, client, BIZ, "hours?")
    assert [i.document_id for i in got.items] == ["fact:hours"]


def test_f3_a_stale_server_copy_and_another_configuration_are_refused(conn, tmp_path) -> None:
    hs = TwoBanks()
    cfg = business_cfg(hs, tmp_path)
    owner_fact(conn, "hours", "We open at nine.")
    run_projection_stage(conn, SOURCE, cfg, clock(12))
    owner_fact(conn, "hours", "We open at ten.", stated_at="2026-12-11T13:00:00+00:00")
    tag = [BUSINESS_SCOPE_TAG]
    client = Recaller([item("fact:hours", tag), item("config:enforced", tag)])
    got = recall_business(conn, client, BIZ, "q", enforced_config=cfg.enforced_config)
    assert "fact:hours" not in [i.document_id for i in got.items]    # not the confirmed copy
    other = tmp_path / "other"
    other.mkdir()
    got = recall_business(conn, client, BIZ, "q",
                          enforced_config=executor_config(other, zone="Europe/London"))
    assert "config:enforced" not in [i.document_id for i in got.items]


# ── F4: the business bank's gate ─────────────────────────────────────────────

def test_f4_handles_phones_and_prose(conn) -> None:
    """REPRO 5 inverted."""
    conn.execute("INSERT INTO contact_identifiers (identifier_type, identifier_value,"
                 " contact_id, source, verified_at) VALUES ('phone', '+15551234567', ?,"
                 " 'test', ?)", (ALICE, NOW))
    conn.commit()
    owner_fact(conn, "refund-policy", "Expected outcome: full refund within 14 days.")
    owner_fact(conn, "bookkeeping", "Accounting ledger: closed every Friday.")
    owner_fact(conn, "shipping-bc", "Shipping to BC: Mondays only.")
    owner_fact(conn, "vip-99", "Special 30% discount.", scope=ALICE)
    owner_fact(conn, "pointer", "For special pricing see fact:vip-99:v1.")
    owner_fact(conn, "sig-pointer", "See sig:gmail_biz:m-a1 for the request.")
    owner_fact(conn, "en-dash-phone", "Call 555–123–4567 for delivery.")
    owner_fact(conn, "slash-phone", "Call 555/123/4567 for delivery.")
    owner_fact(conn, "dates", "Closed 2026/12/24 through 2026-12-26.")
    chosen = documents.business_bank(conn)
    admitted = {i["document_id"] for i in chosen.items}
    held = {h.document_id for h in chosen.held}
    assert {"fact:refund-policy", "fact:bookkeeping", "fact:shipping-bc", "fact:dates"} <= admitted
    assert {"fact:pointer", "fact:sig-pointer", "fact:en-dash-phone",
            "fact:slash-phone"} <= held


def test_f4_only_the_exact_profile_name_is_exempt(conn) -> None:
    from olo.memory.vault import state_profile
    conn.execute("INSERT INTO organizations (id, name, source, created_at, updated_at)"
                 " VALUES ('org_gamma', 'Gamma Studio', 'test', ?, ?)", (NOW, NOW))
    conn.execute("INSERT INTO contacts (id, organization_id, display_name, source, created_at,"
                 " updated_at) VALUES ('cid_emp1', 'org_gamma', 'Sam Staff', 'test', ?, ?)",
                 (NOW, NOW))
    conn.commit()
    owner_fact(conn, "brand", "Gamma Studio answers within a day.")
    assert "fact:brand" in {h.document_id for h in documents.business_bank(conn).held}
    state_profile(conn, name="Gamma Studio", time_zone="America/New_York", author=OWNER,
                  approver=OWNER, approval="entered", source_handle="owner:p1", stated_at=NOW,
                  recorded_at=NOW)
    owner_fact(conn, "staff", "Sam Staff opens on Mondays.")
    chosen = documents.business_bank(conn)
    admitted = {i["document_id"] for i in chosen.items}
    held = {h.document_id for h in chosen.held}
    assert {"profile:business", "fact:brand"} <= admitted
    assert "fact:staff" in held


def test_f4_only_configuration_failures_are_reported_as_configuration(conn, tmp_path,
                                                                     monkeypatch) -> None:
    """A document that cannot be rendered is held on its own, never reported as an unreadable
    configuration that refuses the whole bank; an unreadable configuration still refuses it."""
    from olo.memory import outcomes
    owner_fact(conn, "hours", "We open at nine.")
    seed_outcome(conn)
    with pytest.raises(documents.BusinessBankRefused):
        documents.business_bank(conn, enforced_config=tmp_path / "missing.json")

    def broken(*a, **k):
        raise ValueError("this outcome cannot be stated")
    monkeypatch.setattr(outcomes, "business_statement", broken)
    chosen = documents.business_bank(conn, enforced_config=executor_config(tmp_path))
    assert {"fact:hours", "config:enforced"} <= {i["document_id"] for i in chosen.items}
    assert [h.document_id.startswith("bizoutcome:") for h in chosen.held] == [True]


# ── F7: reconciliation and recovery ──────────────────────────────────────────

def _bare(tmp_path) -> sqlite3.Connection:
    from olo.adapters.contacts import migrate_contacts
    from olo.ledger import migrate as migrate_ledger
    from olo.memory.schema import migrate as migrate_memory
    from olo.memory.vault import bind_owner
    from olo.store import migrate
    c = connect(tmp_path / "olo.db")
    migrate(c)
    migrate_contacts(c)
    migrate_ledger(c)
    migrate_memory(c)
    bind_owner(c, OWNER, verified_via="test", now=NOW)
    c.execute("INSERT INTO contacts (id, display_name, source, created_at, updated_at)"
              " VALUES (?, 'Alice Archer', 'test', ?, ?)", (ALICE, NOW, NOW))
    c.commit()
    return c


def test_f7_empty_signals_still_recover_owner_facts(tmp_path) -> None:
    """REPRO 7a inverted."""
    from olo.hindsight_reconcile import mark_bank_lost, reconcile_bank
    c = _bare(tmp_path)
    owner_fact(c, "alice-note", "Alice prefers email.", scope=ALICE)
    hs = TwoBanks()
    cfg = ProjectionConfig(client=hs, bank_id=CP, usage_guard=Guard(), await_commitment=False)
    run_projection_stage(c, "gmail_biz", cfg, clock())
    hs.retained[CP] = []
    assert mark_bank_lost(c, CP, NOW, "bank_recreated") >= 1
    rep = reconcile_bank(c, hs, CP, NOW, trigger="operator")
    assert "fact:alice-note" not in rep.retired
    run_projection_stage(c, "gmail_biz", cfg, clock(13))
    assert "fact:alice-note" in hs.docs(CP)
    c.close()


def test_f7_a_rogue_document_contaminates_and_is_queued(conn, tmp_path) -> None:
    """REPRO 7b inverted: any unexpected business-bank document, whatever its prefix."""
    from olo.health import _business_bank_conditions
    from olo.hindsight_reconcile import reconcile_bank
    hs = TwoBanks()
    cfg = business_cfg(hs, tmp_path)
    owner_fact(conn, "hours", "Open 9-5.")
    run_projection_stage(conn, SOURCE, cfg, clock())
    hs.retained[BIZ].append({"document_id": "sig:gmail_biz:m-a1", "content": "private",
                             "tags": [BUSINESS_SCOPE_TAG]})
    rep = reconcile_bank(conn, hs, BIZ, NOW, trigger="operator",
                         enforced_config=cfg.enforced_config)
    assert rep.orphaned == ["sig:gmail_biz:m-a1"] and rep.status == "contaminated"
    assert any(c.severity == "degraded" for c in _business_bank_conditions(conn))
    # Interrupted retirement: the delete fails, the bank stays contaminated; then it clears.
    real = hs.delete_document
    hs.delete_document = lambda d, bank_id=None: (_ for _ in ()).throw(
        HindsightAPIError("unavailable", status_code=503))
    counts = run_projection_stage(conn, SOURCE, cfg, clock(13))
    assert counts["retire_pending"] == 1
    hs.delete_document = real
    counts = run_projection_stage(conn, SOURCE, cfg, clock(14))
    assert counts["retire_pending"] == 0 and "sig:gmail_biz:m-a1" not in hs.docs(BIZ)
    assert reconcile_bank(conn, hs, BIZ, NOW, trigger="operator",
                          enforced_config=cfg.enforced_config).status == "ok"


def test_f7_reconcile_refuses_without_the_authoritative_configuration(conn, tmp_path) -> None:
    """REPRO 7c inverted, plus configuration drift and a missing record."""
    from olo.hindsight_reconcile import (
        ReconcileRefused,
        authoritative_enforced_config,
        reconcile_bank,
    )
    hs = TwoBanks()
    owner_fact(conn, "hours", "Open 9-5.")
    with pytest.raises(ReconcileRefused):
        authoritative_enforced_config(conn)                          # nothing recorded yet
    run_business(conn, SOURCE, both_cfg(hs, tmp_path), clock(), owner="r")
    recorded = authoritative_enforced_config(conn)
    assert recorded == executor_config(tmp_path).resolve()
    hs.retained[BIZ] = [d for d in hs.retained[BIZ] if d["document_id"] != "config:enforced"]
    with pytest.raises(ReconcileRefused):
        reconcile_bank(conn, hs, BIZ, NOW, trigger="operator", enforced_config=None)
    other = tmp_path / "drift"
    other.mkdir()
    with pytest.raises(ReconcileRefused):
        authoritative_enforced_config(conn, executor_config(other))
    rep = reconcile_bank(conn, hs, BIZ, NOW, trigger="operator", enforced_config=recorded)
    assert "config:enforced" in rep.missing and "config:enforced" not in rep.retired


# ── F8: canonical signal identity ────────────────────────────────────────────

def test_f8_two_sources_sharing_an_external_id_stay_apart(conn) -> None:
    """REPRO 6 inverted."""
    add_signal(conn, "src_a", "dup-1", "sent", "ALICE SENT TEXT", ALICE)
    add_signal(conn, "src_b", "dup-1", "received", "BOB COUNTERPARTY TEXT", BOB)
    bob = [e.handle for e in timeline.timeline(conn, BOB) if e.handle.endswith(":dup-1")]
    assert bob == ["sig:src_b:dup-1"]
    opened = timeline.read_handle(conn, "sig:src_b:dup-1")
    assert opened["record"]["source"] == "src_b" and "BOB" in opened["content"]
    with pytest.raises(timeline.UnknownHandle):
        timeline.read_scoped(conn, BOB, "sig:src_a:dup-1")
    with pytest.raises(VaultRefused):
        owner_fact(conn, "collided", "x", source="sig:src_b:dup-1")      # counterparty's
    with pytest.raises(VaultRefused):
        owner_fact(conn, "bare", "x", source="sig:dup-1")                # no source
    from olo.projection import desired_all
    ids = [d["document_id"] for d in desired_all(conn, "counterparty", await_commitment=False)]
    assert {"sig:src_a:dup-1", "sig:src_b:dup-1"} <= set(ids)


def test_f8_migration_rewrites_marks_is_idempotent_and_rolls_back(conn) -> None:
    from olo.memory.signal_migration import migrate_signal_references, unresolved_references
    add_signal(conn, "src_a", "dup-1", "sent", "A", ALICE)
    add_signal(conn, "src_b", "dup-1", "received", "B", BOB)
    owner_fact(conn, "unique", "x", source="sig:gmail_biz:m-a2")
    owner_fact(conn, "ambiguous", "y", source="sig:gmail_biz:m-a2")
    owner_fact(conn, "missing", "z", source="sig:gmail_biz:m-a2")
    for fid, legacy in (("unique", "sig:m-a2"), ("ambiguous", "sig:dup-1"),
                        ("missing", "sig:nope")):
        conn.execute("UPDATE owner_fact_versions SET source_handle=? WHERE fact_id=?",
                     (legacy, fid))
    conn.commit()
    before = conn.execute("SELECT fact_id, statement FROM owner_fact_versions ORDER BY id"
                          ).fetchall()

    def boom(point):
        raise RuntimeError(point)
    with pytest.raises(RuntimeError):
        migrate_signal_references(conn, _fault=boom)
    assert conn.execute("SELECT source_handle FROM owner_fact_versions WHERE fact_id='unique'"
                        ).fetchone()[0] == "sig:m-a2"
    report = migrate_signal_references(conn)
    conn.commit()
    got = dict(conn.execute("SELECT fact_id, source_handle FROM owner_fact_versions"))
    assert got["unique"] == "sig:gmail_biz:m-a2"
    assert got["ambiguous"] == "legacy:sig:dup-1" and got["missing"] == "legacy:sig:nope"
    assert report["rewritten"] == 1 and report["unresolved"] == 2
    assert unresolved_references(conn) == {"owner_fact_versions.source_handle": 2}
    assert migrate_signal_references(conn) == {"rewritten": 0, "unresolved": 0, "columns": {}}
    assert conn.execute("SELECT fact_id, statement FROM owner_fact_versions ORDER BY id"
                        ).fetchall() == before
    # A legacy reference authorises nothing: the fact is held from the business bank.
    held = {h.document_id for h in documents.business_bank(conn).held}
    assert {"fact:ambiguous", "fact:missing"} <= held
    from olo.health import _operator_items
    assert _operator_items(conn)["signal_references_unresolved"] == 2


# ── D1, D2, D5 ───────────────────────────────────────────────────────────────

def test_d1_vault_validation(conn) -> None:
    """REPRO 8a–8c inverted."""
    with pytest.raises(VaultRefused):
        owner_fact(conn, "empty-owner-ref", "Open Mondays.", source="owner:")
    owner_fact(conn, "alice-only", "Alice gets 10% off.", scope=ALICE)
    with pytest.raises(VaultRefused):
        owner_fact(conn, "alice-only", "x", scope=BOB, retract=True,
                   stated_at="2026-12-11T10:00:00+00:00")
    assert not [e for e in timeline.timeline(conn, BOB) if e.kind == "owner_fact"]
    with pytest.raises((VaultRefused, ValueError)):
        state_fact(conn, "bad-rec", "Test.", author=OWNER, approver=OWNER, approval="ok",
                   source_handle="owner:1", stated_at=NOW, recorded_at="not-a-timestamp")
    from olo.memory.business_commitments import record_commitment
    with pytest.raises(Exception, match="(?i)timestamp|instant|recorded"):
        record_commitment(conn, "bc-bad", contact_id=ALICE, promise="Call back",
                          status="open", source_handle="sig:gmail_biz:m-a2",
                          derived_by="test", recorded_at="not-a-timestamp")


def test_d1_concurrent_statements_get_distinct_versions(conn, tmp_path) -> None:
    errors: list[BaseException] = []

    def state(i):
        c = connect(tmp_path / "olo.db")
        try:
            owner_fact(c, "busy", f"Statement {i}.",
                       stated_at=f"2026-12-10T09:{i:02d}:00+00:00")
        except BaseException as exc:            # collected and asserted below
            errors.append(exc)
        finally:
            c.close()
    threads = [threading.Thread(target=state, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert errors == []
    versions = [r[0] for r in conn.execute(
        "SELECT version FROM owner_fact_versions WHERE fact_id='busy' ORDER BY version")]
    assert versions == [1, 2, 3, 4, 5, 6]


def test_d2_exhausted_retries_are_counted_per_bank_and_document(conn) -> None:
    """REPRO 8d inverted: two failures in one bank and one in the other are not three."""
    from olo.health import PROJECTION_DEGRADED, _nonzero, _operator_items
    for i, bank in enumerate([BIZ, BIZ, CP], 1):
        op = f"op-{i}"
        conn.execute("INSERT INTO hindsight_operations (operation_id, bank_id, source,"
                     " submitted_at, doc_count, prose_count, status, settled_at)"
                     " VALUES (?, ?, 'gmail_biz', ?, 1, 1, 'failed', ?)", (op, bank, NOW, NOW))
        conn.execute("INSERT INTO hindsight_operation_docs VALUES (?, 'fact:shared')", (op,))
        conn.execute("INSERT OR REPLACE INTO hindsight_projection (signal_id, bank_id,"
                     " content_sha256, operation_id, status) VALUES ('fact:shared', ?, 'x', ?,"
                     " 'failed')", (bank, op))
    conn.commit()
    assert _operator_items(conn)["projection_retries_exhausted"] == 0
    assert _nonzero({"business_bank": {"mental_models_unavailable": 2,
                                       "mental_models_refresh_capped": 1}},
                    PROJECTION_DEGRADED) == {"business_bank.mental_models_unavailable": 2,
                                             "business_bank.mental_models_refresh_capped": 1}


def test_d5_a_migrated_business_ref_is_not_null_unique(tmp_path) -> None:
    """An outcome_records table from before X1 (no business_ref) migrates to the shape a fresh
    database has: business_ref NOT NULL and UNIQUE, every row kept and given one."""
    import re
    from olo.memory.schema import migrate as migrate_memory
    c = build(tmp_path)
    seed_outcome(c)
    sql = c.execute("SELECT sql FROM sqlite_master WHERE name='outcome_records'").fetchone()[0]
    pre_x1 = re.sub(r",\s*business_ref[^\n]*", "", sql)
    assert "business_ref" not in pre_x1
    cols = [r[1] for r in c.execute("PRAGMA table_info(outcome_records)") if r[1] != "business_ref"]
    for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='index'"
                             " AND tbl_name='outcome_records' AND sql IS NOT NULL").fetchall():
        c.execute(f"DROP INDEX {name}")
    c.execute("ALTER TABLE outcome_records RENAME TO outcome_records_x")
    c.execute(pre_x1)
    c.execute(f"INSERT INTO outcome_records ({', '.join(cols)}) SELECT {', '.join(cols)}"
              " FROM outcome_records_x")
    c.execute("DROP TABLE outcome_records_x")
    c.commit()
    migrate_memory(c)
    info = {r[1]: r[3] for r in c.execute("PRAGMA table_info(outcome_records)")}
    assert info["business_ref"] == 1
    [(ref,)] = c.execute("SELECT business_ref FROM outcome_records").fetchall()
    assert ref and len(ref) == 32
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO outcome_records (id, contact_id, action_type, facets, proposal,"
                  " decision, result, source_handle, decided_at, recorded_at, business_ref)"
                  " SELECT 'o2', contact_id, action_type, facets, proposal, decision, result,"
                  " source_handle, decided_at, recorded_at, business_ref FROM outcome_records")
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO outcome_records (id, contact_id, action_type, facets, proposal,"
                  " decision, result, source_handle, decided_at, recorded_at)"
                  " SELECT 'o3', contact_id, action_type, facets, proposal, decision, result,"
                  " source_handle, decided_at, recorded_at FROM outcome_records")
    c.close()


# ── Verification follow-ups: Calendar late revisions; fencing bound ──────────

def test_calendar_records_a_late_revision_under_its_own_counterparty(tmp_path) -> None:
    """A Calendar revision older than one already applied is recorded under the counterparty
    it names, as history (Fable's decision 2): it never reassigns the record, never becomes
    its current state, and reaches only its own counterparty's timeline."""
    from tests.olo.test_calendar_commitments import CAROL, calendar, event
    from tests.olo.test_counterparty_records import contact_of, holders, ledger_docs
    with calendar(tmp_path) as cal:
        cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
        cal.run()
        cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                      guests=((CAROL, "accepted"),)))
        cal.run()
        cid = cal.record("e1")
        alice, carol = contact_of(cal, "alice@customer.example"), contact_of(cal, CAROL)
        # Alice's reschedule, made between the two, delivered after the change to Carol.
        cal.put(event("e1", "2027-01-16", updated="2026-11-20T18:00:00.000Z"))
        cal.run()
        assert holders(cal, cid) == [("scheduled", alice), ("counterparty_changed", carol),
                                     ("scheduled", carol), ("rescheduled", alice)]
        state = cal.state(cid)
        assert (state["contact_id"], state["scheduled_date"]) == (carol, "2027-01-15")
        late = ledger_docs(cal, cid)[f"ledger:{cid}:v4"]
        assert late["tags"][0] == f"ent:{alice}"
        assert "CURRENT" not in late["content"]
        # Redelivered, it changes nothing.
        cal.put(event("e1", "2027-01-16", updated="2026-11-20T18:00:00.000Z"))
        cal.run()
        assert len(holders(cal, cid)) == 4


def test_calendar_late_revision_is_judged_against_its_counterpartys_own_history(
        tmp_path) -> None:
    """A late revision's change is read against what its own counterparty held at that time,
    so one that only repeats that state records nothing."""
    from tests.olo.test_calendar_commitments import calendar, event
    from tests.olo.test_counterparty_records import holders
    with calendar(tmp_path) as cal:
        cal.put(event("e1", "2027-01-15", updated="2026-11-20T10:00:00.000Z"))
        cal.run()
        cal.put(event("e1", "2027-01-20", updated="2026-11-22T10:00:00.000Z"))
        cal.run()
        cal.put(event("e1", "2027-01-15", updated="2026-11-21T10:00:00.000Z",
                      summary="Site visit (notes edited)"))
        cal.run()
        cid = cal.record("e1")
        assert [c for c, _ in holders(cal, cid)] == ["scheduled", "rescheduled"]
        assert cal.state(cid)["scheduled_date"] == "2027-01-20"


def test_fencing_refuses_a_request_bound_not_shorter_than_the_lease(conn) -> None:
    """A fenced holder can overlap a successor only if one Hindsight request outlives the
    lease it renewed; a client whose worst-case request time is not shorter than the lease's
    time to live is refused."""
    from olo.hindsight.client import HindsightClient, HindsightConfig
    from olo.hindsight.lease import FencedClient, projection_lease
    slow = HindsightClient(HindsightConfig(host="127.0.0.1", port=1, api_key="k",
                                           timeout_s=1200.0))
    with projection_lease(conn, "t", ttl=900) as lease:
        with pytest.raises(ValueError, match="lease"):
            FencedClient(slow, lease)
        fine = HindsightClient(HindsightConfig(host="127.0.0.1", port=1, api_key="k"))
        assert FencedClient(fine, lease).request_bound_s < 900
