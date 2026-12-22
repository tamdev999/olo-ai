"""Which restart settles a Hindsight operation that may still write: the order of Olo's own records
and the process behind each answer, never a time (Fable, A37 to A43; cases 195 to 216;
olo.hindsight.lifecycle).

Olo's supervisor and its stage run unchanged.  The server is the double of
tests/olo/test_x2_async_operations.py, whose worker writes when it runs; a sleeping process stands
in for Hindsight where the test says who answered, and a real process on a real port where the
operating system does.  No host is restarted: the boot identity is what the test sets."""
from __future__ import annotations

import http.server
import re
import socket
import subprocess
import sys
import threading
import types
from datetime import timedelta

import psutil
import pytest

from hermes_cli.process_identity import worker_birth
from olo.activation import ActivationError
from olo.hindsight import lifecycle
from olo.hindsight.client import HindsightAPIError
from olo.hindsight.lifecycle import ADOPTED, BEGUN, CONFIRMED, History, Stamp
from olo.hindsight_service import (IDENTIFIED, OTHER, UNKNOWN, Probe, answering, probe, start,
                                   stop, supervise_once)
from olo.hindsight_unsettled import (OPEN, conditions, open_retirements, unsettled_operations,
                                     unsettled_retains)
from olo.store import connect, migrate
from tests.olo.memory.world import owner_fact
from tests.olo.test_hindsight_service import _install, holds_the_port
from tests.olo.test_x1_remediation import BIZ, CP, both_cfg, run_business
from tests.olo.test_x2_async_operations import Async, StandIn, at, iso
from tests.olo.test_x2_derived_invalidation import prose
from tests.olo.test_x2_participants import SOURCE
from tests.olo.test_x2_replacement import CHANGES, Delta, item, stage, status
from tests.waiting import wait_until

pytestmark = pytest.mark.not_integration

CHANGED = item(**CHANGES["context"])
FACT = item(document_id="fact:x")


class Supervised(StandIn):
    """The supervisor over stand-in processes, with what a server it did not start does to it."""

    def foreign(self, minutes: float) -> None:
        """Olo's process is gone and another server answers on its port."""
        self.procs[-1].kill()
        self.procs[-1].wait(10)
        self.healthy(minutes)

    def crash(self, minutes: float) -> None:
        """The process dies and a pass starts another; it has not answered yet."""
        self.procs[-1].kill()
        self.procs[-1].wait(10)
        supervise_once(self.conn, self.spec, at(minutes), check=lambda s: Probe("down"),
                       spawn=self._spawn)

    def unidentified(self, minutes: float) -> None:
        """A start whose process Olo never identified (it stopped before it could record it)."""
        self.procs[-1].kill()
        self.procs[-1].wait(10)

        def lost(spec):
            self._spawn(spec)
            raise KeyboardInterrupt
        with pytest.raises(KeyboardInterrupt):
            start(self.conn, self.spec, iso(minutes), spawn=lost)


@pytest.fixture
def db(tmp_path):
    from olo.memory.schema import migrate as migrate_memory
    c = connect(tmp_path / "olo.db")
    migrate(c)
    migrate_memory(c)
    yield c
    c.close()


@pytest.fixture
def world(tmp_path):
    from tests.olo.memory.world import build
    conn = build(tmp_path)
    owner_fact(conn, "hours", "We open at nine and close at five on weekdays.")
    yield conn
    conn.close()


@pytest.fixture
def unstarted(tmp_path, db):
    s = Supervised(db, tmp_path / "businesses" / "biz")
    yield s
    s.close()


@pytest.fixture
def sup(unstarted):
    unstarted.start(-60)
    return unstarted


@pytest.fixture
def boot(monkeypatch):
    """Sets the host's boot identity; the tests start on ``boot-1``."""
    def set_to(value) -> None:
        monkeypatch.setattr(lifecycle, "boot_identity", lambda: value)
    set_to("boot-1")
    return set_to


@pytest.fixture(autouse=True)
def _first_boot(boot):
    """Every test decides its boot identity, whatever host it runs on."""


def cancelled(conn, op: str, kind: str = "retain", when: str = "", bank: str = CP,
              doc: str = "doc:a", status_: str = "cancelled") -> str:
    """Submit *op* and record it cancelled through the stage's own writer, with the time *when*."""
    from olo.projection import _settle
    conn.execute("INSERT INTO hindsight_operations (operation_id, bank_id, source, submitted_at,"
                 " doc_count, prose_count, status, kind) VALUES (?,?,?,?,1,0,'submitted',?)",
                 (op, bank, SOURCE, iso(-50), kind))
    if kind == "retain":
        conn.execute("INSERT INTO hindsight_operation_docs VALUES (?,?)", (op, doc))
    _settle(conn, types.SimpleNamespace(bank_id=bank, lease=None), op, status_, when or iso(0))
    return op


