"""olo/hindsight_service.py — start, supervise and restart a business's Hindsight.

One Hindsight server per business (setup.sh: its own home, database, port
and tenant key).  This module owns that process:

* ``configure`` records how to start it (the shared venv, the business home
  from setup.sh, an optional owner-only LLM key file, an optional model
  cache) in olo.db; the tenant key and port stay where setup.sh put them;
* ``start`` / ``stop`` run it detached (its own session), cwd = the business
  home (Hindsight reads ``./.env``), the LLM key passed through the
  environment only — never argv, never the business ``.env``; an operator
  ``stop`` also stops the embedded database the business home owns;
* ``supervise_once`` is one pass of a supervisor, run every minute by cron
  or in a loop (``hermes olo hindsight supervise --loop``).

A pass probes the server, then acts:

  =========================  ===================================================
  probe                      action
  =========================  ===================================================
  healthy                    none (a server Olo did not identify is adopted: ``answering``)
  tenant auth off / wrong    ``misconfigured``: never restarted — another
  key                        business's server may hold the port, and a
                             restart cannot fix configuration
  (any start or restart)     ``misconfigured`` when the server's effective
                             settings break what Olo relies on
                             (``configuration_violations``): not started
  stopped by an operator     none (``start`` again)
  down, within start grace   ``starting``
  down / unhealthy           restart after ``unhealthy_after`` failed passes
                             (a dead process at once); at most ``max_restarts``
                             per ``restart_window``, then ``crashloop`` until an
                             operator starts it again
  =========================  ===================================================

The start grace covers every start: a server is ``starting`` until it has
answered healthy *since it was started* (a healthy check before a restart does
not end the next start's grace).

``start``, ``stop`` and ``supervise_once`` hold one lifecycle lock for the
whole operation (``_lifecycle``: an exclusive lock on a file beside olo.db,
released by the operating system if the holder dies), so two passes, or a pass
and an operator command, never both find the server down and both launch it.
An operation that cannot take the lock within ``LIFECYCLE_WAIT`` raises.

Timestamps are canonical UTC (olo.signals.format_utc), like the projection
stage's, so they order correctly as text.

Process identity is the recorded pid *and* its birth, never a command-line
match.  The birth is ``hermes_cli.process_identity.worker_birth``: on Linux the
kernel's start ticks since boot, because psutil's epoch ``create_time()`` adds
the ``/proc/stat`` btime it re-reads on every call and WSL2 re-anchors btime,
so another process would read a live server's epoch birth seconds off, take it
for dead, adopt it and never stop it.  (The ``create_time`` column holds it.)  Every start, restart, stop and condition is an event
in ``hindsight_service_events`` (olo.hindsight.lifecycle: the order of these rows, never their
times, decides what a restart settles); the projection stage reconciles the bank after a restart
(olo.hindsight_reconcile).
"""
from __future__ import annotations

import http.client
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from olo.hindsight import lifecycle

__all__ = ["HindsightMisconfigured", "Probe", "ServiceSpec", "answering", "business_home",
           "configuration_violations", "configure", "migrate", "probe", "service_status", "start", "stop", "supervise_once"]

START_GRACE = timedelta(minutes=3)
UNHEALTHY_AFTER = 3
MAX_RESTARTS = 5
RESTART_WINDOW = timedelta(hours=1)
#: How long a lifecycle operation waits for another to finish (a stop waits up to twice its
#: timeout for the server and again for the embedded database).
LIFECYCLE_WAIT = timedelta(minutes=2)

_DDL = """\
CREATE TABLE IF NOT EXISTS hindsight_service (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    business_id   TEXT NOT NULL,
    venv          TEXT NOT NULL,
    key_file      TEXT,
    hf_home       TEXT,
    configured_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hindsight_service_state (
    id                   INTEGER PRIMARY KEY CHECK (id = 1),
    pid                  INTEGER,
    create_time          REAL,
    started_at           TEXT,
    status               TEXT NOT NULL,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_check_at        TEXT,
    last_healthy_at      TEXT,
    detail               TEXT NOT NULL DEFAULT ''
);
"""


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(_DDL)
    conn.commit()
    if not lifecycle.adopted(conn):
        conn.execute("BEGIN IMMEDIATE")
        lifecycle.adopt(conn)
        conn.execute("COMMIT")


