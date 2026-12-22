"""X2 Stage 1 asynchronous-operation safety: a Hindsight operation is settled only by evidence from
the server (§5 "Unsettled operations"; Fable's asynchronous-operation decision; olo.hindsight_unsettled).

Both Neons' findings on 508262803f, each reproduced here against a double that writes when the
server's worker runs, not when Olo submits:

* B1: a retain cancelled on timeout kept writing, and a changed rendering cleared and retained over
  its late write was confirmed holding the earlier rendering's facts (delta retain);
* B2: a retain whose reply was lost was recorded failed while the server ran it;
* B3: a refresh requested before a deletion in the same stage run settled the refresh that
  deletion owed;
* M1: reconciliation kept the server basis of an unconfirmed document whose server copy contradicts
  it, so an identical retry went over that copy.

``Async`` follows what was read in Hindsight 1.2.1: the id Olo supplies names a parent that only
aggregates a child doing the work; cancelling the parent leaves the child running; a cancelled child
that had started still writes and never reports completion; a restart runs again a child still
processing that was not cancelled.  Restart evidence is recorded by the real supervisor
(olo.hindsight_service) around stand-in processes.  Synthetic data and in-process doubles only."""
from __future__ import annotations

import pathlib
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import psutil
import pytest

from hermes_cli.process_identity import worker_birth
from olo.hindsight import lifecycle
from olo.hindsight_replace import confirmed_renderings
from olo.hindsight_service import Probe, ServiceSpec, start, stop, supervise_once
from olo.memory.recall import recall_business
from olo.store import connect
from tests.olo.memory.world import owner_fact
from tests.olo.test_hindsight_service import holds_the_port
from tests.olo.test_s5_pipeline import Guard
from tests.olo.test_x1_remediation import BIZ, CP, both_cfg, run_business
from tests.olo.test_x2_participants import SOURCE
from tests.olo.test_x2_replacement import CHANGES, Delta, item, outbox, stage, status

pytestmark = pytest.mark.not_integration

T = datetime(2026, 12, 11, 12, tzinfo=UTC)


@pytest.fixture
def db(tmp_path):
    from olo.store import migrate
    c = connect(tmp_path / "olo.db")
    migrate(c)
    yield c
    c.close()


def at(minutes: int) -> datetime:
    return T + timedelta(minutes=minutes)


def iso(minutes: int) -> str:
    from olo.signals import format_utc
    return format_utc(at(minutes))