def waits(conn, op: str) -> bool:
    """Olo still treats the retain *op* as one that may write."""
    return any(op in ops for ops in unsettled_retains(conn, CP).values())


def stamped(conn, op: str) -> tuple:
    return tuple(conn.execute("SELECT lifecycle_position, lifecycle_boot, lifecycle_legacy FROM"
                              " hindsight_operations WHERE operation_id=?", (op,)).fetchone())


def before_the_correction(conn) -> None:
    """Leave the database as the build before A37 left it: no positions, no boot identities, and
    of each start only the row that identified it."""
    conn.execute("DELETE FROM hindsight_service_events WHERE event IN ('begun','confirmed','upgraded')")
    for table, names in (("hindsight_service_events", ("start_id", "boot")),
                         ("hindsight_operations", ("lifecycle_position", "lifecycle_boot",
                                                   "lifecycle_legacy"))):
        for name in names:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
    conn.commit()


# ── A37 to A39 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("back", [0.5, 30])
def test_195_a_cancellation_on_the_new_process_timed_before_its_start_is_not_settled(
        db, sup, monkeypatch, back) -> None:
    """B1 as Technical Neon reproduced it, through the stage: the clock steps back after a restart
    and the retain is cancelled on the process that restart began."""
    hs = Async()
    stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
    op = hs.submitted[0][0]
    sup.restart(61)
    hs.start(op)                                              # it runs on the new process
    cancelled(db, "c", "consolidation", iso(61 - back / 60))
    hs.pending[CP] = 1
    counts = stage(db, hs, monkeypatch, [CHANGED], at=lambda: at(61) - timedelta(seconds=back))
    assert db.execute("SELECT status, settled_at < ? FROM hindsight_operations WHERE operation_id=?",
                      (iso(61), op)).fetchone()[:] == ("cancelled", 1)
    assert unsettled_retains(db, CP) == {"doc:a": [op]}
    assert counts["replace_waiting_documents"] == ["doc:a"]
    assert hs.deleted == [] and len(hs.submitted) == 1 and hs.consolidations == []
    assert any(op in m and "doc:a" in m for m in conditions(db))
    assert hs.work(op)                                        # and it does still write


def test_195_no_refresh_is_requested_beside_one_cancelled_on_the_new_process(
        world, tmp_path) -> None:
    sup = Supervised(world, tmp_path / "businesses" / "biz", BIZ)
    try:
        sup.start(-60)
        hs = Delta()
        cfg = both_cfg(hs, tmp_path)
        run_business(world, SOURCE, cfg, lambda: at(0), owner="biz")
        sup.restart(10)
        cancelled(world, "m", "mental_model", iso(9.5), BIZ)
        owner_fact(world, "hours", "We open at ten.", stated_at="2026-12-10T10:00:00+00:00")
        asked = len(hs.refreshes)
        for minutes in (20, 30):
            run_business(world, SOURCE, cfg, lambda m=minutes: at(m), owner="biz")
        assert len(hs.refreshes) == asked
        assert world.execute("SELECT COUNT(*) FROM hindsight_refresh_due").fetchone()[0] == 1
        sup.restart(40)
        run_business(world, SOURCE, cfg, lambda: at(50), owner="biz")
        assert len(hs.refreshes) == asked + 2
    finally:
        sup.close()


def test_196_a_restart_during_a_run_does_not_settle_what_the_run_cancels_after_it(
        db, sup, monkeypatch) -> None:
    """No clock step: the run records with the time it began, which the restart follows."""
    hs = Async()
    stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
    op = hs.submitted[0][0]
    hs.start(op)
    ask, restarted = hs.get_operation_status, []

    def status_after_a_restart(operation_id, bank_id=None):
        if not restarted:
            restarted.append(sup.restart(62))
        return ask(operation_id, bank_id=bank_id)
    hs.get_operation_status = status_after_a_restart
    counts = stage(db, hs, monkeypatch, [CHANGED], at=lambda: at(61))
    assert restarted and counts["cancelled"] == 1
    assert unsettled_retains(db, CP) == {"doc:a": [op]}
    assert hs.deleted == [] and len(hs.submitted) == 1


@pytest.mark.parametrize("step", [0, -30, 30], ids=["no step", "clock back", "clock forward"])
def test_197_201_a_confirmed_restart_after_the_cancellation_settles_it(
        db, sup, monkeypatch, step) -> None:
    """Whatever the clock reads when the supervisor restarts it (201)."""
    hs = Async()
    stage(db, hs, monkeypatch, [item(), FACT], at=lambda: at(0))
    op = hs.submitted[0][0]
    hs.start(op)
    stage(db, hs, monkeypatch, [CHANGED], at=lambda: at(61))         # cancelled; the fact retired
    assert waits(db, op) and open_retirements(db, CP) == ["fact:x"]
    hs.work(op)                                                      # its late write lands
    sup.restart(62 + step)
    assert unsettled_retains(db, CP) == {} and all(op not in m for m in conditions(db))
    hs.defer = False
    counts = stage(db, hs, monkeypatch, [CHANGED], at=lambda: at(70))
    assert counts["replaced"] == 1 and status(db) == "confirmed"
    assert counts["retired"] == 1 and "fact:x" not in hs.docs(CP)
    assert open_retirements(db, CP) == []


