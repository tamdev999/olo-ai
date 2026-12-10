"""olo/agent_trigger.py — the business agent, started on a customer's new request (ACTION_BOUNDARY §12).

A no-agent Hermes cron job in the business agent's own profile (``hermes olo agent-trigger
setup``) calls ``main`` every few minutes, as the agent's OS user.  Each run:

1. Reads the ledger, read-only, for what customers asked since the trigger was enabled: an
   email the ledger recorded as a customer's pending request on a commitment
   (``request_change`` or ``cancel``), and a customer's email Olo read but recorded nothing
   from (``UNRECORDED``).
2. Routes each one:

     agent     still the commitment's pending request; the commitment is scheduled; a change
               names a date or a period Olo schedules by itself; the message is recorded on this commitment only; no action on
               the commitment is past the operator's approval
               (with the context-first agent: also a verified customer's change request the
               ledger recorded on none of their two or more eligible appointments, because
               it names none: the agent may only ask which one, olo.clarify_action)
     review    anything else that is still open: an extraction that recorded nothing, a change
               with neither, one message on several commitments, a commitment not scheduled,
               an approved action in progress
     skipped   no longer the commitment's pending request (replaced or settled)

3. Claims an ``agent`` request once: the claim and its ``started`` event are committed before
   the turn starts, and nothing ever starts a claimed request again (a SQLite trigger refuses
   it), whether the turn ends, fails, or the process dies.  Then one turn of the real business
   agent, ``hermes chat -q`` in this profile with its own tools and restriction, bounded by
   ``--max-turns`` and by the profile's ``agent.run_budget_seconds`` (the gateway runs the
   turn and refuses ``--run-budget``; ``setup`` pins it to ``turn_seconds`` and no turn
   starts without it), and the client killed past ``turn_seconds``.  The prompt names
   ids only: the agent reads the request through ``olo_customer_context`` and can only
   propose, through the executor, for an operator's approval.
4. Records what the turn did, from its event stream checked against the executor's open
   requests: ``proposed`` (its proposals for this commitment, which the operator's queue
   already shows), ``no_proposal``, ``failed``; a turn a later run finds unfinished is
   ``interrupted``.  Every state but ``proposed`` and ``skipped`` waits for a person
   (``REVIEW``).

Bounds: at most ``runs_per_tick`` turns a run and ``runs_per_day`` in any 24 hours (counted
from the append-only ``started`` events), each at most ``max_turns`` model iterations and
``turn_seconds``; ``Settings`` refuses values outside fixed ceilings.

Audit: ``triggers`` (one row per request and its outcome) and ``trigger_events``
(append-only) in ``olo/agent_trigger.db``, and each turn's event stream in
``olo/agent_turns/``, all private to the agent's OS user.  A turn's Hermes session id ties
it to its transcript.

Nothing here approves, executes, sends or touches Calendar; the trigger holds no operator
credential and writes nothing to the ledger.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

__all__ = [
    "BUDGET_KEY",
    "PROMPT",
    "REVIEW",
    "Item",
    "Report",
    "Settings",
    "Turn",
    "budget_refusal",
    "connect_store",
    "enable",
    "launch_turn",
    "main",
    "parse_stream",
    "plan",
    "run",
]

PROMPT = (
    "Customer {contact} has sent a new request about their commitment {commitment} (their "
    "message {source}). Review their latest context and propose whatever action is needed, "
    "for my approval."
)
#: Extraction outcomes that recorded nothing and wait for a person (olo.commitments); model and
#: content errors are retried by the extraction stage itself.
UNRECORDED = ("rejected", "ledger_unresolved", "ledger_invalid")
#: The agent's tools whose answer names the request it proposed (olo.hermes_plugin; the
#: last is the context-first agent's, olo.context_first.tools).
PROPOSING = frozenset(
    {"olo_propose_reply", "olo_propose_calendar_move", "olo_propose_reschedule",
     "olo_submit_proposal"}
)
#: Outcomes that wait for a person.
REVIEW = ("review", "no_proposal", "failed", "interrupted")
#: Seconds past ``turn_seconds`` before a turn is killed, and again before a later run takes a
#: turn it cannot see finishing as interrupted.
GRACE = 60
_EMAIL = "email.content"
_DAY = timedelta(days=1)


@dataclass(frozen=True)
class Settings:
    max_turns: int = 6
    runs_per_tick: int = 1
    runs_per_day: int = 12
    turn_seconds: int = 300

    def __post_init__(self) -> None:
        for name, low, high in (
            ("max_turns", 1, 12),
            ("runs_per_tick", 1, 5),
            ("runs_per_day", 1, 100),
            ("turn_seconds", 60, 1800),
        ):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{name} must be a whole number from {low} to {high}")


@dataclass(frozen=True)
class Item:
    """One customer request, routed."""

    key: str
    contact_id: str
    commitment_id: str
    source_doc_id: str
    route: str  # agent | review | skipped
    reason: str = ""


@dataclass(frozen=True)
class Turn:
    """What one agent turn reported in its event stream."""

    exit_code: int
    session_id: str = ""
    tools: tuple[str, ...] = ()
    request_ids: tuple[str, ...] = ()
    tokens: int = 0
    error: str = ""
    ended: bool = False  # the stream carries the gateway's result: the turn is over


@dataclass
class Report:
    started: list[str] = field(default_factory=list)
    outcomes: dict[str, str] = field(default_factory=dict)  # key -> state, for this run
    waiting: list[str] = field(default_factory=list)  # eligible, over a bound

    @property
    def new_review(self) -> list[str]:
        return [k for k, s in self.outcomes.items() if s in REVIEW]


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


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _instant(text: str) -> datetime:
    at = datetime.fromisoformat(text)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def enable(store: sqlite3.Connection, now: datetime) -> str:
    """Start considering requests recorded from *now* on; an earlier start is kept."""
    store.execute(
        "INSERT OR IGNORE INTO trigger_settings (name, value) VALUES ('enabled_at', ?)",
        (_iso(now),),
    )
    return enabled_at(store) or ""


def enabled_at(store: sqlite3.Connection) -> Optional[str]:
    row = store.execute(
        "SELECT value FROM trigger_settings WHERE name='enabled_at'"
    ).fetchone()
    return row[0] if row else None


def _event(
    store: sqlite3.Connection, key: str, at: datetime, event: str, detail: str
) -> None:
    store.execute(
        "INSERT INTO trigger_events (key, at, event, detail) VALUES (?,?,?,?)",
        (key, _iso(at), event, detail),
    )


def _record(store: sqlite3.Connection, item: Item, at: datetime) -> bool:
    """Record a request routed to review or skipped, once."""
    store.execute("BEGIN IMMEDIATE")
    cur = store.execute(
        "INSERT OR IGNORE INTO triggers (key, contact_id, commitment_id, source_doc_id, state,"
        " reason, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (
            item.key,
            item.contact_id,
            item.commitment_id,
            item.source_doc_id,
            item.route,
            item.reason,
            _iso(at),
            _iso(at),
        ),
    )
    if cur.rowcount:
        _event(store, item.key, at, item.route, item.reason)
    store.execute("COMMIT")
    return bool(cur.rowcount)


def _claim(
    store: sqlite3.Connection, item: Item, at: datetime, settings: Settings
) -> str:
    """``claimed``, ``taken`` (another run has it) or ``budget`` (the day's turns are spent)."""
    store.execute("BEGIN IMMEDIATE")
    try:
        day = store.execute(
            "SELECT COUNT(*) FROM trigger_events WHERE event='started' AND at > ?",
            (_iso(at - _DAY),),
        ).fetchone()[0]
        if day >= settings.runs_per_day:
            return "budget"
        cur = store.execute(
            "INSERT OR IGNORE INTO triggers (key, contact_id, commitment_id, source_doc_id,"
            " state, created_at, updated_at, runner_pid) VALUES (?,?,?,?,'running',?,?,?)",
            (
                item.key,
                item.contact_id,
                item.commitment_id,
                item.source_doc_id,
                _iso(at),
                _iso(at),
                os.getpid(),
            ),
        )
        if not cur.rowcount:
            return "taken"
        _event(
            store,
            item.key,
            at,
            "started",
            f"pid {os.getpid()}; max_turns {settings.max_turns};"
            f" turn_seconds {settings.turn_seconds}",
        )
        store.execute("COMMIT")
        return "claimed"
    finally:
        if store.in_transaction:
            store.execute("ROLLBACK")


def _settle(
    store: sqlite3.Connection,
    key: str,
    at: datetime,
    state: str,
    reason: str,
    turn: Optional[Turn] = None,
    request_ids: Iterable[str] = (),
) -> None:
    ids = sorted(set(request_ids))
    store.execute("BEGIN IMMEDIATE")
    store.execute(
        "UPDATE triggers SET state=?, reason=?, updated_at=?, session_id=?, exit_code=?, tokens=?,"
        " request_ids=? WHERE key=? AND state='running'",
        (
            state,
            reason,
            _iso(at),
            turn.session_id if turn else "",
            turn.exit_code if turn else None,
            turn.tokens if turn else None,
            json.dumps(ids),
            key,
        ),
    )
    detail = {"reason": reason, "request_ids": ids}
    if turn is not None:
        detail.update(
            session_id=turn.session_id,
            exit_code=turn.exit_code,
            tokens=turn.tokens,
            tools=list(turn.tools),
        )
    _event(store, key, at, state, json.dumps(detail, sort_keys=True))
    store.execute("COMMIT")


# ── what customers asked ──────────────────────────────────────────────────────


def _on(request: dict[str, Any]) -> str:
    """What an executor request is about: its commitment, or for a clarification asking which
    appointment (olo.clarify_action) the email it answers."""
    action = request.get("action") or {}
    return str(action.get("commitment_id") or action.get("email") or "")


def _about(commitment_id: str, source_doc_id: str) -> str:
    """What a trigger item's proposals are about: its commitment, or, for a request recorded on
    none, its email."""
    return commitment_id or source_doc_id


def _dateless(
    ledger: sqlite3.Connection, commitment: str, source: str, state: dict[str, Any]
) -> str:
    """Why a change naming no date waits for a person, or "" when it names a period Olo
    schedules by itself (``olo.request_window``): the agent asks Olo for the slot."""
    from olo.calendar_action import requested_period

    period, why = requested_period(
        ledger, commitment, source,
        sent_at=state.get("pending_occurred_at"), current=state.get("scheduled_start"),
    )
    if period is not None:
        return ""
    if why:
        return f"the customer asked for a change in a period Olo cannot schedule by itself: {why}"
    return "the customer asked for a change but named no date"


def _request_items(
    ledger: sqlite3.Connection,
    since: datetime,
    known: set[str],
    open_requests: list[dict],
    context_first: bool = False,
) -> list[tuple[datetime, Item]]:
    from olo.ledger import STATUS_SCHEDULED, get_current_state

    rows = ledger.execute(
        "SELECT v.commitment_id, v.source_doc_id, v.action, v.proposed_date, v.recorded_at,"
        " c.contact_id FROM commitment_versions v JOIN commitments c ON c.id = v.commitment_id"
        " WHERE v.actor_role = 'customer' AND v.is_confirmed = 0 AND v.source_kind = ?"
        " ORDER BY v.id",
        (_EMAIL,),
    ).fetchall()
    out = []
    for commitment, source, action, proposed, recorded, contact in rows:
        key = f"request:{commitment}:{source}"
        at = _instant(recorded)
        if key in known or at < since:
            continue
        state = get_current_state(ledger, commitment) or {}
        spread = ledger.execute(
            "SELECT COUNT(DISTINCT commitment_id) FROM commitment_versions"
            " WHERE source_doc_id = ? AND actor_role = 'customer'",
            (source,),
        ).fetchone()[0]
        busy = sorted(
            {
                r["state"]
                for r in open_requests
                if _on(r) == commitment and r["state"] != "proposed"
            }
        )
        # The context-first agent reads the customer's words itself: no phrase reading here.
        dateless = (
            _dateless(ledger, commitment, source, state)
            if action == "request_change" and not proposed and not context_first
            else ""
        )
        refusals = (
            (
                state.get("pending_source_doc_id") != source,
                "skipped",
                "no longer the commitment's pending request",
            ),
            (
                state.get("status") != STATUS_SCHEDULED,
                "review",
                f"the commitment is {state.get('status') or 'not confirmed'}, not scheduled",
            ),
            (bool(dateless), "review", dateless),
            (spread > 1, "review", f"the message is recorded on {spread} commitments"),
            (
                bool(busy),
                "review",
                f"an action on this commitment is past the operator's approval ({', '.join(busy)})",
            ),
        )
        route, reason = next(
            ((r, why) for bad, r, why in refusals if bad), ("agent", "")
        )
        out.append((at, Item(key, contact, commitment, source, route, reason)))
    return out


def _asks_which(ledger: sqlite3.Connection, contact: str, doc: str) -> bool:
    """The email is a verified customer's change request naming none of their two or more
    eligible appointments: the context-first agent may ask which one (olo.clarify_action)."""
    from olo.clarify_action import eligible, unrecorded_request
    from olo.draft_action import DraftRefused

    try:
        found = unrecorded_request(ledger, doc)
    except DraftRefused:
        return False
    return found["contact_id"] == contact and len(
        eligible(ledger, contact, found["occurred_at"])) >= 2


def _unrecorded_items(
    ledger: sqlite3.Connection,
    since: datetime,
    known: set[str],
    context_first: bool = False,
) -> list[tuple[datetime, Item]]:
    from olo.commitments import message_doc_id
    from olo.signal_content import PREP_READY, load_prepared_signal

    marks = ",".join("?" * len(UNRECORDED))
    rows = ledger.execute(
        "SELECT r.source, r.signal_id, r.contact_id, r.commitment_outcome, r.commitment_reason,"
        " r.updated_at, s.payload FROM signal_resolution r JOIN signals s"
        "   ON s.source = r.source AND s.external_id = r.signal_id"
        " WHERE r.identity_status = 'resolved' AND r.commitment_status = 'unresolved'"
        f"   AND s.kind = ? AND r.commitment_outcome IN ({marks}) ORDER BY r.updated_at",
        (_EMAIL, *UNRECORDED),
    ).fetchall()
    out = []
    for source, signal_id, contact, outcome, why, updated, payload in rows:
        doc = message_doc_id(_EMAIL, json.loads(payload), source, signal_id)
        key = f"unrecorded:{doc}"
        at = _instant(updated)
        if key in known or at < since:
            continue
        prep = load_prepared_signal(ledger, source, signal_id)
        if prep.status != PREP_READY or prep.actor_role != "customer":
            continue
        if context_first and outcome == "ledger_unresolved" and _asks_which(
                ledger, contact, doc):
            out.append((at, Item(key, contact, "", doc, "agent", "")))
            continue
        reason = (
            f"Olo recorded nothing from it (extraction {outcome}: {why or 'no reason'})"
        )
        out.append((at, Item(key, contact, "", doc, "review", reason)))
    return out


def plan(
    ledger: sqlite3.Connection,
    store: sqlite3.Connection,
    open_requests: list[dict],
    since: Optional[str] = None,
    *,
    context_first: bool = False,
) -> list[Item]:
    """Every request not yet considered, oldest first, routed; nothing is recorded."""
    start = since or enabled_at(store)
    if start is None:
        raise SystemExit(
            "olo agent-trigger: not enabled here (hermes olo agent-trigger setup)"
        )
    known = {r[0] for r in store.execute("SELECT key FROM triggers")}
    found = _request_items(ledger, _instant(start), known, open_requests, context_first)
    found += _unrecorded_items(ledger, _instant(start), known, context_first)
    return [item for _, item in sorted(found, key=lambda pair: pair[0])]


# ── one run ───────────────────────────────────────────────────────────────────


def _alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _interrupted(
    store: sqlite3.Connection,
    settings: Settings,
    now: datetime,
    open_requests: list[dict],
    alive: Callable[[Optional[int]], bool],
    report: Report,
) -> None:
    """Settle the turns a dead or overdue run left ``running``; they are never started again."""
    limit = timedelta(seconds=settings.turn_seconds + 2 * GRACE)
    for row in store.execute("SELECT * FROM triggers WHERE state='running'").fetchall():
        started = _instant(row["created_at"])
        if alive(row["runner_pid"]) and now - started < limit:
            continue
        ids = [
            r["request_id"]
            for r in open_requests
            if _on(r) == _about(row["commitment_id"], row["source_doc_id"])
            and _instant(r["created_at"]) >= started
        ]
        reason = "the turn was not seen to finish; it is never started again"
        if ids:
            reason += "; the executor has proposals made since it started"
        _settle(store, row["key"], now, "interrupted", reason, request_ids=ids)
        report.outcomes[row["key"]] = "interrupted"


def _outcome(
    item: Item, turn: Turn, open_requests: list[dict]
) -> tuple[str, str, list[str]]:
    by_id = {r["request_id"]: r for r in open_requests}
    about = _about(item.commitment_id, item.source_doc_id)
    ours = [i for i in turn.request_ids if _on(by_id.get(i, {})) == about]
    others = [i for i in turn.request_ids if i not in ours]
    if others:
        return (
            "review",
            "the agent proposed for another commitment, or a request the executor"
            f" does not hold open: {', '.join(others)}",
            list(turn.request_ids),
        )
    if ours:
        note = (
            f"; the turn then ended with exit code {turn.exit_code}"
            if turn.exit_code
            else ""
        )
        return "proposed", f"in the operator's queue{note}", ours
    if turn.exit_code:
        return (
            "failed",
            f"the turn ended with exit code {turn.exit_code}: {turn.error}"[:500],
            [],
        )
    return "no_proposal", f"the agent proposed nothing (session {turn.session_id})", []


def run(
    ledger: sqlite3.Connection,
    store: sqlite3.Connection,
    settings: Settings,
    *,
    open_requests: Callable[[], list[dict]],
    launch: Callable[[str, Item], Turn],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    alive: Callable[[Optional[int]], bool] = _alive,
    context_first: bool = False,
) -> Report:
    """One run (module docstring).  *open_requests* is the executor's view, *launch* one turn
    (which, *context_first*, starts the context-first agent: olo.context_first)."""
    report = Report()
    _interrupted(store, settings, now(), open_requests(), alive, report)
    for item in plan(ledger, store, open_requests(), context_first=context_first):
        if item.route != "agent":
            if _record(store, item, now()):
                report.outcomes[item.key] = item.route
            continue
        if len(report.started) >= settings.runs_per_tick:
            report.waiting.append(item.key)
            continue
        claim = _claim(store, item, now(), settings)
        if claim == "budget":
            report.waiting.append(item.key)
            continue
        if claim == "taken":
            continue
        report.started.append(item.key)
        prompt = PROMPT.format(
            contact=item.contact_id,
            commitment=item.commitment_id,
            source=item.source_doc_id,
        )
        try:
            turn = launch(prompt, item)
        # health: allow BLE001 -- the turn's failure is its outcome
        except Exception as exc:
            turn = Turn(exit_code=-1, error=f"{type(exc).__name__}: {exc}")
        try:
            held = open_requests()
        # health: allow BLE001 -- recorded; the operator's queue still has the proposals
        except Exception as exc:
            state, ids = "review", list(turn.request_ids)
            reason = f"the executor could not be read after the turn: {type(exc).__name__}: {exc}"
        else:
            state, reason, ids = _outcome(item, turn, held)
        _settle(store, item.key, now(), state, reason, turn, ids)
        report.outcomes[item.key] = state
    return report


# ── the agent's turn ──────────────────────────────────────────────────────────


def parse_stream(lines: Iterable[str], exit_code: int) -> Turn:
    """A turn from ``hermes chat --format stream-json`` output (hermes_cli.stream_json)."""
    tools: list[str] = []
    ids: list[str] = []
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
        elif kind == "tool_result" and event.get("name") in PROPOSING:
            ids += _proposed(event.get("output"))
        elif kind == "result":
            session = str(event.get("session_id") or session)
            tokens = int((event.get("tokens") or {}).get("total") or 0)
            error = str(event.get("error") or "")
            exit_code = exit_code or int(event.get("exit_code") or 0)
            ended = True
    return Turn(exit_code, session, tuple(tools), tuple(ids), tokens, error, ended)


def _proposed(output: object) -> list[str]:
    try:
        answer = json.loads(str(output or ""))
    except ValueError:
        return []
    if not isinstance(answer, dict) or answer.get("status") != "proposed":
        return []
    rid = answer.get("request_id")
    return [rid] if isinstance(rid, str) else []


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
            # A turn left running by a dead run can only propose; the next run records it.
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
        return Turn(
            code, turn.session_id, turn.tools, turn.request_ids, turn.tokens, killed
        )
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


# ── the job ───────────────────────────────────────────────────────────────────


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
        f" {settings.turn_seconds} (hermes olo agent-trigger setup sets it)"
    )


