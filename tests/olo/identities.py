"""Real OS identities for the M4 action tests: throwaway users, identity switching, and one
business laid out as in production (docs/olo/m4/ACTION_BOUNDARY.md §1, §6).

Per business, four system users and a ledger group:

    owner     the ledger owner: owns the Hermes home holding olo.db, built by the real worker
              (``tests.olo.live_agent.turn``: ord-2 awaits the business's response) and
              shared read-only with the ledger group (``install.share_ledger``)
    agent     the business agent: its own Hermes home, linked to the ledger
              (``hermes olo link-ledger``) and connected to the executor's business socket
    exec      the executor (``install.provision``), reading the ledger through the ledger group
    operator  approves over the operator socket, through ``<root>/bin/olo-operator``

Every step runs in a separate process switched to its user with ``setpriv --init-groups``,
so what the kernel allows is what is tested.  Needs root; modules using this are skipped
without it, and none of it is evidence there.
"""

from __future__ import annotations

import json
import os
import pwd
import secrets
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional, Sequence

REPO = Path(__file__).resolve().parents[2]
#: The business mailbox every ledger built here comes from (``turn.business``).
MAILBOX = ("owner@biz.example", "gmail_biz")
HERMES = str(Path(sys.executable).parent / "hermes")
PLACEHOLDER = {
    "note": "test placeholder, not a credential",
    "token": "not-a-real-token",
}

#: One request to a socket, printed as JSON (an unreachable socket is reported, not raised).
CLIENT = """
import json, sys
from pathlib import Path
from olo.executor.client import ExecutorUnavailable, request
try:
    print(json.dumps(request(Path(sys.argv[1]), json.loads(sys.argv[2]))))
except ExecutorUnavailable as exc:
    print(json.dumps({"unavailable": str(exc)}))
"""

#: The ledger owner's legitimate work on ord-2 (argv: the owner's Hermes home, what): new
#: provider revisions of its Calendar event, as the worker's Calendar stage records them.
LEDGER = """
import json, sys
from datetime import UTC, datetime
from pathlib import Path
from olo.executor.ledger_view import ledger_basis
from olo.ledger import ProviderRevision, get_current_state, record
from olo.store import connect
conn = connect(Path(sys.argv[1]) / "olo" / "olo.db")
key = "gcal:owner@biz.example:ord-2"
rid = conn.execute("SELECT id FROM provider_records WHERE provider_key=?", (key,)).fetchone()[0]
if sys.argv[2] == "basis":
    print(json.dumps(ledger_basis(conn, rid)))
elif sys.argv[2] == "confirm":  # the business accepts the event at its current slot
    s = get_current_state(conn, rid)
    now = datetime.now(UTC).isoformat()
    rev = ProviderRevision(provider_key=key, contact_id=s["contact_id"], change="rescheduled",
                           source_doc_id=f"{key}@isolation-test", source_kind="calendar.event.changed",
                           occurred_at=now, slot_date=s["slot_date"], organizer="business")
    print(json.dumps(record(conn, rev, recorded_at=now).outcome))
elif sys.argv[2] == "revise":  # the event moves again, to the date in argv[3]
    s = get_current_state(conn, rid)
    now = datetime.now(UTC).isoformat()
    rev = ProviderRevision(provider_key=key, contact_id=s["contact_id"], change="response_awaited",
                           source_doc_id=f"{key}@isolation-ask-{sys.argv[3]}",
                           source_kind="calendar.event.changed", occurred_at=now,
                           slot_date=sys.argv[3], organizer="business")
    print(json.dumps(record(conn, rev, recorded_at=now).outcome))
"""

#: What a process of the business agent's user tries against the ledger (argv: olo.db).
TAMPER = """
import json, os, sqlite3, sys
db = sys.argv[1]
out = {}
def attempt(name, fn):
    try:
        fn()
        out[name] = "ok"
    except (OSError, sqlite3.Error) as exc:
        out[name] = type(exc).__name__
def write_sql():
    c = sqlite3.connect(db, timeout=2)
    c.execute("UPDATE provider_records SET provider_key=provider_key")
    c.commit()
attempt("sql_write", write_sql)
attempt("db_write", lambda: open(db, "r+b").close())
attempt("wal_write", lambda: open(db + "-wal", "r+b").close())
attempt("shm_write", lambda: open(db + "-shm", "r+b").close())
attempt("replace", lambda: os.replace(db, db + ".old"))
attempt("plant", lambda: open(os.path.join(os.path.dirname(db), "forged.db"), "x").close())
attempt("read", lambda: sqlite3.connect("file:" + db + "?mode=ro", uri=True).execute(
    "SELECT COUNT(*) FROM provider_records").fetchone())
print(json.dumps(out))
"""