@pytest.mark.parametrize("step", [0, -30, 30], ids=["no step", "clock back", "clock forward"])
def test_198_201_a_start_recorded_late_does_not_settle_what_its_own_process_answered(
        db, sup, tmp_path, step) -> None:
    """The new process exists and answers a cancellation before the supervisor has recorded it."""
    sup.procs[-1].kill()
    sup.procs[-1].wait(10)

    def slow(spec):
        made = sup._spawn(spec)
        other = connect(tmp_path / "olo.db")
        try:
            cancelled(other, "op", when=iso(5 + step))
        finally:
            other.close()
        return made
    start(db, sup.spec, iso(5), spawn=slow)
    sup.healthy(6)
    begun, identified, confirmed = (r[0] for r in db.execute(
        "SELECT id FROM hindsight_service_events ORDER BY id DESC LIMIT 3").fetchall()[::-1])
    assert stamped(db, "op")[0] == begun < identified < confirmed
    assert waits(db, "op")
    sup.restart(10)
    assert not waits(db, "op")


@pytest.mark.parametrize("step", [0, -30, 30], ids=["no step", "clock back", "clock forward"])
def test_199_201_a_start_settles_nothing_until_its_process_is_confirmed(
        db, sup, step) -> None:
    cancelled(db, "op")
    sup.crash(20)
    # 201: an earlier healthy time later than the new start's is not a confirmation.
    db.execute("UPDATE hindsight_service_state SET last_healthy_at=?", (iso(500),))
    db.commit()
    assert waits(db, "op")
    supervise_once(db, sup.spec, at(21 + step), check=lambda s: Probe("down"),
                   attribute=holds_the_port, spawn=sup._spawn)
    assert waits(db, "op")
    supervise_once(db, sup.spec, at(22 + step), check=lambda s: Probe("healthy"),
                   attribute=lambda *a: UNKNOWN, spawn=sup._spawn)
    assert waits(db, "op"), "confirmed by an answer nobody attributed"
    sup.healthy(23 + step)
    sup.healthy(24 + step)
    assert not waits(db, "op")
    assert db.execute("SELECT COUNT(*) FROM hindsight_service_events WHERE event='confirmed'"
                      ).fetchone()[0] == 2                    # once for each start


@pytest.mark.parametrize("step", [0, -30, 30], ids=["no step", "clock back", "clock forward"])
def test_200_201_an_answer_while_the_process_does_not_hold_the_port_is_an_adoption(
        db, sup, step) -> None:
    cancelled(db, "op")
    sup.crash(20)
    assert supervise_once(db, sup.spec, at(21 + step), check=lambda s: Probe("healthy"),
                          attribute=lambda *a: OTHER, spawn=sup._spawn) == "adopted"
    assert db.execute("SELECT event FROM hindsight_service_events ORDER BY id DESC LIMIT 1"
                      ).fetchone()[0] == ADOPTED
    assert waits(db, "op")
    sup.healthy(22 + step)                                    # the process itself answers later
    assert waits(db, "op")


def test_202_a_repeated_cancellation_moves_the_stamp_past_an_earlier_restart(
        db, sup, monkeypatch) -> None:
    hs = Async()
    stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
    op = hs.submitted[0][0]
    hs.start(op)
    cancel = hs.cancel_operation

    def child_refuses(operation_id, bank_id=None):
        if operation_id == hs.child_of[op]:
            raise HindsightAPIError("busy", status_code=503)
        return cancel(operation_id, bank_id=bank_id)
    hs.cancel_operation = child_refuses
    stage(db, hs, monkeypatch, [CHANGED], at=lambda: at(61))        # the parent only
    sup.restart(62)
    hs.cancel_operation = cancel
    stage(db, hs, monkeypatch, [CHANGED], at=lambda: at(63))        # the child, on the new process
    assert stamped(db, op)[0] == lifecycle.position(db)
    assert waits(db, op) and hs.deleted == []
    sup.restart(70)
    assert not waits(db, op)


def test_202_a_stamp_written_again_moves_forward(db, sup) -> None:
    cancelled(db, "op")
    first = stamped(db, "op")[0]
    sup.restart(10)
    assert not waits(db, "op")
    lifecycle.stamp(db, "op")
    db.commit()
    assert stamped(db, "op")[0] > first and waits(db, "op")