def _unrestricted() -> list[str]:
    from hermes_cli import plugins
    from olo import agent_profile

    plugins.discover_plugins()
    return agent_profile.violations()


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="olo.agent_trigger")
    for name, default in vars(Settings()).items():
        p.add_argument(f"--{name.replace('_', '-')}", type=int, default=default)
    return p


def settings_of(args: argparse.Namespace) -> Settings:
    return Settings(**{k: getattr(args, k) for k in vars(Settings())})


def store_path() -> Path:
    from olo.paths import olo_home

    return olo_home() / "agent_trigger.db"


def main(argv: Optional[list[str]] = None) -> int:
    """The cron job: 0 when nothing new waits for a person, 1 otherwise (Hermes records a
    failed run), 3 when the executor cannot be reached (no turn starts)."""
    from olo.actions import ActionRefused, ExecutorUnavailable, open_ledger, pending
    from olo.paths import olo_home

    try:
        settings = settings_of(parser().parse_args(argv))
    except ValueError as exc:
        print(f"olo agent-trigger: {exc}", file=sys.stderr)
        return 1
    why = refusal() or budget_refusal(settings) or "; ".join(_unrestricted())
    if why:
        print(f"olo agent-trigger: refused: {why}", file=sys.stderr)
        return 1
    turns = olo_home() / "agent_turns"
    turns.mkdir(mode=0o700, exist_ok=True)
    ledger, store = open_ledger(), connect_store(store_path())
    from olo.context_first import flag

    context_first = flag.enabled()

    def launch(prompt: str, item: Item) -> Turn:
        from olo import agent_scope

        run = ""
        if context_first:  # the run, bound to this customer, and its code-built context
            from olo.context_first.prompt import start

            prompt, run = start(ledger, contact_id=item.contact_id,
                                commitment_id=item.commitment_id,
                                source_doc_id=item.source_doc_id)

        name = f"{_iso(datetime.now(UTC))[:19].replace(':', '')}-"
        name += hashlib.sha256(item.key.encode()).hexdigest()[:12] + ".jsonl"
        seconds = settings.turn_seconds + GRACE
        # The turn's tools answer this customer and this commitment only (M4 review F3), for
        # as long as the gateway may run it: past turn_seconds unless the client saw it end.
        lasts = timedelta(seconds=seconds)
        with agent_scope.held(item.contact_id, item.commitment_id, lasts, run=run) as scope:
            turn = launch_turn(agent_argv(prompt, settings), turns / name, seconds)
            if turn.ended:
                scope.ended()
            return turn

    try:
        report = run(
            ledger,
            store,
            settings,
            open_requests=lambda: pending(ledger),
            launch=launch,
            context_first=context_first,
        )
    except (ExecutorUnavailable, ActionRefused) as exc:
        print(
            f"olo agent-trigger: the executor cannot be reached: {exc}", file=sys.stderr
        )
        return 3
    finally:
        ledger.close()
        store.close()
    for key, state in report.outcomes.items():
        print(f"olo agent-trigger: {state}: {key}")
    if report.waiting:
        print(
            f"olo agent-trigger: {len(report.waiting)} request(s) wait for the next run"
            " (runs_per_tick or runs_per_day)",
            file=sys.stderr,
        )
    if report.new_review:
        print(
            f"olo agent-trigger: {len(report.new_review)} request(s) wait for a person"
            " (hermes olo agent-trigger status)",
            file=sys.stderr,
        )
        return 1
    return 0
