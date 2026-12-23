"""olo/agent_trigger.py — how a business-agent turn is bounded and launched.

What a turn is started on, and the claim that lets it start once, are ``olo.dispatch``'s.  Here is
the machinery of the turn itself:

* **Bounds.**  At most ``runs_per_day`` turns in any 24 hours, ``runs_per_tick`` in one run of the
  dispatcher and ``attempts`` at one version of an item, each turn at most ``max_turns`` model
  iterations and ``turn_seconds``; ``Settings`` refuses values outside fixed ceilings.  The
  gateway bounds the turn by the profile's ``agent.run_budget_seconds`` (``budget_refusal``).
* **Turn launch.**  ``launch_turn`` runs one ``hermes chat -q`` turn in this profile
  (``agent_argv``), its event stream to a private file, and kills its process group past the
  timeout; ``parse_stream`` reads what the turn reported.  No turn may start in a profile
  that owns the ledger or has no executor (``refusal``), or whose agent is not restricted to
  Olo's tools (``unrestricted``).

``triggers`` and ``trigger_events`` in ``olo/agent_trigger.db``, private to the agent's OS user,
are the record of the turns the appointment routing started, kept readable; nothing writes it.

Nothing here approves, executes, sends or touches Calendar; the trigger holds no operator
credential and writes nothing to the ledger.
"""

from __future__ import annotations

import json
import os
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

__all__ = [
    "BUDGET_KEY",
    "REVIEW",
    "Settings",
    "Turn",
    "agent_argv",
    "budget_refusal",
    "connect_store",
    "launch_turn",
    "parse_stream",
    "refusal",
    "unrestricted",
]

#: Outcomes that wait for a person.
REVIEW = ("review", "no_proposal", "failed", "interrupted")
#: Seconds a killed turn is waited for.
GRACE = 60


@dataclass(frozen=True)
class Settings:
    max_turns: int = 6
    runs_per_tick: int = 1
    runs_per_day: int = 12
    turn_seconds: int = 300
    #: Turns at one version of a work item (A53).  Not stated: no turn may start.
    attempts: Optional[int] = None

    def __post_init__(self) -> None:
        for name, low, high in (
            ("max_turns", 1, 12),
            ("runs_per_tick", 1, 5),
            ("runs_per_day", 1, 100),
            ("turn_seconds", 60, 1800),
            ("attempts", 1, 10),
        ):
            value = getattr(self, name)
            if name == "attempts" and value is None:
                continue
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} must be a whole number from {low} to {high}")


@dataclass(frozen=True)
class Turn:
    """What one agent turn reported in its event stream."""

    exit_code: int
    session_id: str = ""
    tools: tuple[str, ...] = ()
    tokens: int = 0
    error: str = ""
    ended: bool = False  # the stream carries the gateway's result: the turn is over


# ── store ─────────────────────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trigger_settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS triggers (
    key           TEXT PRIMARY KEY,
    contact_id    TEXT NOT NULL,
    commitment_id TEXT NOT NULL,
    source_doc_id TEXT NOT NULL,
    state         TEXT NOT NULL CHECK (state IN ('running', 'proposed', 'no_proposal',
                                                 'failed', 'interrupted', 'review', 'skipped')),
    reason        TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    runner_pid    INTEGER,
    session_id    TEXT NOT NULL DEFAULT '',
    exit_code     INTEGER,
    tokens        INTEGER,
    request_ids   TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS trigger_events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    key    TEXT NOT NULL,
    at     TEXT NOT NULL,
    event  TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_trigger_events_event ON trigger_events (event, at);