@pytest.mark.parametrize("after_restart", [True, False], ids=["as 195", "as 197"])
def test_203_a_worker_failed_retain_is_ordered_as_a_cancelled_one(
        db, sup, monkeypatch, after_restart) -> None:
    hs = Async()
    stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
    op = hs.submitted[0][0]
    if after_restart:
        sup.restart(10)
    hs.work(op, "failed")
    stage(db, hs, monkeypatch, [CHANGED], at=lambda: at(9))          # timed before that restart
    assert db.execute("SELECT status FROM hindsight_operations WHERE operation_id=?",
                      (op,)).fetchone()[0] == "failed"
    assert waits(db, op) and len(hs.submitted) == 1
    sup.restart(20)
    assert not waits(db, op)


def test_203_a_refused_retain_is_settled_at_once(db, sup, monkeypatch) -> None:
    hs = Async()
    hs.refuse = 400
    stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
    assert unsettled_retains(db, CP) == {} and conditions(db) == []


def test_204_an_olo_restart_between_the_stamp_and_the_evaluation_changes_nothing(
        db, sup, tmp_path) -> None:
    def seen_afresh() -> bool:
        c = connect(tmp_path / "olo.db")
        try:
            migrate(c)                                        # as every Olo process does first
            return waits(c, "op")
        finally:
            c.close()
    cancelled(db, "op", when=iso(500))
    assert seen_afresh()
    sup.crash(10)
    assert seen_afresh()
    sup.healthy(11)
    assert not seen_afresh() and not waits(db, "op")


# ── A40 ───────────────────────────────────────────────────────────────────────

def adoption_since(sup) -> str:                               # case 205
    op = cancelled(sup.conn, "op")
    sup.foreign(10)
    sup.restart(20)
    return op


def start_never_identified(sup) -> str:                       # case 206
    op = cancelled(sup.conn, "op")
    sup.unidentified(10)
    sup.restart(20)
    return op


def stopped_then(sup) -> str:                                 # case 208
    sup.stop(5)
    op = cancelled(sup.conn, "op")
    sup.start(20)
    return op


def legacy_with_adoption(sup) -> str:                         # case 211
    sup.foreign(-20)                                          # before the cancellation, even
    sup.restart(-10)
    op = cancelled(sup.conn, "op")
    before_the_correction(sup.conn)
    migrate(sup.conn)
    sup.restart(20)
    return op


HOST_ONLY = [adoption_since, start_never_identified, stopped_then, legacy_with_adoption]


@pytest.mark.parametrize("situation", HOST_ONLY)
def test_205_206_208_211_no_supervisor_restart_settles_it_and_213_a_host_restart_does(
        db, sup, boot, situation) -> None:
    op = situation(sup)
    assert waits(db, op)
    for minutes in (30, 40):
        sup.restart(minutes)
        assert waits(db, op)
    sup.stop(50)
    sup.start(51)
    assert waits(db, op)                                      # the same boot throughout
    boot("boot-2")
    assert waits(db, op), "settled before the supervisor recorded anything under the new boot"
    sup.restart(60)
    assert not waits(db, op) and conditions(db) == []


def test_205_an_adoption_before_the_start_in_force_does_not_block(db, sup) -> None:
    sup.foreign(-20)
    sup.restart(-10)
    cancelled(db, "op")
    sup.restart(10)
    assert not waits(db, "op")


def test_213_an_adopted_server_is_recorded_once_for_each_boot(db, unstarted, boot) -> None:
    for identity, records in (("boot-1", 1), ("boot-2", 2)):
        boot(identity)
        unstarted.healthy(0)
        unstarted.healthy(1)
        assert [tuple(r) for r in db.execute("SELECT event, boot FROM hindsight_service_events"
                                             " ORDER BY id")][-1] == (ADOPTED, identity)
        assert lifecycle.position(db) == records


def test_207_what_is_recorded_after_the_settlement_does_not_undo_it(db, sup) -> None:
    cancelled(db, "op")
    sup.restart(10)
    sup.foreign(20)
    sup.unidentified(30)
    assert not waits(db, "op")


def test_213_a_host_restart_before_the_cancellation_settles_nothing(db, sup, boot) -> None:
    boot("boot-2")
    sup.restart(0)
    cancelled(db, "op")
    sup.healthy(1)
    assert waits(db, "op")
    boot("boot-3")
    sup.stop(2)
    assert not waits(db, "op")


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("adopts", [False, True])
def test_213_recorded_with_no_start_of_olos_it_is_released_only_by_a_host_restart(
        db, unstarted, boot, legacy, adopts) -> None:
    """No server on record, or only one Olo did not start."""
    if adopts:
        unstarted.healthy(0)
    cancelled(db, "op")
    if legacy:
        before_the_correction(db)
        migrate(db)
    said = "was the last on record" if adopts else "had started no server"
    assert any(f"{said} when it was recorded" in m for m in conditions(db))
    unstarted.start(10)
    unstarted.restart(20)
    assert waits(db, "op")
    boot("boot-2")
    unstarted.foreign(30)                                     # any record under the new boot will do
    assert not waits(db, "op")


