"""Hindsight supervision (olo.hindsight_service, post-audit batch 4).

The decision table runs against real child processes (a sleeping Python
stands in for the server; the probe is injected), so process identity,
termination and restarts are real on every host.  On POSIX the whole loop
also runs against a stand-in ``hindsight-api`` executable over HTTP.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest

from hermes_cli.process_identity import worker_birth
from olo.hindsight import lifecycle
from olo.hindsight_service import (
    IDENTIFIED,
    OTHER,
    Probe,
    ServiceSpec,
    configure,
    load_spec,
    migrate,
    probe,
    service_status,
    _alive,
    start,
    stop,
    supervise_once,
)
from olo.store import connect
from olo.store import migrate as migrate_store
from tests.waiting import wait_until

T0 = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "olo.db")
    migrate_store(c)
    migrate(c)
    yield c
    c.close()


@pytest.fixture()
def children():
    procs: list[subprocess.Popen] = []
    yield procs
    for p in procs:
        if p.poll() is None:
            p.kill()
            p.wait(10)


def spec(tmp_path: Path, executable: Path | None = None, port: int = 1, key: str = "k") -> ServiceSpec:
    home = tmp_path / "businesses" / "biz"
    home.mkdir(parents=True, exist_ok=True)
    exe = executable or Path(sys.executable)
    return ServiceSpec(business_id="biz", bank_id="olo-biz", home=home, executable=exe,
                       port=port, api_key=key)


def spawner(children, code: str = "import time; time.sleep(120)"):
    calls: list[int] = []

    def spawn(_spec):
        p = subprocess.Popen([sys.executable, "-c", code])
        children.append(p)
        calls.append(p.pid)
        return p.pid, worker_birth(psutil.Process(p.pid))     # the birth _spawn records
    return spawn, calls


def answers(*statuses: str):
    seq = iter(statuses)
    return lambda _spec: Probe(next(seq))


def holds_the_port(_spec, pid, birth) -> str:
    """Who answered, for an injected probe: the recorded process while it lives.  A sleeping
    stand-in opens no port the operating system could attribute (tests/olo/test_x2_a37.py has
    real ones)."""
    return IDENTIFIED if _alive(pid, birth) else OTHER


def events(conn) -> list[str]:
    """What the supervisor did.  A start's other two steps, recorded around it, are A38's
    (tests/olo/test_x2_a37.py)."""
    return [r[0] for r in conn.execute("SELECT event FROM hindsight_service_events ORDER BY id")
            if r[0] not in (lifecycle.BEGUN, lifecycle.CONFIRMED)]


class TestSupervision:
    def test_a_healthy_server_is_left_alone(self, conn, tmp_path, children) -> None:
        spawn, calls = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        assert supervise_once(conn, spec(tmp_path), T0 + timedelta(minutes=1),
                              check=answers("healthy"), attribute=holds_the_port,
                              spawn=spawn) == "healthy"
        assert len(calls) == 1 and events(conn) == ["started"]

    def test_a_dead_server_is_restarted_at_once(self, conn, tmp_path, children) -> None:
        spawn, calls = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        children[0].kill()
        children[0].wait(10)
        status = supervise_once(conn, spec(tmp_path), T0 + timedelta(minutes=5),
                                check=answers("down"), spawn=spawn)
        assert status == "restarting" and len(calls) == 2
        assert events(conn) == ["started", "restarted"]
        assert service_status(conn)["alive"] is True

    def test_a_hung_server_is_restarted_after_repeated_failures(self, conn, tmp_path, children) -> None:
        spawn, _ = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        first = children[0]
        late = T0 + timedelta(minutes=10)
        got = [supervise_once(conn, spec(tmp_path), late + timedelta(minutes=i),
                              check=answers("down"), spawn=spawn) for i in range(3)]
        assert got == ["unhealthy", "unhealthy", "restarting"]
        assert first.wait(15) is not None              # the hung process was stopped
        assert events(conn) == ["started", "stopped", "restarted"]

    def test_a_starting_server_gets_a_grace_period(self, conn, tmp_path, children) -> None:
        spawn, calls = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        assert supervise_once(conn, spec(tmp_path), T0 + timedelta(seconds=40),
                              check=answers("down"), spawn=spawn) == "starting"
        assert len(calls) == 1

    def test_a_crash_loop_stops_restarting(self, conn, tmp_path, children) -> None:
        spawn, calls = spawner(children, code="pass")        # exits at once
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        statuses = []
        for i in range(8):
            wait_until(lambda: children[-1].poll() is not None, timeout=15)
            statuses.append(supervise_once(conn, spec(tmp_path), T0 + timedelta(minutes=5 + i),
                                           check=answers("down"), spawn=spawn))
        assert statuses[:5] == ["restarting"] * 5
        assert statuses[5:] == ["crashloop"] * 3
        assert len(calls) == 6 and events(conn).count("crashloop") == 1

    @pytest.mark.parametrize("bad", ["tenant_auth_off", "wrong_key"])
    def test_a_misconfigured_server_is_never_restarted(self, conn, tmp_path, children, bad) -> None:
        spawn, calls = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        for i in range(2):
            assert supervise_once(conn, spec(tmp_path), T0 + timedelta(minutes=10 + i),
                                  check=answers(bad), attribute=holds_the_port,
                                  spawn=spawn) == "misconfigured"
        assert len(calls) == 1 and events(conn) == ["started", "misconfigured"]

    def test_an_operator_stop_is_respected(self, conn, tmp_path, children) -> None:
        spawn, calls = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        assert stop(conn, T0.isoformat(), reason="maintenance") is True
        assert supervise_once(conn, spec(tmp_path), T0 + timedelta(minutes=5),
                              check=answers("down"), spawn=spawn) == "stopped"
        assert len(calls) == 1

    def test_a_server_olo_did_not_start_is_adopted(self, conn, tmp_path, children) -> None:
        spawn, calls = spawner(children)
        assert supervise_once(conn, spec(tmp_path), T0, check=answers("healthy"),
                              spawn=spawn) == "adopted"
        assert calls == [] and events(conn) == ["adopted"]

    def test_a_restart_makes_the_projection_reconcile(self, conn, tmp_path, children) -> None:
        """By the order of the records (A43), so the starts' times do not matter."""
        spawn, _ = spawner(children)
        before = lifecycle.position(conn)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        assert lifecycle.started_since(conn, before)
        assert not lifecycle.started_since(conn, lifecycle.position(conn))


