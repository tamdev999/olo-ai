"""The executor turns one approved action into one draft, says truthfully what happened, and
recovers from being killed at any point (independent audit V3, V4).

Before the fix:
- V3: ``LocalOutbox.create`` opened the final file before writing it, so a failed or interrupted
  write left an empty or partial draft, and ``find`` took the file's existence as the draft: the
  retry reported ``executed`` over an empty file;
- V4: a request left ``claimed`` with its draft already written was refused (``EXPIRED`` or
  ``STALE``) by the retry, which checked the approval and the ledger before looking for the
  draft: a draft that exists, recorded as never made.

Each crash is real: the executor runs in a child process that calls ``os._exit`` at the
boundary (no cleanup runs), then a new executor starts on the same store and outbox, as systemd
restarts it.  These run under any uid; the same recovery under separate Linux users and systemd
is in test_executor_isolation.py and test_operator_service.py.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from olo.executor import config, server, store
from tests.olo import executor_fixture

pytestmark = pytest.mark.platforms("linux")

ROOT = Path(__file__).resolve().parents[2]
AGENT, OPERATOR = 1000, 2000
PASS = "correct-horse-battery"
BIZ = "acme"
#: The business calendar the world's events are on.
CALENDAR = "owner@biz.example"


def provider_key(event: str) -> str:
    """The provider key of the business's Calendar event *event*."""
    return f"gcal:{CALENDAR}:{event}"