@pytest.mark.parametrize("situation", HOST_ONLY)
@pytest.mark.parametrize("missing", ["always", "at the stamp", "since"])
def test_214_without_a_boot_identity_it_stays_unsettled(
        db, unstarted, boot, situation, missing) -> None:
    boot("boot-1" if missing == "since" else None)
    unstarted.start(-60)
    op = situation(unstarted)
    boot("boot-2" if missing == "at the stamp" else None)
    unstarted.restart(60)
    assert waits(db, op)
    assert any("something other than a restart" in m for m in conditions(db))


# ── A41 ───────────────────────────────────────────────────────────────────────

def test_209_210_212_a_legacy_operation_needs_a_restart_after_the_upgrade(
        db, sup) -> None:
    cancelled(db, "op")
    cancelled(db, "failed", status_="failed", doc="doc:f")
    cancelled(db, "srv", "server", iso(1), BIZ)
    sup.restart(10)                                           # later than it, by its recorded time
    before_the_correction(db)
    migrate(db)
    assert waits(db, "op") and waits(db, "failed")
    assert unsettled_operations(db, BIZ, ("server",)) == ["srv"]
    assert any("op" in m and "doc:a" in m for m in conditions(db))
    first = stamped(db, "op")
    assert first == (lifecycle.position(db), "boot-1", 1) == stamped(db, "srv")
    sup.crash(20)
    assert waits(db, "op")                                    # begun, not confirmed
    migrate(db)
    assert stamped(db, "op") == first                         # 212: a second run moves nothing
    sup.healthy(21)
    assert unsettled_retains(db, CP) == {}
    assert unsettled_operations(db, BIZ, ("server",)) == []


@pytest.mark.parametrize("when", [iso(-61), iso(-60), "unreadable"])
def test_212_a_legacy_operation_not_after_the_first_start_is_not_settled_by_the_supervisor(
        db, sup, when) -> None:
    cancelled(db, "op", when=when)
    before_the_correction(db)
    migrate(db)
    sup.restart(20)
    assert waits(db, "op")
    assert all("Hindsight restart by Olo's supervisor" not in m for m in conditions(db))


def test_212_the_upgrade_is_all_or_nothing(db, sup, monkeypatch) -> None:
    cancelled(db, "op")
    before_the_correction(db)

    def interrupted(*_a):
        raise KeyboardInterrupt
    monkeypatch.setattr("olo.canonical.adopt", interrupted)     # the next step of the migration
    with pytest.raises(KeyboardInterrupt):
        migrate(db)
    db.rollback()
    monkeypatch.undo()
    assert "lifecycle_position" not in {r[1] for r in db.execute(
        "PRAGMA table_info(hindsight_operations)")}
    assert unsettled_retains_or_error(db)
    migrate(db)
    assert stamped(db, "op")[2] == 1 and waits(db, "op")


def unsettled_retains_or_error(conn) -> bool:
    """Read before the upgrade, the database settles nothing: it cannot be read."""
    import sqlite3
    try:
        return waits(conn, "op")
    except sqlite3.OperationalError:
        return True


def test_a_new_database_records_no_upgrade(db) -> None:
    assert lifecycle.position(db) == 0


# ── A43 ───────────────────────────────────────────────────────────────────────

RELEASABLE = "until a Hindsight restart by Olo's supervisor (`hermes olo hindsight stop`, then" \
             " `start`) is confirmed"


def test_215_health_names_the_route_of_each_waiting_operation(
        db, sup, monkeypatch) -> None:
    hs = Async()
    stage(db, hs, monkeypatch, [item()], at=lambda: at(0))    # in flight: polled, and not listed
    assert hs.submitted and conditions(db) == []
    cancelled(db, "op-1", doc="doc:one")
    cancelled(db, "op-c", "consolidation")
    assert [RELEASABLE in m for m in conditions(db)] == [True, True]
    sup.foreign(10)
    sup.restart(20)
    cancelled(db, "op-2", doc="doc:two")
    said = {op: next(m for m in conditions(db) if op in m) for op in ("op-1", "op-c", "op-2")}
    assert RELEASABLE in said["op-2"] and "doc:two" in said["op-2"]
    for op in ("op-1", "op-c"):
        assert RELEASABLE not in said[op] and "until the host has restarted" in said[op]
        assert "a server Olo did not identify has answered" in said[op]
    assert "doc:one" in said["op-1"] and "doc:two" not in said["op-1"]


@pytest.mark.parametrize("situation", HOST_ONLY)
def test_215_health_never_names_a_supervisor_restart_that_releases_nothing(
        db, sup, situation) -> None:
    situation(sup)
    assert conditions(db) and all(RELEASABLE not in m and "until the host has restarted" in m
                                  for m in conditions(db))


def new_process_clock_back(sup, cancel) -> None:              # case 195
    sup.restart(65)
    cancel(64.5)


def restarted_during_the_run(sup, cancel) -> None:            # case 196: the run began at 64
    sup.restart(65)
    cancel(64)


