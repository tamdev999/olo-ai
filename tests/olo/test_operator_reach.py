"""An operator's reach is the executor's to enforce, action by action: an operator may
authorise outside its host only the actions it was enrolled for by name (``store.GRANTS``),
and a delegated operator (one deciding for the business's owner) only on an executor
configured as a test executor, whatever client it uses.

- With the Gmail writer, an approval by an operator without ``gmail.draft`` is refused
  (``local_only``, recorded with its name and uid) and the request stays open for one with
  it; that operator cannot execute another's approval either, and Gmail is never called.
- Its approval of a local draft does not become a Gmail draft when the executor is switched
  to Gmail before the draft is written: the execution is refused.
- With the local outbox, it approves and executes as before.
- A delegated operator granted ``gmail.draft`` authorises Gmail drafts on a test executor;
  on any other executor it is local only, and its approval given on a test executor is not
  carried out there.
- Operators enrolled before reach was recorded are local-only until enrolled again (fail
  closed); one enrolled with the earlier ``external`` flag keeps the one action it allowed,
  ``gmail.draft``, recorded as an event; the enrol command records only the grants it is
  given, refuses any other action, and refuses a delegated grant outside a test executor.
"""

from __future__ import annotations

import json
import pwd

import pytest

from olo.executor import config, server, store
from tests.olo.test_executor_recovery import BIZ, OPERATOR, PASS, World
from tests.olo.test_gmail_draft_writer import GmailWorld, strict_fake

pytestmark = pytest.mark.platforms("linux")

DEV, DEV_PASS = 3000, "a-delegated-development-passphrase"
DRAFTS = frozenset({"gmail.draft"})


@pytest.fixture()
def gmail():
    yield from strict_fake()


def _reload(world: World, drop: tuple[str, ...] = (), **changes) -> None:
    cfg = json.loads(world.cfg_path.read_text())
    cfg.update(changes)
    for key in drop:
        cfg.pop(key)
    world.cfg_path.write_text(json.dumps(cfg))
    world.cfg = config.Config.load(world.cfg_path)
    world.ex.db.close()
    world.ex = server.Executor(world.cfg)


def _with_dev(world: World, **enrolment) -> None:
    """A second operator, ``dev``: local drafts only unless *enrolment* says otherwise."""
    _reload(world, operator_uids=[OPERATOR, DEV])
    store.enroll(world.ex.db, BIZ, "dev", DEV_PASS, uid=DEV, **enrolment)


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


def test_an_operator_without_the_grant_cannot_authorise_a_gmail_draft(tmp_path, gmail):
    world = GmailWorld(tmp_path, gmail.api, gmail.token())
    _with_dev(world)
    p = world.propose()
    rid = p["request_id"]

    out = _approve(world, p, "dev", DEV_PASS, DEV)
    assert (out["ok"], out["code"]) == (False, "local_only")
    assert store.get(world.ex.db, rid)["state"] == "proposed"
    assert ("dev", DEV) in _refusals(world, rid)

    # The business's operator approves; the other one still cannot carry it out.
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

    out = world.execute(p["request_id"])  # by the business's operator, who may
    assert (out["ok"], out["code"]) == (False, "local_only")
    assert "dev, who approved it" in out["error"]
    assert gmail.creates() == 0
    assert store.get(world.ex.db, p["request_id"])["state"] == "approved"


def test_an_operator_without_a_grant_still_writes_local_drafts(tmp_path):
    world = World(tmp_path)
    _with_dev(world)
    p = world.propose()
    assert _approve(world, p, "dev", DEV_PASS, DEV)["ok"]
    done = world.call({"op": "execute", "request_id": p["request_id"]}, DEV)
    assert done["ok"] and not done["duplicate"]
    assert [f.name for f in world.outbox.iterdir()] == [f"{p['request_id']}.json"]
    assert store.get(world.ex.db, p["request_id"])["approved_by"] == "dev"


def test_a_delegated_operator_authorises_gmail_drafts_on_a_test_executor_only(
    tmp_path, gmail
):
    world = GmailWorld(tmp_path, gmail.api, gmail.token())
    _with_dev(world, reach=DRAFTS, delegated=True)
    p = world.propose()
    rid = p["request_id"]

    out = _approve(world, p, "dev", DEV_PASS, DEV)  # not a test executor
    assert (out["ok"], out["code"]) == (False, "local_only")
    assert "test executor" in out["error"] and ("dev", DEV) in _refusals(world, rid)

    _reload(world, test_executor=True)
    assert _approve(world, p, "dev", DEV_PASS, DEV)["ok"]

    _reload(world, test_executor=False)  # its approval is not carried out elsewhere
    out = world.execute(rid)  # even by the business's own operator
    assert (out["ok"], out["code"]) == (False, "local_only")
    assert gmail.creates() == 0 and store.get(world.ex.db, rid)["state"] == "approved"

    _reload(world, test_executor=True)
    done = world.call({"op": "execute", "request_id": rid}, DEV)
    assert done["ok"] and not done["duplicate"] and gmail.creates() == 1
    assert store.get(world.ex.db, rid)["approved_by"] == "dev"


def test_a_test_executor_is_declared_explicitly(tmp_path):
    world = World(tmp_path)
    assert not world.cfg.test_executor
    with pytest.raises(ValueError):
        _reload(world, test_executor="yes")


