"""An operator's reach is the executor's to enforce: one enrolled for local drafts only (a
delegated development operator) can neither approve nor execute a draft the executor would
write outside its host, whatever client it uses.

- With the Gmail writer, its approval is refused (``local_only``, recorded with its name and
  uid) and the request stays open for an operator enrolled with ``--external``; it cannot
  execute that operator's approval either, and Gmail is never called.
- Its approval of a local draft does not become a Gmail draft when the executor is switched
  to Gmail before the draft is written: the execution is refused.
- With the local outbox, it approves and executes as before.
- Operators enrolled before reach was recorded are local-only until enrolled again (fail
  closed), and the enrol command records ``--external`` only when given.
"""

from __future__ import annotations

import json
import pwd

import pytest

from olo.executor import server, store
from tests.olo.test_executor_recovery import BIZ, OPERATOR, PASS, World
from tests.olo.test_gmail_draft_writer import GmailWorld, strict_fake

pytestmark = pytest.mark.platforms("linux")

DEV, DEV_PASS = 3000, "a-delegated-development-passphrase"


@pytest.fixture()
def gmail():
    yield from strict_fake()


def _reload(world: World, drop: tuple[str, ...] = (), **changes) -> None:
    cfg = json.loads(world.cfg_path.read_text())
    cfg.update(changes)
    for key in drop:
        cfg.pop(key)
    world.cfg_path.write_text(json.dumps(cfg))
    world.cfg = server.Config.load(world.cfg_path)
    world.ex.db.close()
    world.ex = server.Executor(world.cfg)


def _with_dev(world: World) -> None:
    """A second operator, ``dev``, enrolled for local drafts only (the default)."""
    _reload(world, operator_uids=[OPERATOR, DEV])
    store.enroll(world.ex.db, BIZ, "dev", DEV_PASS, uid=DEV)


def _approve(world: World, p: dict, who: str, passphrase: str, uid: int) -> dict:
    return world.call(
        {
            "op": "approve",
            "request_id": p["request_id"],
            "action_hash": p["action_hash"],
            "operator": who,
            "passphrase": passphrase,
        },
        uid,
    )


def _refusals(world: World, rid: str) -> list[tuple]:
    return [
        tuple(r)
        for r in world.ex.db.execute(
            "SELECT actor, peer_uid FROM events WHERE event='refused' AND request_id=?",
            (rid,),
        )
    ]


def test_a_local_only_operator_cannot_authorise_a_gmail_draft(tmp_path, gmail):
    world = GmailWorld(tmp_path, gmail.api, gmail.token())
    _with_dev(world)
    p = world.propose()
    rid = p["request_id"]

    out = _approve(world, p, "dev", DEV_PASS, DEV)
    assert (out["ok"], out["code"]) == (False, "local_only")
    assert store.get(world.ex.db, rid)["state"] == "proposed"
    assert ("dev", DEV) in _refusals(world, rid)

    # The business's operator approves; the delegated one still cannot carry it out.
    assert _approve(world, p, "ops", PASS, OPERATOR)["ok"]
    out = world.call({"op": "execute", "request_id": rid}, DEV)
    assert (out["ok"], out["code"]) == (False, "local_only")
    assert gmail.creates() == 0 and store.get(world.ex.db, rid)["state"] == "approved"

    done = world.execute(rid)
    assert done["ok"] and not done["duplicate"] and gmail.creates() == 1
    assert store.get(world.ex.db, rid)["approved_by"] == "ops"


def test_a_local_approval_never_becomes_a_gmail_draft(tmp_path, gmail):
    world = GmailWorld(tmp_path, gmail.api, gmail.token())
    _reload(
        world,
        drop=("test_only_gmail_api",),
        draft_writer="local",
        operator_uids=[OPERATOR, DEV],
    )
    store.enroll(world.ex.db, BIZ, "dev", DEV_PASS, uid=DEV)

    p = world.propose()
    assert _approve(world, p, "dev", DEV_PASS, DEV)["ok"]
    world.configure(gmail.api)  # the executor now writes to Gmail

    out = world.execute(p["request_id"])  # by the business's operator, external
    assert (out["ok"], out["code"]) == (False, "local_only")
    assert "approved by dev" in out["error"]
    assert gmail.creates() == 0
    assert store.get(world.ex.db, p["request_id"])["state"] == "approved"


def test_a_local_only_operator_still_writes_local_drafts(tmp_path):
    world = World(tmp_path)
    _with_dev(world)
    p = world.propose()
    assert _approve(world, p, "dev", DEV_PASS, DEV)["ok"]
    done = world.call({"op": "execute", "request_id": p["request_id"]}, DEV)
    assert done["ok"] and not done["duplicate"]
    assert [f.name for f in world.outbox.iterdir()] == [f"{p['request_id']}.json"]
    assert store.get(world.ex.db, p["request_id"])["approved_by"] == "dev"


def test_operators_enrolled_before_reach_was_recorded_are_local_only(tmp_path):
    path = tmp_path / "exec.db"
    conn = store.connect(path)
    conn.execute("ALTER TABLE operators DROP COLUMN external")
    conn.execute(
        "INSERT INTO operators (business_id, actor, salt, key_hash, iterations,"
        " enrolled_at, uid, os_auth) VALUES (?, 'old', x'', x'', 0, ?, ?, 1)",
        (BIZ, "2026-12-01T00:00:00+00:00", OPERATOR),
    )
    conn.close()
    conn = store.connect(path)
    assert not store.external_operator(conn, BIZ, "old")
    assert not store.external_peer(conn, BIZ, OPERATOR)
    store.enroll(conn, BIZ, "old", "", uid=OPERATOR, os_auth=True, external=True)
    assert store.external_operator(conn, BIZ, "old")
    assert store.external_peer(conn, BIZ, OPERATOR)


def test_the_enrol_command_grants_external_reach_only_when_asked(tmp_path):
    from olo.executor.__main__ import main

    who = pwd.getpwnam("nobody")  # an operator's OS user is never root
    world = World(tmp_path)
    _reload(world, operator_uids=[who.pw_uid])
    world.ex.db.close()
    name = who.pw_name
    cfg = str(world.cfg_path)
    assert main(["enroll", cfg, "dev", name, "--os-auth"]) == 0
    assert main(["enroll", cfg, "biz", name, "--external", "--os-auth"]) == 0
    assert main(["enroll", cfg, "bad", name, "--os-auth", "--everything"]) == 2
    assert main(["enroll", cfg, "bad", name, "--os-auth", "--os-auth"]) == 2

    conn = store.connect(world.cfg.store)
    rows = {
        r["actor"]: (r["os_auth"], r["external"])
        for r in conn.execute("SELECT actor, os_auth, external FROM operators")
    }
    assert rows["dev"] == (1, 0) and rows["biz"] == (1, 1) and "bad" not in rows
    details = [
        r[0]
        for r in conn.execute(
            "SELECT detail FROM events WHERE event='operator_enrolled' AND actor IN"
            " ('dev','biz') ORDER BY id"
        )
    ]
    assert details[-2].endswith("local drafts only")
    assert details[-1].endswith("may authorise external actions")