def adopted_since(sup, cancel) -> None:                       # case 205
    cancel(62)
    sup.foreign(63)
    sup.restart(65)


def upgraded_since(sup, cancel) -> None:                      # case 209
    cancel(62)
    sup.restart(65)
    before_the_correction(sup.conn)
    migrate(sup.conn)


@pytest.mark.parametrize("situation", [new_process_clock_back, restarted_during_the_run,
                                       adopted_since, upgraded_since])
def test_216_every_protection_holds_and_olo_restarts_nothing(
        db, sup, monkeypatch, situation) -> None:
    # Prose, which observations are formed from: its deletion owes an invalidation.
    first, gone = prose("doc:a"), prose("sig:x")
    changed = prose("doc:a", **CHANGES["context"])
    hs, asked = Async(), []
    delete = hs.delete_document

    def deleting(document_id, bank_id=None):
        asked.append(document_id)
        return delete(document_id, bank_id=bank_id)
    hs.delete_document = deleting
    stage(db, hs, monkeypatch, [first, gone], at=lambda: at(0))
    op = hs.submitted[0][0]
    hs.start(op)

    def cancel(minutes: float) -> None:
        cancelled(db, "c", "consolidation", iso(minutes))
        hs.pending[CP] = 1
        stage(db, hs, monkeypatch, [changed], at=lambda: at(minutes))
    situation(sup, cancel)
    processes, record = [p.pid for p in sup.procs], lifecycle.position(db)
    clears = len(hs.clears)

    # A changed rendering is neither deleted nor retained; a retirement is deleted once, held open.
    for minutes in (70, 80):
        counts = stage(db, hs, monkeypatch, [changed], at=lambda m=minutes: at(m))
        assert counts["replace_waiting_documents"] == ["doc:a"] and counts["retire_waiting"] == 1
        assert counts["consolidation_in_flight"] == 1
    assert len(hs.submitted) == 1
    assert asked == ["sig:x"]
    assert open_retirements(db, CP) == ["sig:x"]
    assert db.execute("SELECT reason FROM hindsight_pending_retirements").fetchone()[0] == OPEN
    assert db.execute("SELECT COUNT(*) FROM hindsight_invalidation_due WHERE discharged_at IS NULL"
                      ).fetchone()[0] >= 1                    # owed before the deletion
    assert hs.consolidations == [] and len(hs.clears) == clears
    assert sorted(hs.cancelled) == sorted([op, hs.child_of[op]])   # retains only, on timeout only
    # Only an identical rendering is sent again.
    stage(db, hs, monkeypatch, [first], at=lambda: at(90))
    assert len(hs.submitted) == 2
    assert asked == ["sig:x"]
    # Olo stopped and started nothing for it; a healthy pass changes nothing either.
    sup.healthy(95)
    assert [p.pid for p in sup.procs] == processes and lifecycle.position(db) == record
    assert sup.procs[-1].poll() is None and waits(db, op)


def test_216_an_unhealthy_server_is_restarted_no_sooner_for_a_waiting_operation(
        db, sup) -> None:
    cancelled(db, "op")
    got = [supervise_once(db, sup.spec, at(10 + n), check=lambda s: Probe("down"),
                          attribute=holds_the_port, spawn=sup._spawn) for n in range(3)]
    assert got == ["unhealthy", "unhealthy", "restarting"]


# ── The record ────────────────────────────────────────────────────────────────

def test_a_start_is_begun_on_record_before_its_process_exists(db, sup, tmp_path) -> None:
    sup.stop(0)
    seen = []

    def spawn(spec):
        c = connect(tmp_path / "olo.db")
        seen.append(c.execute("SELECT event FROM hindsight_service_events ORDER BY id DESC LIMIT 1"
                              ).fetchone()[0])
        c.close()
        return sup._spawn(spec)
    start(db, sup.spec, iso(1), spawn=spawn)
    assert seen == [BEGUN]
    begun, identified = db.execute("SELECT id, start_id, detail, boot FROM hindsight_service_events"
                                   " ORDER BY id DESC LIMIT 2").fetchall()[::-1]
    birth = worker_birth(psutil.Process(sup.procs[-1].pid))
    assert identified[1] == begun[0] and identified[3] == "boot-1"
    assert f"pid {sup.procs[-1].pid} birth {birth}" in identified[2]


def test_nothing_is_begun_while_the_identified_process_is_not_verified_gone(
        db, sup, monkeypatch) -> None:
    before = lifecycle.position(db)

    def denied(self):
        raise psutil.AccessDenied(self.pid)
    monkeypatch.setattr("olo.hindsight_service._birth", denied)   # it cannot be told
    with pytest.raises(RuntimeError, match="already running"):
        start(db, sup.spec, iso(1), spawn=sup._spawn)
    assert lifecycle.position(db) == before