class Async(Delta):
    """Hindsight 1.2.1's asynchronous retain (see module).  ``defer``: a retain is written only
    when its child runs (``work``); otherwise at once, completed.  ``lose_reply``: the request
    is recorded, then the reply is lost; ``drop``: it never arrives; ``refuse``: the server
    answers with that HTTP status and records nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.defer = True
        self.lose_reply = False
        self.drop = False
        self.refuse: int | None = None
        self.child_of: dict[str, str] = {}
        self.work_of: dict[str, tuple[str, list[dict]]] = {}
        self.child_status: dict[str, str] = {}
        self.started: set[str] = set()
        self.killed: set[str] = set()
        self.written_by: list[str] = []
        self.submitted: list[tuple[str, list[str]]] = []

    def retain(self, items, *, operation_id, async_, bank_id):
        from olo.hindsight.client import HindsightAPIError, HindsightUnavailable
        if self.refuse is not None:
            raise HindsightAPIError("refused", status_code=self.refuse)
        if self.drop:
            raise HindsightUnavailable("the request never arrived")
        child = f"{operation_id}/1"
        self.child_of[operation_id] = child
        self.work_of[child] = (bank_id, [dict(i) for i in items])
        self.child_status[child] = "pending"
        self.ops[operation_id] = "pending"
        self.submitted.append((operation_id, [i["document_id"] for i in items]))
        if not self.defer:
            self.work(operation_id, self.next_status)
        if self.lose_reply:
            raise HindsightUnavailable("the reply was lost")
        return {"operation_id": operation_id}

    def start(self, op: str) -> None:
        """The worker claims the child (it is processing)."""
        child = self.child_of[op]
        self.started.add(child)
        if self.child_status[child] == "pending":
            self.child_status[child] = "processing"

    def work(self, op: str, outcome: str = "completed") -> bool:
        """The child runs to its end: it writes unless it was cancelled before it started or a
        restart killed it; a cancelled child or parent keeps 'cancelled'.  True if it wrote."""
        child = self.child_of[op]
        cancelled = self.child_status[child] == "cancelled"
        if (cancelled and child not in self.started) or child in self.killed:
            return False
        bank, items = self.work_of[child]
        Delta.retain(self, items, operation_id=f"{child}#write", async_=True, bank_id=bank)
        self.written_by.append(op)
        if not cancelled:
            self.child_status[child] = outcome
            if self.ops[op] != "cancelled":
                self.ops[op] = outcome
        return True

    def restart(self) -> None:
        """The server stops and starts: what ran is killed, and every child still processing
        that was not cancelled is reset to pending and runs again; a cancelled one never."""
        for child, st in self.child_status.items():
            if child in self.started and st in ("processing", "cancelled"):
                if st == "processing":
                    self.child_status[child] = "pending"
                    self.started.discard(child)
                else:
                    self.killed.add(child)

    def get_operation_status(self, operation_id, bank_id=None):
        if operation_id in self.child_of:
            child = self.child_of[operation_id]
            return {"status": self.ops[operation_id], "child_operations": [
                {"operation_id": child, "status": self.child_status[child]}]}
        if operation_id in self.child_status:
            return {"status": self.child_status[operation_id]}
        return super().get_operation_status(operation_id, bank_id=bank_id)

    def cancel_operation(self, operation_id, bank_id=None):
        from olo.hindsight.client import HindsightAPIError
        for statuses, key in ((self.ops, operation_id if operation_id in self.child_of else None),
                              (self.child_status, operation_id if operation_id in
                               self.child_status else None)):
            if key is None:
                continue
            if statuses[key] not in ("pending", "processing"):
                raise HindsightAPIError("cannot be cancelled", status_code=409)
            statuses[key] = "cancelled"
            self.cancelled.append(operation_id)
            return {"success": True}
        return super().cancel_operation(operation_id, bank_id=bank_id)

    def stale(self, bank: str, doc: str, word: str) -> bool:
        """The server's facts for *doc* include *word*."""
        return any(word in f["text"] for f in self.facts.get((bank, doc), []))


# ── The supervisor's restart evidence (real supervisor, stand-in processes) ──