@dataclass(frozen=True)
class ServiceSpec:
    business_id: str
    bank_id: str
    home: Path            # the business home setup.sh created (holds .env)
    executable: Path
    port: int
    api_key: str = ""
    key_file: Optional[str] = None
    hf_home: Optional[str] = None
    host: str = "127.0.0.1"

    @property
    def log_path(self) -> Path:
        return self.home / "hindsight.log"


@dataclass(frozen=True)
class Probe:
    status: str           # healthy | down | tenant_auth_off | wrong_key | error
    detail: str = ""
    replied: bool = False  # "down", though something answered over HTTP

    @property
    def answered(self) -> bool:
        return self.replied or self.status != "down"


def configure(conn: sqlite3.Connection, business_id: str, venv: str, now: str, *,
              key_file: Optional[str] = None, hf_home: Optional[str] = None) -> None:
    """Record how to run this business's Hindsight (one business per olo.db)."""
    migrate(conn)
    bound = conn.execute("SELECT value FROM olo_bindings WHERE name='business_id'").fetchone()
    if bound is not None and bound[0] != business_id:
        raise ValueError(f"this olo.db belongs to business {bound[0]!r}, not {business_id!r}")
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        "INSERT INTO hindsight_service (id, business_id, venv, key_file, hf_home, configured_at)"
        " VALUES (1,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET business_id=excluded.business_id,"
        " venv=excluded.venv, key_file=excluded.key_file, hf_home=excluded.hf_home,"
        " configured_at=excluded.configured_at",
        (business_id, venv, key_file, hf_home, now))
    conn.execute("COMMIT")


def load_spec(conn: sqlite3.Connection, hermes_home: Path) -> ServiceSpec:
    """The configured service, with port, bank and tenant key from setup.sh."""
    from olo.hindsight.client import HindsightConfig
    migrate(conn)
    row = conn.execute("SELECT business_id, venv, key_file, hf_home FROM hindsight_service"
                       " WHERE id=1").fetchone()
    if row is None:
        raise ValueError("Hindsight service not configured: run `hermes olo hindsight configure`")
    business, venv, key_file, hf_home = tuple(row)
    registry = hermes_home / "hindsight_port_registry.json"
    cfg = HindsightConfig.for_business(business, registry_path=str(registry))
    return ServiceSpec(business_id=business, bank_id=cfg.bank_id,
                       home=hermes_home / "businesses" / business,
                       executable=Path(venv) / "bin" / "hindsight-api",
                       port=cfg.port, api_key=cfg.api_key, key_file=key_file, hf_home=hf_home)


# ── Probe ─────────────────────────────────────────────────────────────────────

def _get(conn: http.client.HTTPConnection, path: str, headers: dict) -> int:
    conn.request("GET", path, headers=headers)
    with conn.getresponse() as resp:
        resp.read()
        return resp.status


def probe(spec: ServiceSpec, timeout: float = 3.0) -> Probe:
    """Healthy, and enforcing this business's tenant key (C4)?

    The three requests share one HTTP/1.1 connection that the probe closes
    itself.  On WSL's virtioproxy networking a loopback connection is relayed
    through a Windows process, and every relayed connection the server closes
    first strands one Windows port for good; a request per connection, closed
    by the server, used up Windows's ports in about four days and then broke
    every outbound connection.  Nothing follows redirects (loopback only, the
    tenant key never leaves this host).
    """
    conn = http.client.HTTPConnection(spec.host, spec.port, timeout=timeout)
    try:
        return _exchange(conn, spec)
    finally:
        conn.close()