def test_configuration_uses_setup_sh_port_key_and_venv(conn, tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / "businesses" / "biz").mkdir(parents=True)
    (home / "hindsight_port_registry.json").write_text(
        json.dumps({"biz": {"port": 18901, "bank_id": "olo-biz"}}), encoding="utf-8")
    (home / "businesses" / "biz" / ".env").write_text(
        "HINDSIGHT_API_TENANT_API_KEY=tenant-key\n", encoding="utf-8")
    configure(conn, "biz", str(tmp_path / "venv"), T0.isoformat())
    s = load_spec(conn, home)
    assert (s.port, s.bank_id, s.api_key, s.home) == (18901, "olo-biz", "tenant-key",
                                                      home / "businesses" / "biz")
    assert s.executable == tmp_path / "venv" / "bin" / "hindsight-api"
    conn.execute("INSERT INTO olo_bindings (name, value, bound_at) VALUES ('business_id','other','x')")
    conn.commit()
    with pytest.raises(ValueError, match="belongs to business"):
        configure(conn, "biz", str(tmp_path / "venv"), T0.isoformat())


# ── The real loop against a stand-in executable (POSIX: setsid, exec) ────────

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ── The probe's connections (WSL virtioproxy strands a port per server-closed one) ──

class _KeepAliveHindsight(ThreadingHTTPServer):
    """An HTTP/1.1 keep-alive stand-in (like uvicorn) that records each connection's
    requests and whether the client closed it (EOF) or the server did."""

    daemon_threads = True

    def __init__(self, health: int = 200, anonymous: int = 401, authed: int = 404,
                 key: str = "k") -> None:
        self.answers = {"health": health, "anonymous": anonymous, "authed": authed}
        self.key = key
        self.connections: list[dict] = []
        self.lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def setup(self) -> None:
                super().setup()
                self.record = {"requests": [], "closed_by": "server"}
                with server.lock:
                    server.connections.append(self.record)

            def handle_one_request(self) -> None:
                super().handle_one_request()
                if not self.raw_requestline:
                    self.record["closed_by"] = "client"

            def do_GET(self) -> None:
                if self.path == "/health":
                    status = server.answers["health"]
                elif self.headers.get("Authorization") == f"Bearer {server.key}":
                    status = server.answers["authed"]
                else:
                    status = server.answers["anonymous"]
                self.record["requests"].append(self.path)
                self.send_response(status)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