def _old_store(tmp_path, external: bool):
    """A store as an earlier release left it: no reach, and the ``external`` flag if
    *external*; operator ``old`` (flag set) and ``plain`` (not)."""
    path = tmp_path / "exec.db"
    conn = store.connect(path)
    conn.execute("ALTER TABLE operators DROP COLUMN reach")
    conn.execute("ALTER TABLE operators DROP COLUMN delegated")
    if external:
        conn.execute(
            "ALTER TABLE operators ADD COLUMN external INTEGER NOT NULL DEFAULT 0"
        )
    for actor, uid, flag in (("old", OPERATOR, 1), ("plain", DEV, 0)):
        conn.execute(
            "INSERT INTO operators (business_id, actor, salt, key_hash, iterations,"
            " enrolled_at, uid, os_auth) VALUES (?, ?, x'', x'', 0, ?, ?, 1)",
            (BIZ, actor, "2026-12-01T00:00:00+00:00", uid),
        )
        if external:
            conn.execute("UPDATE operators SET external=? WHERE actor=?", (flag, actor))
    conn.close()
    return path


def test_operators_enrolled_before_reach_was_recorded_are_local_only(tmp_path):
    conn = store.connect(_old_store(tmp_path, external=False))
    for actor in ("old", "plain"):
        assert store.operator_reach(conn, BIZ, actor) == store.Reach(frozenset(), False)
    assert store.peer_reach(conn, BIZ, OPERATOR) == [store.Reach(frozenset(), False)]
    store.enroll(conn, BIZ, "old", "", uid=OPERATOR, os_auth=True, reach=DRAFTS)
    assert store.operator_reach(conn, BIZ, "old").allows(
        "gmail.draft", test_executor=False
    )


def test_an_operator_enrolled_with_the_earlier_external_flag_keeps_gmail_drafts_only(
    tmp_path,
):
    conn = store.connect(_old_store(tmp_path, external=True))
    columns = {r[1] for r in conn.execute("PRAGMA table_info(operators)")}
    assert "external" not in columns
    assert store.operator_reach(conn, BIZ, "old") == store.Reach(DRAFTS, False)
    assert store.operator_reach(conn, BIZ, "plain") == store.Reach(frozenset(), False)
    moved = conn.execute(
        "SELECT actor, detail FROM events WHERE event='operator_reach'"
    ).fetchall()
    assert [(r["actor"], r["detail"].endswith("gmail.draft")) for r in moved] == [
        ("old", True)
    ]
    conn.close()
    conn = store.connect(tmp_path / "exec.db")  # opened again: nothing moves twice
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM events WHERE event='operator_reach'"
        ).fetchone()[0]
        == 1
    )


def test_a_grant_names_one_known_action(tmp_path):
    world = World(tmp_path)
    with pytest.raises(ValueError):
        store.enroll(
            world.ex.db,
            BIZ,
            "x",
            "",
            uid=OPERATOR,
            os_auth=True,
            reach=frozenset({"gmail.delete"}),
        )
    assert store.operator_reach(world.ex.db, BIZ, "x") is None


def _enrolled(world: World) -> dict:
    conn = store.connect(world.cfg.store)
    rows = {
        r["actor"]: (r["os_auth"], r["reach"], r["delegated"])
        for r in conn.execute("SELECT actor, os_auth, reach, delegated FROM operators")
    }
    details = {
        r["actor"]: r["detail"]
        for r in conn.execute(
            "SELECT actor, detail FROM events WHERE event='operator_enrolled' ORDER BY id"
        )
    }
    conn.close()
    return {a: (*rows[a], details[a]) for a in rows}


def test_the_enrol_command_records_only_the_grants_it_is_given(tmp_path):
    from olo.executor.__main__ import main

    who = pwd.getpwnam("nobody")  # an operator's OS user is never root
    world = World(tmp_path)
    _reload(world, operator_uids=[who.pw_uid])
    world.ex.db.close()
    name, cfg = who.pw_name, str(world.cfg_path)
    assert main(["enroll", cfg, "dev", name, "--os-auth"]) == 0
    assert main(["enroll", cfg, "biz", name, "--may=gmail.draft", "--os-auth"]) == 0
    for bad in (
        ["--os-auth", "--may=gmail.delete"],  # no such grant
        ["--os-auth", "--external"],  # the earlier flag
        ["--os-auth", "--os-auth"],
        ["--os-auth", "--delegated", "--may=gmail.draft"],  # not a test executor
    ):
        assert main(["enroll", cfg, "bad", name, *bad]) == 2

    rows = _enrolled(world)
    assert "bad" not in rows
    assert rows["dev"][:3] == (1, "", 0) and rows["dev"][3].endswith(
        "local drafts only"
    )
    assert rows["biz"][:3] == (1, "gmail.draft", 0)
    assert rows["biz"][3].endswith("may authorise gmail.draft")


def test_the_enrol_command_records_a_delegated_operator_on_a_test_executor(tmp_path):
    from olo.executor.__main__ import main

    who = pwd.getpwnam("nobody")
    world = World(tmp_path)
    _reload(world, operator_uids=[who.pw_uid], test_executor=True)
    world.ex.db.close()
    args = ["enroll", str(world.cfg_path), "dev", who.pw_name]
    assert main([*args, "--os-auth", "--delegated", "--may=gmail.draft"]) == 0
    os_auth, reach, delegated, detail = _enrolled(world)["dev"]
    assert (os_auth, reach, delegated) == (1, "gmail.draft", 1)
    assert "may authorise gmail.draft; delegated" in detail