def test_a_configuration_error_begins_no_start(db, sup, tmp_path) -> None:
    """An unreadable key file is found before the start is begun, so it is not taken for a process
    Olo lost."""
    from dataclasses import replace
    sup.stop(0)
    before = lifecycle.position(db)
    with pytest.raises(ActivationError):
        start(db, replace(sup.spec, key_file=str(tmp_path / "absent")), iso(1), spawn=sup._spawn)
    assert lifecycle.position(db) == before


def test_an_unreadable_record_settles_nothing(db, sup) -> None:
    cancelled(db, "op")
    sup.restart(10)
    db.execute("ALTER TABLE hindsight_service_events RENAME TO gone")
    assert waits(db, "op")
    assert not History(db).settled(Stamp(None, None, 0, iso(0)))


def test_an_unidentified_server_that_is_not_healthy_is_an_adoption_too(db, sup) -> None:
    """A40: a server answering that Olo did not identify, whatever it answers."""
    cancelled(db, "op")
    supervise_once(db, sup.spec, at(1), check=lambda s: Probe("wrong_key"),
                   attribute=lambda *a: OTHER, spawn=sup._spawn)
    sup.restart(10)
    assert waits(db, "op")


def test_a_swept_operation_taken_over_by_its_request_keeps_its_stamp(world, tmp_path) -> None:
    """olo.hindsight.refresh ``resolve_intent``: the row changes hands, not its place in the
    record."""
    from olo.projection import _outcome_counts, resolve_intent
    sup = Supervised(world, tmp_path / "businesses" / "biz", BIZ)
    try:
        sup.start(-60)
        cancelled(world, "refresh-1", "server", iso(0), BIZ)
        where = stamped(world, "refresh-1")
        world.execute("INSERT INTO hindsight_operations (operation_id, bank_id, source, submitted_at,"
                      " doc_count, prose_count, status, detail, kind, listed_before) VALUES"
                      " ('intent:1', ?, 's', ?, 0, 0, 'submitted', 'refresh olo-owner-responses',"
                      " 'mental_model', '[]')", (BIZ, iso(0)))
        world.commit()
        listed = {"id": "refresh-1", "status": "cancelled", "mental_model_id": "olo-owner-responses"}
        client = types.SimpleNamespace(list_operations=lambda **k: {
            "operations": [listed] if not k.get("offset") else [], "total": 1})
        cfg = types.SimpleNamespace(client=client, bank_id=BIZ, lease=None)
        resolve_intent(world, cfg, "intent:1", iso(0), at(1), iso(1), _outcome_counts())
        assert world.execute("SELECT kind FROM hindsight_operations WHERE operation_id='refresh-1'"
                             ).fetchone()[0] == "mental_model"
        assert stamped(world, "refresh-1") == where
    finally:
        sup.close()


def test_a_restart_during_a_reconciliation_makes_the_next_run_reconcile(
        db, sup, monkeypatch) -> None:
    """A43: ordered by position, with the clock back past the restart."""
    from olo.hindsight_reconcile import last_reconciliation
    hs = Async()
    hs.defer = False
    stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
    stage(db, hs, monkeypatch, [item()], at=lambda: at(1))
    assert last_reconciliation(db, CP)["lifecycle_position"] == lifecycle.position(db)
    sup.restart(-30)                                          # the clock stepped back
    stage(db, hs, monkeypatch, [item()], at=lambda: at(2))
    assert last_reconciliation(db, CP)["trigger"] == "restart"


# ── Who answers: real processes on real ports ─────────────────────────────────