def _exchange(conn: http.client.HTTPConnection, spec: ServiceSpec) -> Probe:
    config = f"/v1/default/banks/{spec.bank_id}/config"
    try:
        if _get(conn, "/health", {}) != 200:
            return Probe("down", "health check did not return 200", replied=True)
        anonymous = _get(conn, config, {})
        if anonymous != 401:
            return Probe("tenant_auth_off", f"unauthenticated request answered HTTP {anonymous}")
        authed = _get(conn, config, {"Authorization": f"Bearer {spec.api_key}"})
    except (http.client.HTTPException, OSError) as exc:
        return Probe("down", f"{type(exc).__name__}")
    if authed == 401:
        return Probe("wrong_key", "the server on this port rejects this business's tenant key")
    if authed not in (200, 404):
        return Probe("error", f"authenticated request answered HTTP {authed}")
    return Probe("healthy")


#: Whose answer comes back on the business's port (``answering``).
IDENTIFIED, OTHER, UNKNOWN = "identified", "other", "unknown"
#: Reads of the kernel's socket table before what it does not show counts as absent.
_READS = 5


def _direct_socket(spec: ServiceSpec, timeout: float) -> socket.socket:
    """A connection to the port that stays in this kernel, so both its ends are in this kernel's
    socket table.  WSL's mirrored and Consomme networking send TCP for 127.0.0.1 out to Windows
    and back, and then the server's end names the relay's port, not the caller's.  A socket held
    to the loopback device, from another loopback address, is not sent out."""
    sock = socket.socket(socket.AF_INET6 if ":" in spec.host else socket.AF_INET)
    sock.settimeout(timeout)
    try:
        if sys.platform == "linux":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"lo")
            if spec.host == "127.0.0.1":
                sock.bind(("127.0.0.2", 0))
        sock.connect((spec.host, spec.port))
    except OSError:
        sock.close()
        raise
    return sock


def _owns(pid: int, wanted: Callable) -> bool:
    """Whether process *pid* holds a TCP socket *wanted* accepts, by the operating system's own
    table.  Read again before a no: the table is not read in one piece."""
    import psutil
    for n in range(_READS):
        if n:
            time.sleep(0.02)
        if any(wanted(c) for c in psutil.Process(pid).net_connections(kind="tcp")):
            return True
    return False


def _still_open(sock: Optional[socket.socket]) -> bool:
    if sock is None:
        return False
    sock.setblocking(False)
    try:
        return sock.recv(1, socket.MSG_PEEK) != b""
    except BlockingIOError:
        return True
    except OSError:
        return False


def answering(spec: ServiceSpec, pid: Optional[int], birth: Optional[float],
              timeout: float = 3.0) -> str:
    """Whether the process Olo identified (*pid*, *birth*) is the one answering on the port, by
    the operating system's record of who holds the sockets (A38); the answer alone says nothing.

    ``identified``: it answered healthy on a connection whose other end that process holds.
    ``other``: it is gone, does not listen on the port, or a connection that was answered and is
    still open ends elsewhere.  ``unknown``: neither could be shown, so nothing is recorded."""
    import psutil
    try:
        if not _alive(pid, birth) or not _owns(pid, lambda c: c.status == psutil.CONN_LISTEN
                                               and c.laddr.port == spec.port):
            return OTHER
        conn = http.client.HTTPConnection(spec.host, spec.port, timeout=timeout)
        conn.auto_open = 0                   # never reconnected some other way
        conn.sock = sock = _direct_socket(spec, timeout)
        try:
            caller, server = sock.getsockname()[:2], sock.getpeername()[:2]
            result = _exchange(conn, spec)
            if not result.answered:
                return UNKNOWN
            if _owns(pid, lambda c: c.laddr == server and c.raddr == caller):
                return IDENTIFIED if result.status == "healthy" and _alive(pid, birth) else UNKNOWN
            return OTHER if _still_open(conn.sock) else UNKNOWN
        finally:
            sock.close()
    except psutil.NoSuchProcess:
        return OTHER
    except (psutil.Error, OSError):
        return UNKNOWN