class World:
    """One business: its ledger (one provider record per Calendar event in *keys*), and its
    executor's store and outbox."""

    def __init__(self, tmp: Path, keys: tuple[str, ...] = ("ord-1",)) -> None:
        from olo.adapters.contacts import create_verified_contact, migrate_contacts
        from olo.ledger import migrate as migrate_ledger
        from olo.store import migrate as migrate_store

        self.tmp = tmp
        self.ledger = tmp / "olo.db"
        conn = sqlite3.connect(self.ledger, isolation_level=None)
        conn.row_factory = sqlite3.Row
        migrate_store(conn)
        migrate_contacts(conn)
        migrate_ledger(conn)
        conn.execute(
            "INSERT INTO olo_bindings VALUES ('business_id', ?, '2026-12-01T00:00:00Z')",
            (BIZ,),
        )
        self.contact = create_verified_contact(
            "Alice", "Acme", [("email", "alice@example.com")], conn, "test"
        )
        conn.close()
        self.commitments = [self._commitment(key) for key in keys]
        (tmp / "state" / "outbox").mkdir(parents=True)
        self.cfg_path = tmp / "executor.json"
        self.cfg_path.write_text(
            json.dumps(
                {
                    "business_id": BIZ,
                    "allowed_uids": [AGENT],
                    "operator_uids": [OPERATOR],
                    "socket": str(tmp / "run" / "b.sock"),
                    "operator_socket": str(tmp / "op" / "o.sock"),
                    "ledger": str(self.ledger),
                    "store": str(tmp / "state" / "exec.db"),
                    "outbox": str(tmp / "state" / "outbox"),
                    "approval_ttl_seconds": 600,
                }
            )
        )
        self.cfg = config.Config.load(self.cfg_path)
        executor_fixture.install()
        self.ex = server.Executor(self.cfg)
        # The business's own operator: it may also authorise the Gmail writer's drafts
        # (the worlds built on this one select it).
        store.enroll(
            self.ex.db, BIZ, "ops", PASS, uid=OPERATOR, reach=frozenset({"gmail.draft"})
        )

    def _revision(
        self, event: str, change: str, slot_date: str, hour: int, doc: str = ""
    ):
        """One provider revision of the business's Calendar event *event*, recorded as the
        worker's Calendar stage records it (``olo.ledger.record``)."""
        from olo.ledger import OutcomeKind, ProviderRevision, record

        conn = sqlite3.connect(self.ledger, isolation_level=None)
        conn.row_factory = sqlite3.Row
        at = f"2026-12-01T{hour:02d}:00:00+00:00"
        key = provider_key(event)
        try:
            done = record(
                conn,
                ProviderRevision(
                    provider_key=key,
                    contact_id=self.contact,
                    change=change,
                    source_doc_id=doc or f"{key}@{at}",
                    source_kind="calendar.event.changed",
                    occurred_at=at,
                    slot_date=slot_date,
                    organizer="counterparty",
                ),
                recorded_at=at,
            )
        finally:
            conn.close()
        assert done.outcome in (OutcomeKind.CREATED, OutcomeKind.UPDATED), done.message
        return done

    def _commitment(self, event: str) -> str:
        """The event held on the 10th, then moved by the customer to the 12th: it awaits the
        business's response."""
        done = self._revision(event, "scheduled", "2026-12-10", 10)
        self._revision(event, "response_awaited", "2026-12-12", 11)
        return done.record_id

    def revise_ledger(self, event: str = "ord-1") -> None:
        """A legitimate update: the customer moves the event again."""
        self._revision(event, "response_awaited", "2026-12-14", 12)

    # ── requests over handle(), as the sockets deliver them ─────────────────
    def call(self, payload: dict, uid: int = OPERATOR) -> dict:
        role = server.BUSINESS if uid == AGENT else server.OPERATOR
        return self.ex.handle(
            json.dumps({"business_id": BIZ, **payload}).encode(), uid, role
        )

    def propose(self, n: int = 0) -> dict:
        return self.call(
            {
                "op": "fixture_propose",
                "commitment_id": self.commitments[n],
                "subject": "Re: your delivery",
                "body": "Sure, the 12th works.",
            },
            AGENT,
        )

    def approved(self, n: int = 0) -> tuple[str, str]:
        p = self.propose(n)
        assert self.call(
            {
                "op": "approve",
                "request_id": p["request_id"],
                "action_hash": p["action_hash"],
                "operator": "ops",
                "passphrase": PASS,
            }
        )["ok"]
        return p["request_id"], p["action_hash"]

    def execute(self, rid: str) -> dict:
        return self.call({"op": "execute", "request_id": rid})

    def status(self, rid: str) -> dict:
        return self.call({"op": "status", "request_id": rid})

    def expire(self, rid: str) -> None:
        """The approval's time passes (the store's clock, not a sleep)."""
        self.ex.db.execute(
            "UPDATE requests SET expires_at='2020-01-01T00:00:00+00:00'"
            " WHERE request_id=?",
            (rid,),
        )

    def restart(self) -> dict:
        self.ex.db.close()
        self.ex = server.Executor(self.cfg)
        return self.ex.reconcile()

    def crash(self, rid: str, at: str) -> int:
        """``execute`` in a child executor killed (``os._exit``) at *at*; its exit status."""
        self.ex.db.close()
        done = subprocess.run(
            [sys.executable, "-c", CHILD, str(self.cfg_path), rid, at],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,  # the exit status is the result: 70 when killed at *at*
        )
        self.ex = server.Executor(self.cfg)
        return done.returncode

    # ── what is there ──────────────────────────────────────────────────────
    @property
    def outbox(self) -> Path:
        return self.tmp / "state" / "outbox"

    def drafts(self) -> list[Path]:
        return sorted(self.outbox.glob("req_*.json"))

    def temporaries(self) -> list[Path]:
        return sorted(self.outbox.glob(".*"))

    def valid(self, rid: str, digest: str) -> bool:
        from olo.executor.protocol import canonical_json
        import hashlib

        try:
            d = json.loads((self.outbox / f"{rid}.json").read_text())
        except (OSError, ValueError):
            return False
        action = {
            k: v
            for k, v in d.items()
            if k not in ("idempotency_key", "sent", "action_hash")
        }
        return (
            d.get("idempotency_key") == rid
            and d.get("sent") is False
            and hashlib.sha256(canonical_json(action).encode()).hexdigest() == digest
        )

    def events(self, rid: str) -> list[tuple[str, str]]:
        return [(e["event"], e["detail"]) for e in self.status(rid)["history"]]