class StandIn:
    """Olo's supervisor (olo.hindsight_service) over a sleeping Python standing in for the
    Hindsight server, recording the evidence a restart leaves in *conn* (times in minutes from
    ``T``)."""

    def __init__(self, conn, home: pathlib.Path, bank: str = CP) -> None:
        from olo.hindsight_service import migrate
        migrate(conn)
        home.mkdir(parents=True, exist_ok=True)
        self.conn = conn
        self.spec = ServiceSpec(business_id="biz", bank_id=bank, home=home,
                                executable=pathlib.Path(sys.executable), port=1, api_key="k")
        self.procs: list[subprocess.Popen] = []

    def _spawn(self, _spec):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.procs.append(p)
        return p.pid, worker_birth(psutil.Process(p.pid))

    def start(self, minutes: int) -> None:
        start(self.conn, self.spec, iso(minutes), spawn=self._spawn)
        self.healthy(minutes)

    def healthy(self, minutes: int) -> None:
        supervise_once(self.conn, self.spec, at(minutes), check=lambda s: Probe("healthy"),
                       attribute=holds_the_port, spawn=self._spawn)

    def restart(self, minutes: int) -> None:
        """The server process dies; the supervisor restarts it; it answers healthy."""
        self.procs[-1].kill()
        self.procs[-1].wait(10)
        supervise_once(self.conn, self.spec, at(minutes), check=lambda s: Probe("down"),
                       spawn=self._spawn)
        self.healthy(minutes + 1)

    def stop(self, minutes: int) -> None:
        stop(self.conn, iso(minutes))

    def close(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(10)


@pytest.fixture
def supervisor(tmp_path, db):
    sup = StandIn(db, tmp_path / "businesses" / "biz")
    yield sup
    sup.close()


def released(conn, position: int) -> bool:
    """Whether a restart has settled an operation recorded cancelled at *position* of the
    supervisor's record (no boot identity: olo.hindsight.lifecycle; A37 to A39)."""
    return lifecycle.History(conn).settled(lifecycle.Stamp(position, None, 0, iso(0)))


class TestRestartEvidence:
    def test_without_a_supervisor_nothing_is_a_restart(self, db) -> None:
        assert not released(db, lifecycle.position(db))

    def test_a_supervised_restart_after_the_moment_is_evidence_once_healthy(
            self, db, supervisor) -> None:
        supervisor.start(0)
        cancelled = lifecycle.position(db)
        assert not released(db, cancelled)
        supervisor.restart(20)
        assert released(db, cancelled)
        assert not released(db, lifecycle.position(db))        # nothing restarted since then

    def test_a_start_that_has_not_answered_healthy_is_not_evidence(self, db, supervisor) -> None:
        supervisor.start(0)
        cancelled = lifecycle.position(db)
        supervisor.stop(15)
        from olo.hindsight_service import _start
        _start(db, supervisor.spec, iso(20), spawn=lambda s: (999_999_999, 1.0),
               event="started")
        assert not released(db, cancelled)

    def test_a_server_olo_did_not_start_answering_is_never_evidence(self, db, supervisor) -> None:
        supervisor.start(0)
        cancelled = lifecycle.position(db)
        supervisor.stop(5)                     # Olo's process is gone, yet a server answers:
        supervisor.healthy(6)                  # adopted (a server Olo did not start)
        assert not released(db, cancelled)
        supervisor.start(20)
        assert not released(db, cancelled)     # the adopted server's worker is unproven


# ── B1: a cancelled retain may still write ────────────────────────────────────

def admitted_stale(db, hs, word: str = "Alyce", doc: str = "doc:a", bank: str = CP) -> bool:
    """Recall would admit *doc* (a rendering confirmed under the contract) while the server's
    facts for it come from the earlier rendering."""
    return doc in confirmed_renderings(db, bank) and hs.stale(bank, doc, word)


class TestCancelledRetain:
    def test_a_timeout_cancels_the_retain_and_every_child_still_running(
            self, db, supervisor, monkeypatch) -> None:
        supervisor.start(-60)
        hs = Async()
        stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
        op = hs.submitted[0][0]
        hs.start(op)
        stage(db, hs, monkeypatch, [item()], at=lambda: at(61))
        assert hs.ops[op] == "cancelled" and hs.child_status[hs.child_of[op]] == "cancelled"

    def test_a_changed_rendering_waits_until_a_restart_settles_the_cancelled_retain(
            self, db, supervisor, monkeypatch) -> None:
        """B1, as Neon reproduced it: the late write lands after the cancellation and after the
        changed rendering is staged, and nothing confirms the earlier rendering's facts."""
        supervisor.start(-60)
        hs = Async()
        stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
        op1 = hs.submitted[0][0]
        hs.start(op1)                                            # extraction under way
        changed = item(**CHANGES["context"])
        counts = stage(db, hs, monkeypatch, [changed], at=lambda: at(61))   # times out
        assert counts["cancelled"] == 1
        assert counts.get("replace_waiting") == 1 and counts["replace_waiting_documents"] == ["doc:a"]
        assert hs.deleted == [] and len(hs.submitted) == 1      # neither deleted nor retained
        assert hs.work(op1)                                      # the late write lands
        for later in [op for op, _ in hs.submitted[1:]]:
            hs.work(later)
        stage(db, hs, monkeypatch, [changed], at=lambda: at(70))
        assert not admitted_stale(db, hs) and "doc:a" not in confirmed_renderings(db, CP)
        from olo.hindsight_unsettled import conditions
        assert any("doc:a" in m for m in conditions(db))         # health names it
        supervisor.restart(80)
        hs.defer = False
        counts = stage(db, hs, monkeypatch, [changed], at=lambda: at(90))
        assert counts["replaced"] == 1 and status(db) == "confirmed"
        assert not hs.stale(CP, "doc:a", "Alyce") and hs.stale(CP, "doc:a", "Alice Able")
        assert not admitted_stale(db, hs) and conditions(db) == []

    def test_an_identical_retry_is_sent_while_the_cancelled_retain_is_unsettled(
            self, db, supervisor, monkeypatch) -> None:
        supervisor.start(-60)
        hs = Async()
        stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
        hs.start(hs.submitted[0][0])
        hs.defer = False
        stage(db, hs, monkeypatch, [item()], at=lambda: at(61))
        assert len(hs.submitted) == 2 and hs.deleted == [] and status(db) == "confirmed"

    def test_the_waiting_state_survives_an_olo_restart(
            self, db, supervisor, monkeypatch, tmp_path) -> None:
        from olo.hindsight_unsettled import unsettled_retains
        supervisor.start(-60)
        hs = Async()
        stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
        hs.start(hs.submitted[0][0])
        stage(db, hs, monkeypatch, [item(**CHANGES["content"])], at=lambda: at(61))
        again = connect(tmp_path / "olo.db")                   # a new Olo process's connection
        try:
            assert "doc:a" in unsettled_retains(again, CP)
            counts = stage(again, hs, monkeypatch, [item(**CHANGES["content"])],
                           at=lambda: at(65))
            assert counts.get("replace_waiting") == 1 and hs.deleted == []
        finally:
            again.close()

    def test_a_parent_cancel_alone_would_leave_the_child_to_run_again_after_a_restart(self) -> None:
        """Why Olo cancels the children: the double, like Hindsight, reruns an uncancelled
        child after a restart, and never a cancelled one."""
        hs = Async()
        hs.ensure_bank(CP)
        hs.retain([item()], operation_id="p", async_=True, bank_id=CP)
        hs.start("p")
        hs.cancel_operation("p")
        hs.restart()
        assert hs.child_status["p/1"] == "pending" and hs.work("p")
        hs.retain([item(document_id="doc:b")], operation_id="q", async_=True, bank_id=CP)
        hs.start("q")
        hs.cancel_operation("q")
        hs.cancel_operation("q/1")
        hs.restart()
        assert not hs.work("q")


# ── Retirement while a retain may still write ─────────────────────────────────

class TestOpenRetirement:
    def test_a_retirement_stays_open_until_settled_and_confirmed_absent(
            self, db, supervisor, monkeypatch) -> None:
        supervisor.start(-60)
        hs = Async()
        fact = item(document_id="fact:x")
        stage(db, hs, monkeypatch, [fact], at=lambda: at(0))
        op = hs.submitted[0][0]
        hs.start(op)
        counts = stage(db, hs, monkeypatch, [], at=lambda: at(61))   # cancelled, then retired
        assert counts.get("retire_waiting") == 1 and counts["retired"] == 0
        from olo.hindsight_unsettled import OPEN
        assert db.execute("SELECT reason FROM hindsight_pending_retirements WHERE"
                          " document_id='fact:x'").fetchone()[0] == OPEN
        hs.work(op)                                              # the late write lands
        assert "fact:x" in hs.docs(CP)
        stage(db, hs, monkeypatch, [], at=lambda: at(70))       # waits: deletes nothing more
        assert "fact:x" in hs.docs(CP) and "fact:x" not in confirmed_renderings(db, CP)
        supervisor.restart(80)
        counts = stage(db, hs, monkeypatch, [], at=lambda: at(90))
        assert counts["retired"] == 1 and "fact:x" not in hs.docs(CP)
        assert db.execute("SELECT COUNT(*) FROM hindsight_pending_retirements").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM hindsight_projection WHERE"
                          " signal_id='fact:x'").fetchone()[0] == 0