# ── Process ───────────────────────────────────────────────────────────────────

def _birth(proc) -> float:
    from hermes_cli.process_identity import worker_birth
    return worker_birth(proc)


def _alive(pid: Optional[int], birth: Optional[float]) -> bool:
    import psutil
    if not pid or birth is None:
        return False
    try:
        proc = psutil.Process(pid)
        return abs(_birth(proc) - birth) < 0.01 and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True                          # not shown to be gone


def _environment(spec: ServiceSpec) -> dict[str, str]:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(spec.home), "OTEL_SDK_DISABLED": "true"}
    if spec.hf_home:
        env.update({"HF_HOME": spec.hf_home, "HF_HUB_OFFLINE": "1"})
    if spec.key_file:
        from olo.activation import load_key_file
        env["HINDSIGHT_API_LLM_API_KEY"] = load_key_file(spec.key_file)
    return env


def _spawn(spec: ServiceSpec) -> tuple[int, float]:
    import psutil
    with open(spec.log_path, "ab") as log:     # the child keeps its own descriptor
        proc = subprocess.Popen(
            [str(spec.executable), "--host", spec.host, "--port", str(spec.port)],
            cwd=str(spec.home), env=_environment(spec), stdin=subprocess.DEVNULL,
            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    return proc.pid, _birth(psutil.Process(proc.pid))


def _state(conn: sqlite3.Connection) -> dict:
    row = conn.execute("SELECT pid, create_time, started_at, status, consecutive_failures,"
                       " last_healthy_at, detail FROM hindsight_service_state WHERE id=1").fetchone()
    keys = ("pid", "create_time", "started_at", "status", "failures", "last_healthy_at", "detail")
    return dict(zip(keys, tuple(row))) if row else {k: None for k in keys} | {"failures": 0}


def _save(conn: sqlite3.Connection, now: str, **fields) -> None:
    current = _state(conn)
    merged = {**current, **fields}
    conn.execute(
        "INSERT INTO hindsight_service_state (id, pid, create_time, started_at, status,"
        " consecutive_failures, last_check_at, last_healthy_at, detail)"
        " VALUES (1,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET pid=excluded.pid,"
        " create_time=excluded.create_time, started_at=excluded.started_at,"
        " status=excluded.status, consecutive_failures=excluded.consecutive_failures,"
        " last_check_at=excluded.last_check_at, last_healthy_at=excluded.last_healthy_at,"
        " detail=excluded.detail",
        (merged["pid"], merged["create_time"], merged["started_at"], merged["status"] or "unknown",
         merged["failures"] or 0, now, merged["last_healthy_at"], merged["detail"] or ""))


def _lock_path(conn: sqlite3.Connection) -> Path:
    row = conn.execute("PRAGMA database_list").fetchone()
    if row is None or not row[2]:
        raise ValueError("the Hindsight lifecycle lock needs olo.db on disk")
    return Path(row[2] + ".hindsight-lifecycle.lock")


def _try_lock(fh) -> bool:
    if sys.platform == "win32":
        import msvcrt
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import errno
    import fcntl
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN):
            raise
        return False
    return True


@contextmanager
def _lifecycle(conn: sqlite3.Connection, wait: timedelta = LIFECYCLE_WAIT) -> Iterator[None]:
    """Hold this business's Hindsight lifecycle lock for the block (see module)."""
    with open(_lock_path(conn), "a+b") as fh:
        fh.seek(0)
        deadline = time.monotonic() + wait.total_seconds()
        while not _try_lock(fh):
            if time.monotonic() >= deadline:
                raise RuntimeError("another Hindsight start, stop or supervision pass is still "
                                   f"running (waited {wait})")
            time.sleep(0.1)
        yield                   # closing the file releases the lock