CREATE TRIGGER IF NOT EXISTS trigger_events_append_only_u BEFORE UPDATE ON trigger_events
BEGIN SELECT RAISE(ABORT, 'trigger_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trigger_events_append_only_d BEFORE DELETE ON trigger_events
BEGIN SELECT RAISE(ABORT, 'trigger_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS triggers_kept BEFORE DELETE ON triggers
BEGIN SELECT RAISE(ABORT, 'a trigger is never removed'); END;
CREATE TRIGGER IF NOT EXISTS triggers_settle_once BEFORE UPDATE OF state ON triggers
WHEN OLD.state != 'running' OR NEW.state = 'running'
BEGIN SELECT RAISE(ABORT, 'a request is started once and settled once'); END;
"""


def connect_store(path: Path) -> sqlite3.Connection:
    """The trigger's store at *path* (created 0600), with its schema."""
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    return conn


def enabled_at(store: sqlite3.Connection) -> Optional[str]:
    row = store.execute(
        "SELECT value FROM trigger_settings WHERE name='enabled_at'"
    ).fetchone()
    return row[0] if row else None


# ── the agent's turn ──────────────────────────────────────────────────────────


def parse_stream(lines: Iterable[str], exit_code: int) -> Turn:
    """A turn from ``hermes chat --format stream-json`` output (hermes_cli.stream_json)."""
    tools: list[str] = []
    session, tokens, error, ended = "", 0, "", False
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        kind = event.get("type") if isinstance(event, dict) else None
        if kind == "system":
            session = session or str(event.get("session_id") or "")
        elif kind == "tool_use":
            tools.append(str(event.get("name")))
        elif kind == "result":
            session = str(event.get("session_id") or session)
            tokens = int((event.get("tokens") or {}).get("total") or 0)
            error = str(event.get("error") or "")
            exit_code = exit_code or int(event.get("exit_code") or 0)
            ended = True
    return Turn(exit_code, session, tuple(tools), tokens, error, ended)


def _private(path: Path):
    return open(
        os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600),
        "w",
        encoding="utf-8",
    )


def launch_turn(argv: list[str], stream: Path, timeout: float) -> Turn:
    """Run one turn (*argv*), its events to *stream*, killed with its process group past
    *timeout* seconds."""
    with _private(stream) as out, _private(stream.with_suffix(".err")) as err:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            # detached-spawn: ok — awaited, and killed with its group, at the timeout
            start_new_session=True,
        )
        try:
            code, killed = proc.wait(timeout=timeout), ""
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            code, killed = proc.wait(timeout=GRACE), f"killed after {timeout:.0f}s"
    turn = parse_stream(stream.read_text(encoding="utf-8").splitlines(), code)
    if killed:
        return Turn(code, turn.session_id, turn.tools, turn.tokens, killed)
    return turn


def agent_argv(prompt: str, settings: Settings) -> list[str]:
    """``hermes chat`` one-shot, through the interpreter running this job (the install's,
    under the scheduler)."""
    return [
        sys.executable,
        "-m",
        "hermes_cli.main",
        "chat",
        "-q",
        prompt,
        "--max-turns",
        str(settings.max_turns),
        "--format",
        "stream-json",
    ]


# ── preconditions ─────────────────────────────────────────────────────────────


def refusal() -> str:
    """Why this profile may not start the business agent, or ''."""
    from olo.actions import ActionRefused, executor_socket
    from olo.paths import business_ledger, olo_home

    if (olo_home() / "olo.db").exists():
        return "this profile owns the ledger; the trigger runs in the business agent's profile"
    if business_ledger() is None:
        return "this profile has no business ledger (hermes olo link-ledger)"
    try:
        executor_socket()
    except ActionRefused as exc:
        return str(exc)
    return ""


#: The gateway's wall-clock bound on a turn, read from this profile when it creates the
#: session (the gateway refuses ``--run-budget``); killing the client does not end the turn.
BUDGET_KEY = "agent.run_budget_seconds"


def budget_refusal(settings: Settings) -> str:
    """Why a turn would run longer than ``turn_seconds`` at the gateway, or ''."""
    from hermes_cli.config import load_config_readonly

    agent = load_config_readonly().get("agent")
    value = agent.get("run_budget_seconds") if isinstance(agent, dict) else None
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if number and 0 < value <= settings.turn_seconds:
        return ""
    return (
        f"{BUDGET_KEY} is {value!r}, not a budget within turn_seconds"
        f" {settings.turn_seconds}"
    )


def unrestricted() -> list[str]:
    """What the agent could use beyond Olo's tools; empty when it is restricted to them."""
    from hermes_cli import plugins
    from olo import agent_profile

    plugins.discover_plugins()
    return agent_profile.violations()


def store_path() -> Path:
    from olo.paths import olo_home

    return olo_home() / "agent_trigger.db"