@pytest.fixture()
def keepalive():
    servers: list[_KeepAliveHindsight] = []

    def make(**answers) -> _KeepAliveHindsight:
        servers.append(_KeepAliveHindsight(**answers))
        return servers[-1]
    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def test_a_probe_pass_is_one_connection_the_probe_closes(tmp_path, keepalive) -> None:
    server = keepalive()
    s = spec(tmp_path, port=server.server_address[1], key="k")
    for _ in range(3):
        assert probe(s).status == "healthy"
    wait_until(lambda: len(server.connections) == 3
               and all(c["closed_by"] == "client" for c in server.connections),
               timeout=10, what="three client-closed connections")
    assert [c["requests"] for c in server.connections] == [
        ["/health", "/v1/default/banks/olo-biz/config", "/v1/default/banks/olo-biz/config"]] * 3


@pytest.mark.parametrize("answers, expected", [
    ({"health": 503}, "down"),
    ({"anonymous": 200}, "tenant_auth_off"),
    ({"authed": 401}, "wrong_key"),
    ({"authed": 500}, "error"),
])
def test_one_connection_still_tells_every_failure_apart(tmp_path, keepalive, answers, expected) -> None:
    server = keepalive(**answers)
    assert probe(spec(tmp_path, port=server.server_address[1], key="k")).status == expected
    wait_until(lambda: server.connections and server.connections[0]["closed_by"] == "client",
               timeout=10, what="the probe closed its connection")
    assert len(server.connections) == 1


def test_nothing_listening_is_down(tmp_path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert probe(spec(tmp_path, port=port)).status == "down"


def _install(tmp_path: Path, *, auth: str = "on", key: str = "tenant-key",
             pg0: bool = False) -> ServiceSpec:
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    exe = venv / "hindsight-api"
    fake = Path(__file__).with_name("fake_hindsight_api.py")
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake}" "$@"\n', encoding="utf-8")
    exe.chmod(0o755)
    s = spec(tmp_path, executable=exe, port=_free_port(), key=key)
    (s.home / ".env").write_text(f"HINDSIGHT_API_TENANT_API_KEY=tenant-key\nFAKE_TENANT_AUTH={auth}\n"
                                 f"FAKE_PG0={'on' if pg0 else 'off'}\n", encoding="utf-8")
    return s


@pytest.mark.platforms("posix")
def test_the_supervisor_restarts_a_killed_server(conn, tmp_path) -> None:
    s = _install(tmp_path)
    try:
        start(conn, s, T0.isoformat())
        wait_until(lambda: probe(s).status == "healthy", timeout=30, what="server up")
        assert supervise_once(conn, s, datetime.now(UTC)) == "healthy"
        first = service_status(conn)["pid"]
        psutil.Process(first).kill()
        psutil.Process(first).wait(10)
        assert supervise_once(conn, s, datetime.now(UTC)) == "restarting"
        wait_until(lambda: probe(s).status == "healthy", timeout=30, what="server back")
        assert service_status(conn)["pid"] != first
        assert events(conn) == ["started", "restarted"]
        assert (s.home / "hindsight.log").exists()
    finally:
        stop(conn, datetime.now(UTC).isoformat(), reason="test teardown")


@pytest.mark.platforms("linux")
def test_a_boot_time_reanchor_does_not_orphan_the_server(conn, tmp_path, monkeypatch) -> None:
    """psutil's epoch create_time() adds the /proc/stat btime it re-reads on
    every call, and WSL2 re-anchors btime: the supervisor took its own live
    server for dead, adopted it, and ``stop`` left it holding the port."""
    s = _install(tmp_path)
    try:
        start(conn, s, T0.isoformat())
        wait_until(lambda: probe(s).status == "healthy", timeout=30, what="server up")
        pid = service_status(conn)["pid"]
        epoch, boot = psutil.Process(pid).create_time(), psutil.boot_time()
        monkeypatch.setattr(psutil._pslinux, "boot_time", lambda: boot + 3)
        assert psutil.Process(pid).create_time() != epoch          # the re-anchor is real
        assert service_status(conn)["alive"] is True
        assert supervise_once(conn, s, datetime.now(UTC)) == "healthy"
        assert stop(conn, datetime.now(UTC).isoformat()) is True
        assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
        assert probe(s).status == "down"
    finally:
        stop(conn, datetime.now(UTC).isoformat(), reason="test teardown")