def start(conn: sqlite3.Connection, spec: ServiceSpec, now: str, *,
          spawn: Callable[[ServiceSpec], tuple[int, float]] = _spawn,
          event: str = "started") -> int:
    """Start the server (refused while the recorded process is alive)."""
    with _lifecycle(conn):
        return _start(conn, spec, now, spawn=spawn, event=event)


class HindsightMisconfigured(ValueError):
    """The server's effective configuration breaks what Olo relies on; it is not started."""


#: Settings Olo relies on (Fable's ruling A5): name → (what it must be, whether a value passes).
_REQUIRED: dict[str, tuple[str, Callable[[str], bool]]] = {
    "HINDSIGHT_API_WORKERS": ("unset or 1", lambda v: v == "1"),
    "HINDSIGHT_API_OPERATION_RETENTION_DAYS": ("unset or 0", lambda v: v == "0"),
    "HINDSIGHT_API_CONSOLIDATION_WALL_TIMEOUT": ("unset or above 0", lambda v: _positive(v)),
    "HINDSIGHT_API_REFLECT_WALL_TIMEOUT": ("unset or above 0", lambda v: _positive(v)),
}


def _positive(value: str) -> bool:
    try:
        return float(value) > 0
    except ValueError:
        return False


def _effective_settings(spec: ServiceSpec) -> dict[str, str]:
    """The required settings the server will read.  Hindsight 1.2.1 loads the nearest ``.env``
    found from its working directory (its home) upward, over its process environment
    (``load_dotenv(find_dotenv(usecwd=True), override=True)``); the environment Olo starts it
    in (``_environment``) sets none of them.  An unset one takes Hindsight's default, which
    satisfies every requirement."""
    from dotenv import dotenv_values
    found = next((d / ".env" for d in (spec.home, *spec.home.parents) if (d / ".env").is_file()),
                 None)
    values = dotenv_values(found, encoding="utf-8") if found else {}
    return {k: (v or "").strip() for k, v in values.items() if k in _REQUIRED}


def configuration_violations(spec: ServiceSpec) -> list[str]:
    """Each required setting the server's effective configuration breaks (empty: fine).  One
    worker, no pruning of finished operations, and the server's own time limits on consolidation
    and reflect are what Olo's settlement rules rest on (§5, §11).  Another Hindsight server on
    the same database is not detectable here: a stated deployment assumption."""
    settings = _effective_settings(spec)
    return [f"{name}={settings[name]!r} (must be {rule})" for name, (rule, ok) in _REQUIRED.items()
            if name in settings and not ok(settings[name])]


def _start(conn: sqlite3.Connection, spec: ServiceSpec, now: str, *,
           spawn: Callable[[ServiceSpec], tuple[int, float]], event: str) -> int:
    migrate(conn)
    violations = configuration_violations(spec)
    if violations:
        raise HindsightMisconfigured("Hindsight not started: " + "; ".join(violations))
    st = _state(conn)
    if _alive(st["pid"], st["create_time"]):
        raise RuntimeError(f"Hindsight for {spec.business_id} is already running (pid {st['pid']})")
    if not spec.executable.exists():
        raise FileNotFoundError(f"Hindsight executable not found: {spec.executable}")
    _environment(spec)                       # an unreadable key file begins no start
    # Recorded before the process exists: whatever it answers is then recorded after this (A38).
    conn.execute("BEGIN IMMEDIATE")
    begun = lifecycle.record(conn, now, lifecycle.BEGUN, f"a start on port {spec.port}")
    conn.execute("COMMIT")
    pid, created = spawn(spec)
    conn.execute("BEGIN IMMEDIATE")
    _save(conn, now, pid=pid, create_time=created, started_at=now, status="starting",
          failures=0, detail="")
    lifecycle.record(conn, now, event, f"pid {pid} birth {created} port {spec.port}", start=begun)
    conn.execute("COMMIT")
    return pid