#: A child executor that dies at one boundary of ``execute``.  It changes nothing but when the
#: process ends: ``os._exit`` runs no cleanup, like SIGKILL.
CHILD = r"""
import json, os, sys
from pathlib import Path
from olo.executor import config, server, store
cfg_path, rid, at = sys.argv[1:4]
cfg = config.Config.load(Path(cfg_path))
ex = server.Executor(cfg)
real = {n: getattr(os, n) for n in ("open", "write", "fsync", "link")}
def mine(p):
    return rid in str(p)
def fd_path(fd):
    return os.readlink(f"/proc/self/fd/{fd}")
def die():
    os._exit(70)
if at == "before_create":
    os.open = lambda p, *a, **k: die() if mine(p) else real["open"](p, *a, **k)
elif at == "mid_write":
    def write(fd, data):
        if mine(fd_path(fd)):
            real["write"](fd, bytes(data)[: len(data) // 2]); die()
        return real["write"](fd, data)
    os.write = write
elif at == "fsync":
    os.fsync = lambda fd: die() if mine(fd_path(fd)) else real["fsync"](fd)
elif at == "published":
    def link(src, dst, *a, **k):
        real["link"](src, dst, *a, **k); die()
    os.link = link
elif at == "recorded":
    set_state = store.set_state
    def record(conn, request_id, state, **kw):
        if state == "executed":
            die()
        return set_state(conn, request_id, state, **kw)
    store.set_state = record
reply = ex.handle(json.dumps({"op": "execute", "business_id": cfg.business_id,
                              "request_id": rid}).encode(), 2000, server.OPERATOR)
print(json.dumps(reply))
"""


@pytest.fixture()
def world(tmp_path) -> World:
    return World(tmp_path)


# ── V3: a draft is published whole, or not at all ──────────────────────────────────────────


@pytest.mark.parametrize("fault", ["write", "fsync", "link"])
def test_a_failed_write_publishes_nothing_and_the_retry_writes_the_draft(
    world: World, monkeypatch, fault: str
) -> None:
    rid, digest = world.approved()
    calls = {"n": 0}
    real = getattr(os, fault)

    def fail(*args, **kw):
        calls["n"] += 1
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, fault, fail)
    if fault == "write":  # the old code wrote through json.dump, not os.write
        monkeypatch.setattr("json.dump", fail)
    failed = world.execute(rid)
    monkeypatch.setattr(os, fault, real)
    monkeypatch.undo()
    assert calls["n"] and failed["code"] == "write_failed"
    assert world.drafts() == [] and world.temporaries() == []
    assert (
        world.status(rid)["state"] == "claimed"
    )  # the approval stands; retry is allowed
    done = world.execute(rid)
    assert done["ok"] and not done["recovered"] and world.valid(rid, digest)
    assert len(world.drafts()) == 1


@pytest.mark.parametrize(
    "stored",
    [
        b"",  # what the old create left on ENOSPC
        b'{"idempotency_key": "',  # cut off mid-write
        b"not json at all",
    ],
)
def test_an_incomplete_draft_is_never_taken_for_the_executed_one(
    world: World, stored
) -> None:
    rid, _ = world.approved()
    world.ex.db.execute(
        "UPDATE requests SET state='claimed' WHERE request_id=?", (rid,)
    )
    (world.outbox / f"{rid}.json").write_bytes(stored)
    reply = world.execute(rid)
    assert not reply["ok"] and reply["code"] == "reconciliation_required"
    st = world.status(rid)
    assert (
        st["state"] == "reconciliation_required" and "not complete JSON" in st["result"]
    )
    assert (
        world.outbox / f"{rid}.json"
    ).read_bytes() == stored  # left for the operator
    again = world.execute(rid)
    assert not again["ok"] and again["code"] == "reconciliation_required"
    assert ("executed", "adopted") not in world.events(rid)


def test_a_different_draft_under_the_requests_name_is_not_adopted(world: World) -> None:
    rid, digest = world.approved()
    world.ex.db.execute(
        "UPDATE requests SET state='claimed' WHERE request_id=?", (rid,)
    )
    from olo.executor.outbox import draft_bytes

    action = json.loads(
        world.ex.db.execute(
            "SELECT action_json FROM requests WHERE request_id=?", (rid,)
        ).fetchone()[0]
    )
    (world.outbox / f"{rid}.json").write_bytes(
        draft_bytes(rid, {**action, "body": "We cancelled your order."}, digest)
    )
    reply = world.execute(rid)
    assert reply["code"] == "reconciliation_required"
    assert "not the approved action" in world.status(rid)["result"]