# ── B2: lost replies and refusals ─────────────────────────────────────────────

class TestUnknownSubmissions:
    def test_a_lost_reply_is_tracked_to_its_terminal_status_and_never_written_over(
            self, db, monkeypatch) -> None:
        """B2: the server accepted the retain and runs it; Olo keeps polling it, so a changed
        rendering is not retained beside it."""
        hs = Async()
        hs.lose_reply = True
        counts = stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
        assert counts["failed"] == 0 and status(db) == "pending"
        op1 = hs.submitted[0][0]
        hs.lose_reply = False
        changed = item(**CHANGES["context"])
        stage(db, hs, monkeypatch, [changed], at=lambda: at(5))  # still in flight: left alone
        assert len(hs.submitted) == 1 and hs.deleted == []
        hs.work(op1)
        for later in [op for op, _ in hs.submitted[1:]]:
            hs.work(later)
        hs.defer = False
        stage(db, hs, monkeypatch, [changed], at=lambda: at(10))
        assert not admitted_stale(db, hs) and status(db) == "confirmed"
        assert not hs.stale(CP, "doc:a", "Alyce")

    def test_a_request_never_received_settles_lost_only_in_a_later_run(
            self, db, monkeypatch) -> None:
        hs = Async()
        hs.drop = True
        stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
        op = db.execute("SELECT operation_id, status FROM hindsight_operations").fetchone()
        assert op[1] == "submitted"                             # its own run: not proof
        hs.drop, hs.defer = False, False
        counts = stage(db, hs, monkeypatch, [item()], at=lambda: at(5))
        assert counts["lost"] == 1 and status(db) == "confirmed"

    def test_a_refusal_settles_at_once_and_a_server_error_does_not(self, db, monkeypatch) -> None:
        hs = Async()
        hs.refuse = 400
        counts = stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
        assert counts["failed"] == 1 and db.execute(
            "SELECT detail FROM hindsight_operations").fetchone()[0] == "refused: HTTP 400"
        hs.refuse = 500
        stage(db, hs, monkeypatch, [item()], at=lambda: at(5))
        assert db.execute("SELECT COUNT(*) FROM hindsight_operations WHERE status='submitted'"
                          ).fetchone()[0] == 1

    def test_failures_recorded_before_the_contract_are_tracked_again_on_upgrade(
            self, db) -> None:
        from olo.store import migrate
        db.execute("INSERT INTO hindsight_operations (operation_id, bank_id, source, submitted_at,"
                   " doc_count, prose_count, status, settled_at, detail) VALUES"
                   " ('old', ?, 's', ?, 1, 0, 'failed', ?, 'submit failed: ConnectionError')",
                   (CP, iso(0), iso(0)))
        db.commit()
        migrate(db)
        migrate(db)
        assert tuple(db.execute("SELECT status, settled_at FROM hindsight_operations").fetchone()
                     ) == ("submitted", None)