#: Opens each path for reading (".py": appending; a directory: listing).
PROBE = """
import json, os, sys
out = {}
for p in sys.argv[1:]:
    try:
        if os.path.isdir(p):
            os.listdir(p)
        elif p.endswith(".py") or os.path.basename(p) in ("olo-operator", "hermes"):
            open(p, "a").close()
        else:
            open(p).read()
        out[p] = "ok"
    except OSError as exc:
        out[p] = type(exc).__name__
print(json.dumps(out))
"""


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)


def setpriv(user: pwd.struct_passwd) -> list[str]:
    return [
        "setpriv",
        f"--reuid={user.pw_uid}",
        f"--regid={user.pw_gid}",
        "--init-groups",
    ]


def env(home: Path) -> dict[str, str]:
    """A child's environment with the checkout importable (business-agent or ledger-owner code
    run from the checkout; the trusted commands never use it: they run with ``python -I``)."""
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "HERMES_HOME": str(home),
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "PYTHONPATH": str(REPO),
    }


def as_user(
    user: pwd.struct_passwd, argv: list[str], home: Path, stdin: Optional[str] = None
) -> subprocess.CompletedProcess:
    return run([*setpriv(user), *argv], env=env(home), input=stdin)


def py(user: pwd.struct_passwd, code: str, home: Path, *args: str) -> object:
    r = as_user(user, [sys.executable, "-c", code, *args], home)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def chown_tree(root: Path, uid: int, gid: int) -> None:
    for p in [root, *root.rglob("*")]:
        os.lchown(p, uid, gid)


@dataclass(frozen=True)
class Identities:
    users: dict[str, pwd.struct_passwd]
    groups: dict[str, str]  # logical name -> OS group name


@contextmanager
def identities(
    roles: Sequence[str], groups: dict[str, Sequence[str]]
) -> Iterator[Identities]:
    """System users (one per role, each with its own group) and extra groups of them; removed
    afterwards."""
    tag = secrets.token_hex(3)
    names = {r: f"olot{tag}{r}" for r in roles}
    group_names = {g: f"olot{tag}{g}" for g in groups}
    try:
        for n in names.values():
            r = run(
                [
                    "useradd",
                    "--system",
                    "--user-group",
                    "--no-create-home",
                    "--shell",
                    "/usr/sbin/nologin",
                    n,
                ]
            )
            assert r.returncode == 0, r.stderr
        for g, members in groups.items():
            assert run(["groupadd", "--system", group_names[g]]).returncode == 0
            for m in members:
                assert run(["usermod", "-aG", group_names[g], names[m]]).returncode == 0
        yield Identities({r: pwd.getpwnam(n) for r, n in names.items()}, group_names)
    finally:
        for n in names.values():
            run(["userdel", n])
            run(["groupdel", n])
        for g in group_names.values():
            run(["groupdel", g])


def stage_source(dest: Path) -> Path:
    """A root-owned copy of this checkout's runtime at *dest*, as an administrator stages a
    verified commit before installing (the installer refuses the world-writable checkout)."""
    from olo.executor.install import runtime_entries

    if dest.is_dir():
        return dest
    dest.mkdir(parents=True)
    skip = shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules")
    for entry in runtime_entries(REPO):
        if entry.is_dir():
            shutil.copytree(entry, dest / entry.name, ignore=skip)
        else:
            shutil.copy2(entry, dest / entry.name)
    for p in [dest, *dest.rglob("*")]:
        os.lchown(p, 0, 0)
        p.chmod(p.stat().st_mode & 0o755)
    return dest


