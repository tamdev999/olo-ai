"""X1.1 A2: Hindsight supervision gives every start its grace, and lifecycle operations never
overlap (olo.hindsight_service).  Real child processes stand in for the server, as in
tests/olo/test_hindsight_service.py; the probe is injected."""
from __future__ import annotations

import threading
from datetime import timedelta

import pytest

from olo import hindsight_service
from olo.hindsight_service import Probe, service_status, start, stop, supervise_once
from olo.store import connect
from olo.store import migrate as migrate_store
from tests.olo.test_hindsight_service import (T0, answers, children, conn, events, holds_the_port,
                                              spawner, spec)

pytestmark = pytest.mark.not_integration

__all__ = ["children", "conn"]          # fixtures used by name


class TestGraceOnEveryStart:
    def test_a_restart_after_a_healthy_run_gets_its_grace(self, conn, tmp_path, children) -> None:
        spawn, calls = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        assert supervise_once(conn, spec(tmp_path), T0 + timedelta(minutes=1),
                              check=answers("healthy"), attribute=holds_the_port,
                              spawn=spawn) == "healthy"
        # An operator restarts it later: it warms up again, so it is starting, not unhealthy.
        later = T0 + timedelta(hours=2)
        stop(conn, later.isoformat(), reason="operator")
        start(conn, spec(tmp_path), later.isoformat(), spawn=spawn)
        got = [supervise_once(conn, spec(tmp_path), later + timedelta(seconds=s),
                              check=answers("down"), spawn=spawn) for s in (30, 60, 90)]
        assert got == ["starting", "starting", "starting"]
        assert len(calls) == 2 and events(conn) == ["started", "stopped", "started"]

    def test_a_supervisor_restart_gets_its_grace(self, conn, tmp_path, children) -> None:
        spawn, calls = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        assert supervise_once(conn, spec(tmp_path), T0 + timedelta(minutes=1),
                              check=answers("healthy"), attribute=holds_the_port,
                              spawn=spawn) == "healthy"
        children[0].kill()
        children[0].wait(10)
        crash = T0 + timedelta(minutes=10)
        assert supervise_once(conn, spec(tmp_path), crash, check=answers("down"),
                              spawn=spawn) == "restarting"
        got = [supervise_once(conn, spec(tmp_path), crash + timedelta(seconds=s),
                              check=answers("down"), spawn=spawn) for s in (30, 60, 90, 150)]
        assert got == ["starting"] * 4
        assert len(calls) == 2

    def test_grace_ends_once_the_new_start_has_been_healthy(self, conn, tmp_path, children) -> None:
        spawn, _ = spawner(children)
        start(conn, spec(tmp_path), T0.isoformat(), spawn=spawn)
        assert supervise_once(conn, spec(tmp_path), T0 + timedelta(seconds=20),
                              check=answers("healthy"), attribute=holds_the_port,
                              spawn=spawn) == "healthy"
        assert supervise_once(conn, spec(tmp_path), T0 + timedelta(seconds=40),
                              check=answers("down"), spawn=spawn) == "unhealthy"


def contention(monkeypatch) -> threading.Event:
    """Set once any caller finds the lifecycle lock held (a spy on the lock attempt; it never
    fires where no lock exists, as on the X1 baseline)."""
    real, held = getattr(hindsight_service, "_try_lock", None), threading.Event()

    def attempt(fh) -> bool:
        taken = real(fh)
        if not taken:
            held.set()
        return taken

    monkeypatch.setattr(hindsight_service, "_try_lock", attempt, raising=False)
    return held


class TestLifecycleIsSerialised:
    def test_overlapping_passes_launch_one_server(self, tmp_path, children, monkeypatch) -> None:
        db = tmp_path / "olo.db"
        setup = connect(db)
        migrate_store(setup)
        setup.close()
        spawn, calls = spawner(children)
        inside, contended = threading.Event(), contention(monkeypatch)

        def slow_down(_spec):
            inside.set()
            contended.wait(10)              # still probing until the other pass meets the lock
            return Probe("down")

        results: list[str] = []

        def one_pass(check) -> None:
            c = connect(db)
            try:
                results.append(supervise_once(c, spec(tmp_path), T0, check=check, spawn=spawn))
            finally:
                c.close()

        first = threading.Thread(target=one_pass, args=(slow_down,))
        first.start()
        assert inside.wait(10)
        second = threading.Thread(target=one_pass, args=(answers("down"),))
        second.start()
        first.join(30)
        second.join(30)
        assert sorted(results) == ["restarting", "starting"]   # the second saw the new server
        assert len(calls) == 1
        c = connect(db)
        try:
            assert events(c) == ["started"] and service_status(c)["alive"] is True
        finally:
            c.close()

    def test_an_operator_start_waits_for_a_running_pass(self, tmp_path, children,
                                                         monkeypatch) -> None:
        db = tmp_path / "olo.db"
        setup = connect(db)
        migrate_store(setup)
        setup.close()
        spawn, calls = spawner(children)
        inside, contended = threading.Event(), contention(monkeypatch)

        def slow_down(_spec):
            inside.set()
            contended.wait(10)              # probing until the operator's start meets the lock
            return Probe("down")

        def one_pass() -> None:
            c = connect(db)
            try:
                supervise_once(c, spec(tmp_path), T0, check=slow_down, spawn=spawn)
            finally:
                c.close()

        t = threading.Thread(target=one_pass)
        t.start()
        assert inside.wait(10)
        c = connect(db)
        try:
            with pytest.raises(RuntimeError, match="already running"):
                start(c, spec(tmp_path), T0.isoformat(), spawn=spawn)
        finally:
            c.close()
        t.join(30)
        assert len(calls) == 1