# ── M1: reconciliation forgets contradicted evidence ──────────────────────────

class TestReconciliation:
    def test_a_drifted_unconfirmed_copy_is_deleted_before_an_identical_retry(
            self, db, supervisor, monkeypatch) -> None:
        from olo.hindsight_reconcile import reconcile_bank
        supervisor.start(-60)
        hs = Async()
        hs.defer = False
        hs.next_status = "failed"
        stage(db, hs, monkeypatch, [item()], at=lambda: at(0))    # failed, the copy written
        assert outbox(db)[0] == "failed"
        hs.next_status = "completed"
        supervisor.restart(10)                                    # the failure is settled
        hs.retained[CP][-1]["tags"] = ["ent:cid_a", "ym:2024-01"]    # an older write landed last
        report = reconcile_bank(db, hs, CP, iso(20), await_commitment=False)
        assert report.drifted == ["doc:a"] and outbox(db) == ("failed", None)
        hs.calls.clear()
        stage(db, hs, monkeypatch, [item()], at=lambda: at(30))
        assert [c for c, _, _ in hs.calls] == ["delete", "retain"]

    def test_contradicted_evidence_never_authorises_a_retry_while_unsettled(
            self, db, supervisor, monkeypatch) -> None:
        from olo.hindsight_reconcile import reconcile_bank
        supervisor.start(-60)
        hs = Async()
        hs.defer = False
        hs.next_status = "failed"
        stage(db, hs, monkeypatch, [item()], at=lambda: at(0))
        hs.retained[CP][-1]["tags"] = ["ent:cid_a", "ym:2024-01"]
        reconcile_bank(db, hs, CP, iso(5), await_commitment=False)
        before = len(hs.submitted)
        counts = stage(db, hs, monkeypatch, [item()], at=lambda: at(10))
        assert len(hs.submitted) == before and counts.get("replace_waiting") == 1


# ── Budget stops ──────────────────────────────────────────────────────────────

class TestBudgetStop:
    def test_a_budget_stop_lets_a_retain_in_flight_finish_and_submits_nothing(
            self, db, monkeypatch) -> None:
        hs = Async()
        guard = Guard()
        stage(db, hs, monkeypatch, [item()], guard=guard, at=lambda: at(0))
        op = hs.submitted[0][0]
        hs.start(op)
        guard.exceeded = True
        counts = stage(db, hs, monkeypatch, [item(), item(document_id="doc:b")], guard=guard,
                       at=lambda: at(5))
        assert counts["budget_exceeded"] == 1 and hs.cancelled == []
        assert len(hs.submitted) == 1                          # nothing new
        hs.work(op)
        counts = stage(db, hs, monkeypatch, [item(), item(document_id="doc:b")], guard=guard,
                       at=lambda: at(10))
        assert counts["confirmed"] == 1 and status(db) == "confirmed" and len(hs.submitted) == 1