def stage_fixtures(dest: Path, *modules: str) -> Path:
    """A root-owned copy at *dest* of the test *modules* (dotted, e.g. ``tests.olo.x``) and their
    packages, for a script the trusted interpreter runs: ``olo-boot`` refuses code from a tree
    others can write, as it must, and a checkout may be one (a Windows-mounted one always is)."""
    if dest.is_dir():
        return dest
    for name in modules:
        parts = name.split(".")
        for depth in range(1, len(parts)):
            package = Path(*parts[:depth], "__init__.py")
            (dest / package).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / package, dest / package)
        module = Path(*parts).with_suffix(".py")
        shutil.copy2(REPO / module, dest / module)
    for p in [dest, *dest.rglob("*")]:
        os.lchown(p, 0, 0)
        p.chmod(p.stat().st_mode & 0o755)
    return dest


def roles(key: str) -> tuple[list[str], dict[str, list[str]]]:
    """The users and the ledger group of business *key* (for ``identities``)."""
    users = [f"{key}own", f"{key}agt", f"{key}exe", f"{key}op"]
    return users, {f"{key}led": [f"{key}agt", f"{key}exe"]}


class Business:
    """One business's four identities, its ledger, its executor's layout and its agent's home."""

    def __init__(self, base: Path, ids: Identities, key: str, business_id: str) -> None:
        u = ids.users
        self.business_id = business_id
        self.owner, self.agent = u[f"{key}own"], u[f"{key}agt"]
        self.exe, self.operator = u[f"{key}exe"], u[f"{key}op"]
        self.ledger_group = ids.groups[f"{key}led"]
        self.owner_home = base / f"owner_{key}"
        self.agent_home = base / f"agent_{key}"
        self.root = base / f"exec_{key}"
        self.ledger_dir = (
            base / f"ledger_{key}"
        )  # the owner's olo/, moved out of its home
        self.ledger = self.ledger_dir / "olo.db"
        self.cfg = self.root / "executor.json"
        self.source = base / "staged-source"  # shared by the businesses of one base

    # ── the ledger owner ──────────────────────────────────────────────────
    @contextmanager
    def fresh_ledger(self, monkeypatch) -> Iterator[object]:
        """Rebuild the ledger at its fixed path, owned by the ledger owner and shared read-only
        with the ledger group; yields the loopback Hindsight, which serves until the end."""
        from hermes_cli import plugins
        from olo.executor import install
        from tests.olo.live_agent import turn

        shutil.rmtree(self.owner_home, ignore_errors=True)
        shutil.rmtree(self.ledger_dir, ignore_errors=True)
        self.owner_home.mkdir()
        monkeypatch.setenv("HERMES_HOME", str(self.owner_home))
        plugins._reset_plugin_managers_for_tests()
        with turn.business(self.owner_home) as hindsight:
            plugins._reset_plugin_managers_for_tests()
            if self.business_id != turn.BIZ:
                # Closed here, before the ledger is shared: a root connection left to the
                # garbage collector would checkpoint on close and delete the -wal and -shm
                # files the group's read-only readers need.
                with closing(sqlite3.connect(self.owner_home / "olo" / "olo.db")) as db, db:
                    db.execute(
                        "UPDATE olo_bindings SET value=? WHERE name='business_id'",
                        (self.business_id,),
                    )
            chown_tree(self.owner_home, self.owner.pw_uid, self.owner.pw_gid)
            for p in [*self.owner_home.rglob("*")]:
                if not p.is_symlink():
                    p.chmod(p.stat().st_mode & 0o700)
            self.owner_home.chmod(0o700)
            install.share_ledger(
                self.owner_home,
                self.ledger_dir,
                owner=self.owner.pw_name,
                group=self.ledger_group,
            )
            self._hindsight_for_agent()
            yield hindsight

    def _hindsight_for_agent(self) -> None:
        """The agent's recall uses the business's Hindsight tenant (port and key copied by root,
        as an operator installing the agent would)."""
        if not self.agent_home.is_dir():
            return
        for rel in (
            "hindsight_port_registry.json",
            f"businesses/{self.business_id}/.env",
        ):
            src, dst = self.owner_home / rel, self.agent_home / rel
            if not src.is_file():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.chown(dst.parent, self.agent.pw_uid, self.agent.pw_gid)
            shutil.copyfile(src, dst)
            os.chown(dst, self.agent.pw_uid, self.agent.pw_gid)
            dst.chmod(0o600)

    def owner_py(self, code: str, *args: str) -> object:
        return py(self.owner, code, self.owner_home, *args)

    def basis(self) -> str:
        return self.owner_py(LEDGER, str(self.owner_home), "basis")  # type: ignore[return-value]

    def customer_asks_again(self, date: str) -> None:
        """The event moves again, to *date*: a new provider state, which a new draft may
        answer (one draft per record and state, audit B1)."""
        asked = self.owner_py(LEDGER, str(self.owner_home), "revise", date)
        assert asked == "updated", asked

    def ord2(self) -> str:
        # Read-only and closed at once, as the business's readers do: a read-write root
        # connection that the garbage collector closes later would checkpoint and delete the
        # shared ledger's -wal and -shm files, and the executor could no longer read it.
        with closing(sqlite3.connect(self.ledger.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(
                "SELECT id FROM provider_records WHERE provider_key=?",
                ("gcal:owner@biz.example:ord-2",),
            ).fetchone()[0]

    # ── the executor ─────────────────────────────────────────────────────
    def provision(self, *, ttl: int = 900) -> None:
        from olo.executor import install

        install.provision(
            self.root,
            self.business_id,
            exec_user=self.exe.pw_name,
            agent_user=self.agent.pw_name,
            operator_users=[self.operator.pw_name],
            operator_group=self.operator.pw_name,
            ledger=self.ledger,
            outbox=True,
            approval_ttl_seconds=ttl,
            source=stage_source(self.source),
            mailbox=MAILBOX,
        )
        cred = self.root / "credentials" / "gmail_compose.json"
        cred.write_text(json.dumps(PLACEHOLDER), encoding="utf-8")
        os.chown(cred, self.exe.pw_uid, self.exe.pw_gid)
        cred.chmod(0o600)

    def enroll(self, operator: str, passphrase: str) -> None:
        from olo.executor import install

        r = run(
            [
                *setpriv(self.exe),
                *install.launch_argv(
                    self.root, "enroll", str(self.cfg), operator, self.operator.pw_name
                ),
            ],
            input=passphrase + "\n",
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
        assert r.returncode == 0, r.stderr

    @property
    def sock(self) -> Path:
        return self.root / "run" / "executor.sock"

    @property
    def op_sock(self) -> Path:
        return self.root / "op" / "operator.sock"

    @property
    def operator_cmd(self) -> str:
        return str(self.root / "bin" / "olo-operator")

    def outbox(self) -> list[Path]:
        return sorted((self.root / "state" / "outbox").glob("*.json"))

    def exec_db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.root / "state" / "exec.db", timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def state(self, request_id: str) -> str:
        with self.exec_db() as db:
            return db.execute(
                "SELECT state FROM requests WHERE request_id=?", (request_id,)
            ).fetchone()[0]

    # ── the business agent ───────────────────────────────────────────────
    def link_agent(self) -> None:
        """The agent's own Hermes home: the Olo plugin, linked to the ledger (which restricts the
        profile) and connected to the executor, each step as the agent's user."""
        import hermes_yaml as yaml

        h = self.agent_home
        h.mkdir()
        shutil.copytree(
            REPO / "olo" / "hermes_plugin",
            h / "plugins" / "olo",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        (h / "config.yaml").write_text(
            yaml.safe_dump({"plugins": {"enabled": ["olo"]}}), encoding="utf-8"
        )
        chown_tree(h, self.agent.pw_uid, self.agent.pw_gid)
        h.chmod(0o700)
        self._hindsight_for_agent()
        for argv in (
            ["olo", "link-ledger", str(self.ledger)],
            ["olo", "actions", "connect", "--socket", str(self.sock)],
        ):
            r = as_user(self.agent, [HERMES, *argv], h)
            assert r.returncode == 0, r.stdout + r.stderr

    def agent_call(self, payload: dict, sock: Optional[Path] = None) -> dict:
        """A request as any process of the business agent's user could send it."""
        return py(  # type: ignore[return-value]
            self.agent,
            CLIENT,
            self.agent_home,
            str(sock or self.sock),
            json.dumps({"business_id": self.business_id, **payload}),
        )

    def operator_call(self, payload: dict, sock: Optional[Path] = None) -> dict:
        """A request as a process of the operator's user, from the root-owned code copy."""
        from olo.executor import install

        r = run(
            [
                *setpriv(self.operator),
                str(install.trusted_python(self.root)),
                "-c",
                CLIENT,
                str(sock or self.op_sock),
                json.dumps({"business_id": self.business_id, **payload}),
            ],
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        )
        assert r.returncode == 0, r.stderr[-3000:]
        return json.loads(r.stdout.strip().splitlines()[-1])