def test_a_symlink_in_the_drafts_place_is_not_followed(world: World, tmp_path) -> None:
    rid, digest = world.approved()
    world.ex.db.execute(
        "UPDATE requests SET state='claimed' WHERE request_id=?", (rid,)
    )
    elsewhere = tmp_path / "elsewhere.json"
    from olo.executor.outbox import draft_bytes

    action = json.loads(
        world.ex.db.execute(
            "SELECT action_json FROM requests WHERE request_id=?", (rid,)
        ).fetchone()[0]
    )
    elsewhere.write_bytes(draft_bytes(rid, action, digest))  # even the right content
    (world.outbox / f"{rid}.json").symlink_to(elsewhere)
    assert world.execute(rid)["code"] == "reconciliation_required"


def test_concurrent_writers_publish_one_draft(tmp_path) -> None:
    from olo.executor.outbox import LocalOutbox

    action = {"request_id": "req_" + "a" * 32, "body": "x"}
    outbox = tmp_path / "outbox"
    outbox.mkdir()
    box = LocalOutbox(outbox)
    barrier = threading.Barrier(8)
    results: list = []

    def write() -> None:
        barrier.wait()
        results.append(box.create(action["request_id"], action))

    threads = [threading.Thread(target=write) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8 and {r.state for r in results} == {"valid"}
    assert sum(not r.adopted for r in results) == 1  # one wrote; seven adopted it
    assert [p.name for p in outbox.iterdir()] == [f"{action['request_id']}.json"]


def test_simultaneous_executes_of_one_request_write_one_draft(world: World) -> None:
    rid, digest = world.approved()
    world.ex.db.close()
    barrier = threading.Barrier(4)
    replies: list = []

    def execute() -> None:
        ex = server.Executor(
            world.cfg
        )  # each its own connection, as separate processes
        barrier.wait()
        replies.append(
            ex.handle(
                json.dumps(
                    {"op": "execute", "business_id": BIZ, "request_id": rid}
                ).encode(),
                OPERATOR,
                server.OPERATOR,
            )
        )
        ex.db.close()

    threads = [threading.Thread(target=execute) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    world.ex = server.Executor(world.cfg)
    assert all(r["ok"] for r in replies)
    assert sum(not r["duplicate"] for r in replies) == 1
    assert len(world.drafts()) == 1 and world.valid(rid, digest)
    assert [e for e, _ in world.events(rid)].count("executed") == 1


# ── V4 and crash points: killed at each boundary, then restarted ───────────────────────────


@pytest.mark.parametrize("at", ["before_create", "mid_write", "fsync"])
def test_killed_before_the_draft_is_published(world: World, at: str) -> None:
    rid, digest = world.approved()
    assert world.crash(rid, at) == 70
    assert world.drafts() == []  # nothing published, whatever was half-written
    settled = world.restart()
    assert world.temporaries() == [] and settled.get("pending") == 1
    st = world.status(rid)
    assert st["state"] == "claimed"  # no draft: still subject to the approval
    done = world.execute(rid)
    assert done["ok"] and not done["recovered"] and world.valid(rid, digest)
    assert len(world.drafts()) == 1


def test_killed_before_publishing_and_then_expired_is_refused_with_nothing_written(
    world: World,
) -> None:
    rid, _ = world.approved()
    assert world.crash(rid, "before_create") == 70
    world.restart()
    world.expire(rid)
    reply = world.execute(rid)
    assert reply["code"] == "expired" and world.drafts() == []
    assert world.status(rid)["state"] == "refused"


@pytest.mark.parametrize("at", ["published", "recorded"])
@pytest.mark.parametrize("then", ["nothing", "expired", "ledger_revised", "both"])
def test_killed_after_the_draft_exists_it_is_recovered_never_refused(
    world: World, at: str, then: str
) -> None:
    rid, digest = world.approved()
    assert world.crash(rid, at) == 70
    assert world.valid(rid, digest) and world.status(rid)["state"] == "claimed"
    if then in ("expired", "both"):
        world.expire(rid)
    if then in ("ledger_revised", "both"):
        world.revise_ledger()
    settled = world.restart()  # the executor settles it before serving anyone
    assert settled.get("recovered") == 1 and world.temporaries() == []
    st = world.status(rid)
    assert st["state"] == "executed" and st["result"] == f"local:{rid}"
    assert ("executed", "recovered") in world.events(rid)
    again = world.execute(rid)  # an operator retrying after a lost reply
    assert again["ok"] and again["duplicate"] and again["draft_id"] == f"local:{rid}"
    assert len(world.drafts()) == 1 and world.valid(rid, digest)
    assert not [e for e, _ in world.events(rid) if e == "refused"]


def test_a_claimed_request_recovered_by_execute_without_a_restart(world: World) -> None:
    """The same, settled by the operator's next ``execute`` (no restart in between)."""
    rid, digest = world.approved()
    assert world.crash(rid, "recorded") == 70
    world.expire(rid)
    world.revise_ledger()
    reply = world.execute(rid)
    assert world.valid(rid, digest)
    assert reply["ok"] and reply["recovered"] and not reply["duplicate"]
    assert world.status(rid)["state"] == "executed" and len(world.drafts()) == 1


def test_an_unreadable_outbox_leaves_the_outcome_open(
    world: World, monkeypatch
) -> None:
    rid, _ = world.approved()
    world.ex.db.execute(
        "UPDATE requests SET state='claimed' WHERE request_id=?", (rid,)
    )
    real_open = os.open

    def unreadable(path, *a, **kw):
        if rid in str(path):
            raise OSError(5, "Input/output error")
        return real_open(path, *a, **kw)

    monkeypatch.setattr(os, "open", unreadable)
    reply = world.execute(rid)
    monkeypatch.undo()
    assert reply["code"] == "reconciliation_required" and world.drafts() == []
    assert "unknown" in world.status(rid)["result"]


def test_an_old_store_gains_the_reconciliation_state(tmp_path) -> None:
    path = tmp_path / "exec.db"
    old = sqlite3.connect(path)
    old.executescript(
        store._DDL.replace(
            ",\n                                               "
            "'reconciliation_required'",
            "",
        )
    )
    old.execute(
        "INSERT INTO requests VALUES ('req_x','acme','{}','h','b','claimed','t',"
        "NULL,NULL,NULL,NULL,'t')"
    )
    old.commit()
    old.close()
    conn = store.connect(path)
    assert conn.execute("SELECT state FROM requests").fetchall()[0][0] == "claimed"
    assert store.set_state(
        conn, "req_x", "reconciliation_required", expect=("claimed",)
    )
    conn.close()


# ── bounds on what the business side can make the executor hold ────────────────────────────


def test_open_proposals_are_capped(tmp_path, monkeypatch) -> None:
    world = World(tmp_path, keys=("ord-1", "ord-2", "ord-3"))
    monkeypatch.setattr(store, "MAX_OPEN_PROPOSALS", 2)
    assert world.propose(0)["ok"] and world.propose(1)["ok"]
    assert world.propose(2)["code"] == "too_many_proposals"
    # A revision replaces its commitment's open proposal: the queue does not grow.
    revised = world.propose(0)
    assert revised["ok"] and len(revised["superseded"]) == 1
    # A decision frees a place.
    world.call(
        {
            "op": "reject",
            "request_id": revised["request_id"],
            "operator": "ops",
            "passphrase": PASS,
            "reason": "not now",
        }
    )
    assert world.propose(2)["ok"]


def test_proposals_per_hour_are_capped_and_refusals_logged_once(world: World) -> None:
    for _ in range(store.MAX_PROPOSALS_PER_HOUR):
        assert world.propose()["ok"]
    for _ in range(50):
        assert world.propose()["code"] == "too_many_proposals"
    for _ in range(50):
        assert world.call({"op": "approve"}, AGENT)["code"] == "bad_request"
    logged = dict(
        world.ex.db.execute(
            "SELECT event, COUNT(*) FROM events WHERE event IN ('proposal_limit','request_refused')"
            " GROUP BY event"
        ).fetchall()
    )
    assert logged == {"proposal_limit": 1, "request_refused": 1}


def test_operator_refusals_are_all_logged(world: World) -> None:
    """Throttling is for the business side: every operator refusal stays on record."""
    for _ in range(3):
        world.call({"op": "approve"})
    assert (
        world.ex.db.execute(
            "SELECT COUNT(*) FROM events WHERE event='request_refused'"
        ).fetchone()[0]
        == 3
    )