# ── B3: a refresh requested before a deletion never settles it ────────────────

def refresh_due(conn) -> list[tuple]:
    return [tuple(r) for r in conn.execute(
        "SELECT reason, requested_at, operations FROM hindsight_refresh_due")]


class TestMentalModels:
    def test_a_refresh_requested_before_a_deletion_in_the_same_run_never_settles_it(
            self, world, tmp_path) -> None:
        """B3: the run retires one business fact (owing a refresh, requested at once) and then
        replaces another; the refresh requested before that deletion — at the same instant —
        must not settle what the deletion owes."""
        hs = Delta()
        cfg = both_cfg(hs, tmp_path)   # written once: its file's time dates config:enforced
        owner_fact(world, "parking", "Parking is behind the shop.")
        run_business(world, SOURCE, cfg, lambda: at(0), owner="biz")
        owner_fact(world, "parking", "Parking is behind the shop.", retract=True,
                   stated_at="2026-12-10T10:00:00+00:00")
        owner_fact(world, "hours", "We open at ten.", stated_at="2026-12-10T10:00:00+00:00")
        hs.refreshed_at = iso(60)                    # every refresh reports this instant
        run_business(world, SOURCE, cfg, lambda: at(60), owner="biz")
        assert ("replaced fact:hours", None, None) in refresh_due(world)
        requested = len(hs.refreshes)
        hs.refreshed_at = iso(90)
        run_business(world, SOURCE, cfg, lambda: at(90), owner="biz")
        assert refresh_due(world), "settled by the refresh requested before the deletion"
        assert len(hs.refreshes) == requested + 2               # asked again, after it
        hs.refreshed_at = iso(120)
        run_business(world, SOURCE, cfg, lambda: at(120), owner="biz")
        assert refresh_due(world) == []

    def test_a_server_error_on_a_refresh_request_leaves_its_outcome_unknown(
            self, world, tmp_path) -> None:
        """A 5xx may come after the server recorded the request: it is polled for, never taken
        for a refusal (B2's distinction, for mental models)."""
        from olo.hindsight.client import HindsightAPIError
        hs = Delta()
        cfg = both_cfg(hs, tmp_path)   # written once: its file's time dates config:enforced
        run_business(world, SOURCE, cfg, lambda: at(0), owner="biz")
        owner_fact(world, "hours", "We open at nine and close at five on weekdays.", retract=True,
                   stated_at="2026-12-10T10:00:00+00:00")
        hs.refresh_error = HindsightAPIError("bad gateway", status_code=503)
        run_business(world, SOURCE, cfg, lambda: at(10), owner="biz")
        assert world.execute("SELECT COUNT(*) FROM hindsight_operations WHERE kind='mental_model'"
                             " AND status='submitted' AND operation_id LIKE 'intent:%'"
                             ).fetchone()[0] == 2

    def test_an_overdue_refresh_is_reported_and_holds_off_another_until_it_ends(
            self, world, tmp_path) -> None:
        """Ruling A2: Olo never cancels a refresh on timeout (Hindsight ends a stalled one
        itself); it reports it overdue and requests none beside it until it has ended."""
        hs = Delta()
        cfg = both_cfg(hs, tmp_path)   # written once: its file's time dates config:enforced
        run_business(world, SOURCE, cfg, lambda: at(0), owner="biz")
        owner_fact(world, "hours", "We open at ten.", stated_at="2026-12-10T10:00:00+00:00")
        hs.refresh_status = "processing"
        run_business(world, SOURCE, cfg, lambda: at(10), owner="biz")
        run_business(world, SOURCE, cfg, lambda: at(20), owner="biz")
        asked = len(hs.refreshes)
        assert asked > 0
        overdue = run_business(world, SOURCE, cfg, lambda: at(90), owner="biz")
        assert not any(op.startswith("refresh-") for op in hs.cancelled)
        assert overdue["business_bank"]["operations_overdue"] == asked
        run_business(world, SOURCE, cfg, lambda: at(100), owner="biz")
        assert len(hs.refreshes) == asked                       # none beside the running one
        for op in [o for o in hs.ops if o.startswith("refresh-")]:
            hs.ops[op] = "completed"                            # it ended …
        for key, model in hs.models.items():
            if key[0] == BIZ:
                model.update(content="refreshed", last_refreshed_at=iso(110))
        run_business(world, SOURCE, cfg, lambda: at(120), owner="biz")
        assert refresh_due(world) == [] and len(hs.refreshes) == asked   # … and settled it

    def test_an_owed_refresh_is_not_settled_while_a_swept_refresh_may_still_write(
            self, world, tmp_path, supervisor_world) -> None:
        """A refresh the server ran unrecorded, cancelled by a budget stop's sweep (the row
        ``_cancel_in_flight`` writes), may finish after Olo's own and overwrite it: the
        obligation is not settled until Hindsight has restarted."""
        hs = Delta()
        cfg = both_cfg(hs, tmp_path)   # written once: its file's time dates config:enforced
        run_business(world, SOURCE, cfg, lambda: at(0), owner="biz")
        owner_fact(world, "hours", "We open at nine and close at five on weekdays.", retract=True,
                   stated_at="2026-12-10T10:00:00+00:00")
        hs.refreshed_at = iso(10)
        run_business(world, SOURCE, cfg, lambda: at(10), owner="biz")     # requested
        world.execute("INSERT INTO hindsight_operations (operation_id, bank_id, source,"
                      " submitted_at, doc_count, prose_count, status, settled_at, detail, kind)"
                      " VALUES ('srv-auto', ?, '', ?, 0, 0, 'cancelled', ?,"
                      " 'usage budget exceeded: an operation olo.db did not record, cancelled',"
                      " 'server')", (BIZ, iso(12), iso(12)))
        lifecycle.stamp(world, "srv-auto")       # as the upgrade, and every cancellation, does
        world.commit()
        run_business(world, SOURCE, cfg, lambda: at(20), owner="biz")
        assert refresh_due(world), "settled while a cancelled refresh may still write"
        supervisor_world.restart(30)
        run_business(world, SOURCE, cfg, lambda: at(40), owner="biz")
        assert refresh_due(world) == []

    def test_a_retirement_held_open_keeps_its_refresh_owed_until_final(
            self, world, tmp_path, supervisor_world) -> None:
        hs = Async()
        cfg = both_cfg(hs, tmp_path)   # written once: its file's time dates config:enforced
        hs.defer = False
        run_business(world, SOURCE, cfg, lambda: at(0), owner="biz")
        hs.defer = True
        owner_fact(world, "parking", "Parking is behind the shop.")
        run_business(world, SOURCE, cfg, lambda: at(10), owner="biz")
        op = next(op for op, docs in hs.submitted if "fact:parking" in docs)
        hs.start(op)
        owner_fact(world, "parking", "Parking is behind the shop.", retract=True,
                   stated_at="2026-12-10T10:00:00+00:00")
        asked = len(hs.refreshes)
        run_business(world, SOURCE, cfg, lambda: at(80), owner="biz")   # cancelled, then retired
        run_business(world, SOURCE, cfg, lambda: at(85), owner="biz")
        held = world.execute("SELECT reason FROM hindsight_pending_retirements WHERE"
                             " document_id='fact:parking'").fetchone()
        assert held is not None, "retired outright while its retain may still write it"
        from olo.hindsight_unsettled import OPEN
        assert held[0] == OPEN
        assert refresh_due(world) and len(hs.refreshes) == asked   # owed, not requested while open
        hs.work(op)                                             # the late write lands
        supervisor_world.restart(90)
        hs.refreshed_at = iso(100)
        run_business(world, SOURCE, cfg, lambda: at(100), owner="biz")
        assert "fact:parking" not in hs.docs(BIZ)
        assert len(hs.refreshes) == asked + 2                   # requested once final
        assert all("Parking" not in i.text for i in recall_business(
            world, hs, BIZ, "parking?", enforced_config=cfg.business.enforced_config).items)


@pytest.fixture
def world(tmp_path):
    from tests.olo.memory.world import build
    conn = build(tmp_path)
    owner_fact(conn, "hours", "We open at nine and close at five on weekdays.")
    yield conn
    conn.close()


@pytest.fixture
def supervisor_world(tmp_path, world):
    """Olo's supervisor for the business stage's database, started an hour before ``T``."""
    sup = StandIn(world, tmp_path / "businesses" / "biz", BIZ)
    sup.start(-60)
    yield sup
    sup.close()