def _owned_postmasters(home: Path) -> list:
    """Live postmasters of this business's embedded databases (pg0).

    Hindsight starts its embedded PostgreSQL detached, so it outlives the
    server: terminating the server alone left the database running (live
    acceptance, 2026-11-27).  Ownership is proved by the data directory,
    never by a command line: each ``<home>/.pg0/instances/*/data/postmaster.pid``
    names its postmaster, and that process must run as this user with that
    data directory as its working directory (PostgreSQL chdirs into it).  A
    stale pid file whose pid now belongs to anything else matches nothing.
    """
    import psutil
    me = psutil.Process().username()
    out = []
    for pidfile in sorted(home.glob(".pg0/instances/*/data/postmaster.pid")):
        try:
            pid = int(pidfile.read_text(encoding="utf-8").partition("\n")[0])
            proc = psutil.Process(pid)
            if proc.username() != me or Path(proc.cwd()).resolve() != pidfile.parent.resolve():
                continue
        except (OSError, ValueError, psutil.Error):
            continue
        out.append(proc)
    return out


def _stop_postmasters(home: Path, timeout: float) -> list[int]:
    """Fast-shutdown (SIGINT) each owned postmaster; immediate (SIGQUIT) if it hangs."""
    import signal
    import psutil
    stopped = []
    for proc in _owned_postmasters(home):
        try:
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout)
            except psutil.TimeoutExpired:
                proc.send_signal(signal.SIGQUIT)
                proc.wait(timeout)
        except psutil.NoSuchProcess:
            pass
        stopped.append(proc.pid)
    return stopped


def stop(conn: sqlite3.Connection, now: str, *, reason: str = "operator",
         timeout: float = 15.0, home: Optional[Path] = None) -> bool:
    """Stop the recorded process (verified by pid and creation time).

    With *home* (the business home), also stop the embedded databases that
    home owns (``_owned_postmasters``), so nothing of this business keeps
    running; the supervisor's restart of an unhealthy server passes none and
    keeps the database.  True when anything was stopped.
    """
    with _lifecycle(conn):
        return _stop(conn, now, reason=reason, timeout=timeout, home=home)


def _stop(conn: sqlite3.Connection, now: str, *, reason: str, timeout: float = 15.0,
          home: Optional[Path] = None) -> bool:
    import psutil
    migrate(conn)
    st = _state(conn)
    stopped = False
    if _alive(st["pid"], st["create_time"]):
        proc = psutil.Process(st["pid"])
        proc.terminate()
        try:
            proc.wait(timeout)
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(timeout)
        stopped = True
    databases = _stop_postmasters(home, timeout) if home is not None else []
    detail = reason + (f"; embedded database stopped (pid {', '.join(map(str, databases))})"
                       if databases else "")
    conn.execute("BEGIN IMMEDIATE")
    _save(conn, now, pid=None, create_time=None, status="stopped", failures=0, detail=detail)
    lifecycle.record(conn, now, lifecycle.STOPPED, detail)
    conn.execute("COMMIT")
    return stopped or bool(databases)


def business_home(conn: sqlite3.Connection, hermes_home: Path) -> Optional[Path]:
    """The configured business's home (setup.sh), or None when unconfigured."""
    migrate(conn)
    row = conn.execute("SELECT business_id FROM hindsight_service WHERE id=1").fetchone()
    return hermes_home / "businesses" / row[0] if row else None


def _restarts_within(conn: sqlite3.Connection, now: datetime, window: timedelta) -> int:
    from olo.signals import format_utc
    since = format_utc(now - window)
    return conn.execute("SELECT COUNT(*) FROM hindsight_service_events"
                        " WHERE event='restarted' AND at >= ?", (since,)).fetchone()[0]