@pytest.mark.platforms("posix")
@pytest.mark.parametrize("auth, key, expected", [("off", "tenant-key", "tenant_auth_off"),
                                                 ("on", "another-business", "wrong_key")])
def test_the_probe_catches_a_misconfigured_server(conn, tmp_path, auth, key, expected) -> None:
    s = _install(tmp_path, auth=auth, key=key)
    try:
        start(conn, s, T0.isoformat())
        wait_until(lambda: probe(s).status != "down", timeout=30, what="server up")
        assert probe(s).status == expected
        assert supervise_once(conn, s, datetime.now(UTC)) == "misconfigured"
    finally:
        stop(conn, datetime.now(UTC).isoformat(), reason="test teardown")



# ── The embedded database (pg0) the business home owns ───────────────────────

def _database_pid(s: ServiceSpec) -> int | None:
    pidfile = s.home / ".pg0" / "instances" / "fake" / "data" / "postmaster.pid"
    try:
        return int(pidfile.read_text(encoding="utf-8").partition("\n")[0])
    except (OSError, ValueError):
        return None


def _gone(pid: int) -> bool:
    return not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


def _details(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT detail FROM hindsight_service_events ORDER BY id")]


@pytest.mark.platforms("linux")
@pytest.mark.live_system_guard_bypass       # the database is detached, outside the test's tree
def test_stop_ends_the_server_and_its_embedded_database(conn, tmp_path) -> None:
    """Live acceptance, 2026-11-27: ``hermes olo hindsight stop`` stopped the
    server and left its embedded PostgreSQL running.  Repeated start/stop,
    then a crash and restart, then stop: nothing of the business is left, and
    a process merely named by a stale pid file is never touched.  Real
    signals are delivered: the stand-in database is detached exactly like
    pg0's, so it is reparented away from the test once its server exits."""
    s = _install(tmp_path, pg0=True)
    bystander = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    stale = s.home / ".pg0" / "instances" / "stale" / "data"
    stale.mkdir(parents=True)
    (stale / "postmaster.pid").write_text(f"{bystander.pid}\n", encoding="utf-8")
    try:
        for _ in range(2):                                          # repeated start / stop
            start(conn, s, datetime.now(UTC).isoformat())
            wait_until(lambda: probe(s).status == "healthy" and _database_pid(s), timeout=30,
                       what="server and database up")
            server, db = service_status(conn)["pid"], _database_pid(s)
            assert stop(conn, datetime.now(UTC).isoformat(), home=s.home) is True
            wait_until(lambda: _gone(server) and _gone(db), timeout=30, what="both stopped")
            assert probe(s).status == "down"
        # A crash: the server dies, its detached database keeps running and is
        # reused by the restarted server; the supervisor never stops it.
        start(conn, s, datetime.now(UTC).isoformat())
        wait_until(lambda: probe(s).status == "healthy" and _database_pid(s), timeout=30, what="up")
        db = _database_pid(s)
        psutil.Process(service_status(conn)["pid"]).kill()
        wait_until(lambda: probe(s).status == "down", timeout=30, what="server dead")
        assert supervise_once(conn, s, datetime.now(UTC)) == "restarting"
        wait_until(lambda: probe(s).status == "healthy", timeout=30, what="server back")
        assert _database_pid(s) == db and not _gone(db)
        assert stop(conn, datetime.now(UTC).isoformat(), home=s.home) is True
        wait_until(lambda: _gone(db), timeout=30, what="database stopped")
        assert "embedded database stopped" in _details(conn)[-1]
        assert bystander.poll() is None                             # never signalled
    finally:
        stop(conn, datetime.now(UTC).isoformat(), reason="test teardown", home=s.home)
        bystander.kill()
        bystander.wait(10)


@pytest.mark.platforms("posix")
def test_stop_without_a_database_is_unchanged(conn, tmp_path) -> None:
    s = _install(tmp_path)
    try:
        start(conn, s, datetime.now(UTC).isoformat())
        wait_until(lambda: probe(s).status == "healthy", timeout=30, what="server up")
        assert stop(conn, datetime.now(UTC).isoformat(), home=s.home) is True
        assert stop(conn, datetime.now(UTC).isoformat(), home=s.home) is False      # not running
    finally:
        stop(conn, datetime.now(UTC).isoformat(), reason="test teardown")