SERVER = '''
import http.server, socket, sys
mode = sys.argv[2]
class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0" if mode == "closes each" else "HTTP/1.1"
    def log_message(self, *_): pass
    def do_GET(self):
        known = self.headers.get("Authorization")
        self.send_response(200 if self.path == "/health" or mode == "asks no key" else
                           404 if known else 401)
        if mode == "closes the last" and known: self.send_header("Connection", "close")
        self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"{}")
class S(http.server.ThreadingHTTPServer):
    allow_reuse_port = True
S(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''


@pytest.fixture
def served(tmp_path):
    """Start real servers on one port; each returns ``(pid, birth)``."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    procs: list[subprocess.Popen] = []

    def run(code: str = SERVER, mode: str = "") -> tuple[int, float]:
        p = subprocess.Popen([sys.executable, "-c", code, str(port), mode],
                             stderr=subprocess.DEVNULL)
        procs.append(p)
        who = p.pid, worker_birth(psutil.Process(p.pid))
        if code == SERVER:
            wait_until(lambda: any(c.status == psutil.CONN_LISTEN for c in
                                   psutil.Process(p.pid).net_connections(kind="tcp")), timeout=30,
                       what="the server listening")
        return who
    from tests.olo.test_hindsight_service import spec
    run.spec = spec(tmp_path, port=port)
    yield run
    for p in procs:
        p.kill()
        p.wait(10)


IDLE = "import time; time.sleep(120)"


@pytest.mark.platforms("linux")
class TestWhoAnswers:
    def test_the_process_that_answers_is_identified_and_no_other_is(self, served) -> None:
        server, idle = served(), served(IDLE)
        for _ in range(40):                  # every time: a miss would record an adoption
            assert answering(served.spec, *server) == IDENTIFIED
        assert answering(served.spec, *idle) == OTHER
        assert answering(served.spec, server[0], server[1] + 1) == OTHER    # its pid, reused
        assert answering(served.spec, None, None) == OTHER

    def test_holding_the_port_is_not_enough_when_another_process_answers(self, served) -> None:
        """Two processes listen on one port: each answer is attributed to the one that gave it."""
        first, second = served(), served()
        seen = {answering(served.spec, *who) for who in (first, second) for _ in range(40)}
        assert seen == {IDENTIFIED, OTHER}

    def test_a_process_that_does_not_listen_is_not_the_one_answering(self, served) -> None:
        """Shown by the port alone, where the connection is gone before it can be looked at."""
        served(mode="closes each")
        assert answering(served.spec, *served(IDLE)) == OTHER

    def test_a_connection_the_server_has_closed_shows_no_other_process(self, served) -> None:
        who = served(mode="closes the last")
        assert OTHER not in {answering(served.spec, *who) for _ in range(20)}

    @pytest.mark.parametrize("mode", ["closes each", "asks no key", "hangs"])
    def test_what_cannot_be_shown_is_neither_a_confirmation_nor_an_adoption(
            self, served, mode) -> None:
        """The connection closed before it was looked at, the process itself is not healthy, or no
        answer came at all."""
        if mode == "hangs":
            who = served("import socket, sys, time; s = socket.create_server(('127.0.0.1',"
                         " int(sys.argv[1]))); time.sleep(120)")
            wait_until(lambda: psutil.Process(who[0]).net_connections(kind="tcp"), timeout=30,
                       what="listening")
        else:
            who = served(mode=mode)
        assert answering(served.spec, *who, timeout=0.5) == UNKNOWN

    def test_a_socket_table_that_may_not_be_read_attributes_nothing(
            self, served, monkeypatch) -> None:
        server = served()

        def denied(self, kind="inet"):
            raise psutil.AccessDenied(self.pid)
        monkeypatch.setattr(psutil.Process, "net_connections", denied)
        assert answering(served.spec, *server) == UNKNOWN

    def test_200_a_foreign_server_on_the_port_is_adopted_and_settles_nothing(
            self, db, served) -> None:
        """With the supervisor's own probe and attribution, and Olo's process alive beside it."""
        started = []

        def spawn(_spec):
            started.append(served(IDLE))
            return started[-1]
        start(db, served.spec, iso(-60), spawn=spawn)
        cancelled(db, "op")
        stop(db, iso(5))
        start(db, served.spec, iso(10), spawn=spawn)
        served()                                              # not the process Olo identified
        assert probe(served.spec).status == "healthy"
        assert supervise_once(db, served.spec, at(11), spawn=spawn) == "adopted"
        assert db.execute("SELECT event FROM hindsight_service_events ORDER BY id DESC LIMIT 1"
                          ).fetchone()[0] == ADOPTED
        assert waits(db, "op")

    def test_197_a_real_restart_is_confirmed_by_the_new_process_alone(self, db, tmp_path) -> None:
        s = _install(tmp_path)
        try:
            for minutes in (-60, 10):
                start(db, s, iso(minutes))
                wait_until(lambda: probe(s).status == "healthy", timeout=30, what="server up")
                assert supervise_once(db, s, at(minutes + 1)) == "healthy"
                if minutes < 0:
                    cancelled(db, "op", when=iso(500))
                    assert waits(db, "op")
                    stop(db, iso(5))
            assert not waits(db, "op")
            assert [r[0] for r in db.execute("SELECT event FROM hindsight_service_events ORDER BY id")
                    ] == [BEGUN, "started", CONFIRMED, "stopped"] + [BEGUN, "started", CONFIRMED]
        finally:
            stop(db, iso(20), reason="test teardown")


@pytest.mark.platforms("linux")
def test_the_boot_identity_is_the_kernels(monkeypatch) -> None:
    monkeypatch.undo()                                        # the fixture's identity
    found = lifecycle.boot_identity()
    assert found and re.fullmatch(r"[0-9a-f-]{36}", found) and found == lifecycle.boot_identity()


def test_a_health_answer_that_is_not_200_still_counts_as_an_answer(tmp_path) -> None:
    from tests.olo.test_hindsight_service import spec

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self) -> None:
            self.send_error(503)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        got = probe(spec(tmp_path, port=server.server_address[1]))
        assert (got.status, got.answered) == ("down", True)
    finally:
        server.shutdown()
        server.server_close()
    assert not probe(spec(tmp_path, port=server.server_address[1])).answered