def supervise_once(conn: sqlite3.Connection, spec: ServiceSpec, now_dt: datetime, *,
                   check: Callable[[ServiceSpec], Probe] = probe,
                   spawn: Callable[[ServiceSpec], tuple[int, float]] = _spawn,
                   attribute: Callable[[ServiceSpec, Optional[int], Optional[float]], str]
                   = answering,
                   unhealthy_after: int = UNHEALTHY_AFTER, max_restarts: int = MAX_RESTARTS,
                   restart_window: timedelta = RESTART_WINDOW,
                   start_grace: timedelta = START_GRACE) -> str:
    """One supervision pass; returns the resulting status (module table)."""
    with _lifecycle(conn):
        return _supervise(conn, spec, now_dt, check=check, spawn=spawn, attribute=attribute,
                          unhealthy_after=unhealthy_after, max_restarts=max_restarts,
                          restart_window=restart_window, start_grace=start_grace)


def _supervise(conn: sqlite3.Connection, spec: ServiceSpec, now_dt: datetime, *,
               check: Callable[[ServiceSpec], Probe],
               spawn: Callable[[ServiceSpec], tuple[int, float]],
               attribute: Callable[[ServiceSpec, Optional[int], Optional[float]], str],
               unhealthy_after: int, max_restarts: int, restart_window: timedelta, start_grace: timedelta) -> str:
    from olo.signals import format_utc
    migrate(conn)
    now = format_utc(now_dt)
    st = _state(conn)
    result = check(spec)
    who = attribute(spec, st["pid"], st["create_time"]) if result.answered else None
    alive = _alive(st["pid"], st["create_time"])
    if who == OTHER or (who == IDENTIFIED and result.status == "healthy"):
        conn.execute("BEGIN IMMEDIATE")
        if who == OTHER:
            lifecycle.note_adoption(conn, now, result.detail or "a server Olo did not identify"
                                                                " answers on the port")
        else:
            lifecycle.confirm(conn, now)
        conn.execute("COMMIT")

    def save(status: str, **fields) -> str:
        conn.execute("BEGIN IMMEDIATE")
        if status != st["status"] and status in ("misconfigured", "crashloop"):
            lifecycle.record(conn, now, status, result.detail)
        _save(conn, now, status=status, **fields)
        conn.execute("COMMIT")
        return status

    if result.status == "healthy":
        return save("adopted" if who == OTHER else "healthy", last_healthy_at=now, failures=0,
                    detail={OTHER: "a server Olo did not identify answers on the port",
                            UNKNOWN: "which process answers could not be shown"}.get(who, ""))
    if result.status in ("tenant_auth_off", "wrong_key"):
        return save("misconfigured", detail=result.detail)
    if st["status"] in ("crashloop", "stopped"):
        return save(st["status"])           # an operator starts it again
    started = datetime.fromisoformat(st["started_at"]) if st["started_at"] else None
    # Healthy since this start, not ever: a restarted server warms up again (A2).
    healthy_since_start = (started is not None and st["last_healthy_at"] is not None
                           and datetime.fromisoformat(st["last_healthy_at"]) >= started)
    if alive and started is not None and now_dt - started < start_grace and not healthy_since_start:
        return save("starting", detail=result.detail)
    failures = (st["failures"] or 0) + 1
    if alive and failures < unhealthy_after:
        return save("unhealthy", failures=failures, detail=result.detail)
    if _restarts_within(conn, now_dt, restart_window) >= max_restarts:
        return save("crashloop", failures=failures,
                    detail=f"{max_restarts} restarts within {restart_window}; start it manually "
                           "after fixing the cause (see hindsight.log)")
    violations = configuration_violations(spec)
    if violations:                          # never started, never restarted (A5)
        return save("misconfigured", failures=failures, detail="; ".join(violations)[:500])
    if alive:
        _stop(conn, now, reason=f"unhealthy for {failures} checks: {result.detail}")
    _start(conn, spec, now, spawn=spawn,
           event="restarted" if st["pid"] or st["started_at"] else "started")
    return "restarting"


def service_status(conn: sqlite3.Connection, limit: int = 10) -> dict:
    """The supervisor's view, for `hermes olo status` and the health record."""
    migrate(conn)
    st = _state(conn)
    events = [{"at": r[0], "event": r[1], "detail": r[2]} for r in conn.execute(
        "SELECT at, event, detail FROM hindsight_service_events ORDER BY id DESC LIMIT ?", (limit,))]
    return {"status": st["status"] or "not_started", "pid": st["pid"],
            "alive": _alive(st["pid"], st["create_time"]), "started_at": st["started_at"],
            "last_healthy_at": st["last_healthy_at"], "failures": st["failures"] or 0,
            "detail": st["detail"] or "", "events": events}



#: Supervisor results that need a person: cron marks the run failed.
OPERATOR_STATUSES = ("crashloop", "misconfigured")


def supervise_main() -> int:
    """One supervision pass for this profile's business (the cron shim).

    Prints nothing while the server is fine (cron delivers stdout
    verbatim); a line otherwise.  Exit code 1 for a state an operator must
    fix (``crashloop``, ``misconfigured``) or a configuration error, so the
    cron run is recorded failed and ``hermes olo status`` shows why.
    """
    from datetime import UTC, datetime

    from hermes_constants import get_hermes_home
    from olo.paths import db_path
    from olo.store import connect
    from olo.store import migrate as migrate_store
    conn = connect(db_path())
    try:
        migrate_store(conn)
        try:
            spec = load_spec(conn, get_hermes_home())
        except (ValueError, FileNotFoundError) as exc:
            print(f"olo hindsight supervisor: {exc}")
            return 1
        status = supervise_once(conn, spec, datetime.now(UTC))
    finally:
        conn.close()
    if status not in ("healthy", "adopted"):
        print(f"olo hindsight {spec.business_id}: {status}")
    return 1 if status in OPERATOR_STATUSES else 0


def supervisor_conditions(conn: sqlite3.Connection, now: datetime,
                          stale_after: timedelta = timedelta(minutes=5)) -> list[tuple[str, str]]:
    """``(severity, message)`` for `hermes olo status` (olo.health.assess)."""
    try:
        configured = conn.execute("SELECT business_id FROM hindsight_service WHERE id=1").fetchone()
    except sqlite3.OperationalError:
        return []
    if configured is None:
        return []
    st = service_status(conn)
    out: list[tuple[str, str]] = []
    if st["status"] in OPERATOR_STATUSES:
        out.append(("degraded", f"Hindsight {st['status']}: {st['detail'] or '-'}"))
    elif st["status"] in ("unhealthy", "restarting", "starting"):
        out.append(("degraded", f"Hindsight {st['status']} ({st['failures']} failed checks)"))
    elif st["status"] == "stopped":
        out.append(("attention", "Hindsight stopped by an operator; `hermes olo hindsight start`"))
    row = conn.execute("SELECT last_check_at FROM hindsight_service_state WHERE id=1").fetchone()
    last = row[0] if row else None
    if last is None:
        # Never supervised: stalled only if its job is scheduled; otherwise
        # this business's Hindsight is run some other way (status says so).
        if _supervisor_job_scheduled(configured[0]):
            out.append(("stalled", "Hindsight supervisor job is scheduled but has never run"
                                   " (is the Hermes cron scheduler running?)"))
    elif now - datetime.fromisoformat(last) > stale_after:
        out.append(("stalled", f"Hindsight supervisor has not run since {last}"
                               " (is its cron job scheduled and the scheduler running?)"))
    return out


def _supervisor_job_scheduled(business_id: str) -> bool:
    """An enabled `olo-hindsight-<business>` job in this profile's cron store."""
    from olo.hermes_plugin.schedule import supervisor_job_name
    try:
        from cron.jobs import list_jobs
        jobs = list_jobs(include_disabled=False)
    except Exception:  # health: allow BLE001 -- no cron store here: nothing is scheduled
        return False
    return any(j.get("name") == supervisor_job_name(business_id) for j in jobs)
