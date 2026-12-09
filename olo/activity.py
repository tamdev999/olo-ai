"""olo/activity.py - a read-only, timestamped feed of what Olo actually did (``olo activity``).

    wsl -d Ubuntu-22.04 -- olo activity --follow

Every line is a record some part of Olo already wrote; the feed invents nothing, keeps no
state on disk and never writes.  Each line ends with the record it came from
(``<exec#118>`` is row 118 of the executor's ``events``), so it can be traced.

  ===========  ==================================================  ===========================
  lane         what                                                read from
  ===========  ==================================================  ===========================
  GMAIL        ingestion runs that stored something or failed;     ledger ``audit_events``,
               each customer email Olo read and what it made of it ``signal_resolution``
  CALENDAR     Calendar sync; availability searches, chosen and    ledger ``audit_events``,
               checked slots; real moves                           agent tool results,
                                                                   executor ``events``
  LEDGER       commitment versions - the authoritative record      ledger
                                                                   ``commitment_versions``
  AGENT        a turn starting and how it ended; the customer      ``agent_trigger.db``,
               context it read                                     agent ``state.db`` messages
  HINDSIGHT    recall the agent's context call actually made (or   agent ``state.db`` (the
               that it was not consulted); memory updates, service context call's ``memory``),
               restarts, health changes - derived, never           ledger ``hindsight_*``
               authoritative
  EXECUTOR     proposals, claims, send attempts, failures,         executor ``events``
               reconciliation
  OPERATOR     approvals and rejections                            executor ``events``
  ===========  ==================================================  ===========================

Hindsight is named only where a record shows it: the agent's ``olo_customer_context`` result
carries ``memory.status`` - ``ok`` (recall ran), ``unavailable: ...`` (it failed; the agent got
the ledger only) or ``not_configured`` (not consulted).

Sanitised by construction: only identifiers, states, counts, times and Olo's own short
reasons are taken from records; message subjects and bodies, names, recipients, memory
texts and the customer's words are never read into a line.  Every line still passes
``clean``: addresses and token-like strings masked, control characters removed (a record
cannot drive the terminal), length capped.

Read-only: every database is opened ``mode=ro`` with ``query_only``, afresh on each poll, so
a database that is missing, locked or replaced is reported once and picked up again.
Following polls every few seconds; after a quiet spell it prints one line from the
pipeline's own health records (when Gmail and Calendar were last checked, Hindsight's
supervised state) so an idle feed is visibly alive.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import time
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from olo.executor.protocol import MOVE_OPERATION, OPERATION as DRAFT_OPERATION, SEND_OPERATION

__all__ = ["Event", "Feed", "Lane", "Paths", "clean", "main"]

QUIET_AFTER = timedelta(minutes=10)
MAX_TEXT = 220


class Lane(Enum):
    GMAIL = "GMAIL"
    CALENDAR = "CALENDAR"
    LEDGER = "LEDGER"
    AGENT = "AGENT"
    HINDSIGHT = "HINDSIGHT"
    EXECUTOR = "EXECUTOR"
    OPERATOR = "OPERATOR"
    VIEWER = "viewer"


@dataclass(frozen=True)
class Event:
    at: datetime
    lane: Lane
    text: str
    ref: str = ""


@dataclass(frozen=True)
class Paths:
    ledger: Path
    executor: Path
    agent: Path
    trigger: Path

    @classmethod
    def under(cls, root: Path) -> Paths:
        """The layout olo.executor.install provisions under one business's root."""
        return cls(ledger=root / "ledger" / "olo.db", executor=root / "exec" / "state" / "exec.db",
                   agent=root / "agent" / "state.db", trigger=root / "agent" / "olo" / "agent_trigger.db")


# ── Sanitising ────────────────────────────────────────────────────────────────

_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SECRET = re.compile(r"(?i)\b(bearer\s+|(?:token|secret|password|api[_-]?key|key)\s*[=:]\s*)\S+"
                     r"|\bya29\.\S+|\b1//\S+|\bsk-[A-Za-z0-9_-]{8,}")
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069]+")


def clean(text: object, limit: int = MAX_TEXT) -> str:
    """One safe line: addresses and token-like values masked, no control characters."""
    s = _CONTROL.sub(" ", str(text))
    s = _SECRET.sub(lambda m: (m.group(1) or "") + "<redacted>", s)
    s = _ADDRESS.sub("<address>", s)
    s = " ".join(s.split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _short(value: Optional[str], n: int = 8) -> str:
    return (value or "?")[:n]


def _customer(contact_id: Optional[str]) -> str:
    return f"customer {_short(contact_id, 10)}"


def _appointment(commitment_id: Optional[str]) -> str:
    return f"appointment {_short(commitment_id)}"


# ── Time ──────────────────────────────────────────────────────────────────────

def _instant(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), UTC)
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _local(at: datetime) -> str:
    return at.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def _clock(value: Any) -> str:
    at = _instant(value)
    return at.astimezone().strftime("%H:%M") if at else "never"


def _slot(start: Any, end: Any = None) -> str:
    """``Mon Dec 14 09:00-10:00`` in the slot's own zone (as the business booked it)."""
    a, b = _instant(start), _instant(end)
    if a is None:
        return "?"
    out = a.strftime("%a %b %d %H:%M")
    return out + (f"-{b.strftime('%H:%M')}" if b else "")


def _utc_text(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# ── Reading ───────────────────────────────────────────────────────────────────

def _open(path: Path) -> sqlite3.Connection:
    """Read-only, never creating anything: ``mode=ro`` and ``query_only``.

    A WAL database whose ``-wal``/``-shm`` are absent (every writer closed, all checkpointed)
    is read ``immutable``: an ordinary read-only open would create both files beside it, as
    root, in the owner's directory.  While a writer has it open they exist and the read is an
    ordinary WAL reader's.
    """
    try:
        with open(path, "rb") as f:
            header = f.read(20)
    except FileNotFoundError:
        raise FileNotFoundError(f"{path} does not exist") from None
    except PermissionError:
        raise PermissionError(f"no permission to read {path}") from None
    settled = header[18:19] == b"" and not all(
        path.with_name(path.name + suffix).exists() for suffix in ("-wal", "-shm"))
    uri = f"file:{urllib.parse.quote(path.as_posix())}?mode=ro" + ("&immutable=1" if settled else "")
    conn = sqlite3.connect(uri, uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = 1")
    return conn


def _json(text: Any) -> Any:
    try:
        return json.loads(text) if text else None
    except (TypeError, ValueError):
        return None


@dataclass
class _Cursor:
    after: int = 0                       # last row id seen
    mark: str = ""                       # last timestamp seen (tables without a row id)
    seen: set = field(default_factory=set)


@dataclass(frozen=True)
class _Source:
    db: str                              # Paths field
    label: str
    read: Callable[[sqlite3.Connection, _Cursor, Optional[str]], list[Event]]


# ledger audit_events ─ ingestion runs and ledger housekeeping

_RUNNER_LANE = {"runner:gmail_livetest": Lane.GMAIL, "runner:gcal_livetest": Lane.CALENDAR}


def _runner_lane(actor: str) -> Lane:
    if actor in _RUNNER_LANE:
        return _RUNNER_LANE[actor]
    return Lane.CALENDAR if "gcal" in actor else Lane.GMAIL if "gmail" in actor else Lane.LEDGER


def _audit_text(action: str, detail: dict, lane: Lane, failing: set, actor: str) -> Optional[str]:
    what = "Gmail ingestion" if lane is Lane.GMAIL else "Calendar sync"
    if action == "run.failed":
        failing.add(actor)
        return f"{what} failed: {detail.get('error') or 'no reason recorded'}"
    if action == "run.succeeded" and actor in failing:
        failing.discard(actor)
        return f"{what} working again"
    if action == "batch.committed" and (detail.get("inserted") or 0) > 0:
        return f"{what} stored {detail['inserted']} new record(s)"
    return {
        "run.partial": f"{what} finished partially",
        "signal.conflict": f"{what}: a record changed after it was stored (kept the first)",
        "extraction.rejected_requeued": "a rejected email was queued to be read again"
                                        f" (extraction version {detail.get('extraction_version', '?')})",
        "ledger.calendar_slot_restored": f"{_appointment(detail.get('commitment_id'))}:"
                                         " Calendar slot restored in the ledger",
        "google.connected": "Google account connected",
        "setup.completed": f"{detail.get('source', '?')} ingestion set up",
    }.get(action)


def _audit(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    out = []
    rows = conn.execute("SELECT id, at, actor, action, detail FROM audit_events WHERE id > ?"
                        + (" AND at >= ?" if since else "") + " ORDER BY id",
                        (cur.after, since) if since else (cur.after,)).fetchall()
    for r in rows:
        cur.after = r["id"]
        lane = _runner_lane(r["actor"] or "")
        text = _audit_text(r["action"], _json(r["detail"]) or {}, lane, cur.seen, r["actor"] or "")
        if text:
            out.append(Event(_instant(r["at"]), lane, text, f"audit#{r['id']}"))
    return out


# ledger signal_resolution ─ what Olo made of each email

_OUTCOME = {
    "applied": "recognised a request about {appt} and recorded it (ledger v{ver})",
    "no_change": "nothing new for {appt}",
    "no_commitment": "no appointment request in it",
    "rejected": "not recorded: extraction rejected; waiting for operator review",
    "ledger_unresolved": "not recorded: the ledger could not match it; waiting for review",
    "ledger_invalid": "not recorded: the ledger refused it; waiting for review",
    "stale_revision": "an older revision; skipped",
}


def _resolution_text(r: sqlite3.Row) -> Optional[str]:
    who = (_customer(r["contact_id"]) if r["identity_status"] == "resolved"
           else "an unverified sender")
    msg = _message_ref(r["external_id"])
    if r["identity_status"] != "resolved":
        return f"email {msg} from {who}: no customer matched, nothing recorded"
    if r["commitment_outcome"] == "calendar_authoritative":
        return (f"email {msg} is Olo's own reply to {who}: Calendar stays authoritative,"
                " nothing recorded")
    template = _OUTCOME.get(r["commitment_outcome"] or "")
    if template is None:
        return None
    return f"email {msg} from {who}: " + template.format(
        appt=_appointment(r["commitment_id"]), ver=r["commitment_version"] or "?")


def _message_ref(external_id: Optional[str]) -> str:
    """``gmail:<id>`` from the signal's external id (``c:<id>``, ``h123:<id>:...``)."""
    parts = (external_id or "").split(":")
    return f"gmail:{parts[1]}" if len(parts) > 1 else (external_id or "?")


def _resolutions(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    out = []
    rows = conn.execute(
        "SELECT r.signal_id, r.identity_status, r.contact_id, r.commitment_status,"
        " r.commitment_id, r.commitment_version, r.commitment_outcome, r.updated_at,"
        " s.external_id FROM signal_resolution r JOIN signals s"
        "   ON s.external_id = r.signal_id AND s.source = r.source"
        " WHERE s.kind IN ('email.content', 'email.sent') AND r.updated_at >= ?"
        " AND (r.commitment_status IN ('resolved', 'unresolved') OR r.identity_status = 'unresolved')"
        " ORDER BY r.updated_at", (max(cur.mark, since or ""),)).fetchall()
    for r in rows:
        cur.mark = max(cur.mark, r["updated_at"])
        key = (r["signal_id"], r["identity_status"], r["commitment_outcome"])
        if key in cur.seen or r["commitment_outcome"] == "superseded":
            continue
        cur.seen.add(key)
        text = _resolution_text(r)
        if text:
            out.append(Event(_instant(r["updated_at"]), Lane.GMAIL, text, f"signal:{r['signal_id']}"))
    return out


# ledger commitment_versions ─ the authoritative record

def _version_text(r: sqlite3.Row) -> str:
    head = f"{_appointment(r['commitment_id'])} v{r['version']}: "
    origin = "from Calendar" if (r["source_kind"] or "").startswith("calendar") else "from email"
    when = r["confirmed_start"] or r["confirmed_date"]
    if r["is_confirmed"]:
        return head + f"{r['action']} by the {r['actor_role']}: in force for {when} ({origin})"
    asked = r["proposed_start"] or r["proposed_date"]
    return head + (f"{r['actor_role']} asked to {r['action'].replace('request_', '')}"
                   + (f" to {asked}" if asked else " (no new date named)")
                   + f"; a request, not confirmed ({origin})")


def _versions(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    rows = conn.execute("SELECT * FROM commitment_versions WHERE id > ?"
                        + (" AND recorded_at >= ?" if since else "") + " ORDER BY id",
                        (cur.after, since) if since else (cur.after,)).fetchall()
    out = []
    for r in rows:
        cur.after = r["id"]
        out.append(Event(_instant(r["recorded_at"]), Lane.LEDGER, _version_text(r),
                         f"ledger.version#{r['id']}"))
    return out


# ledger hindsight_* ─ the supervised server and the memory projection

def _hs_events(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    rows = conn.execute("SELECT id, at, event, detail FROM hindsight_service_events WHERE id > ?"
                        + (" AND at >= ?" if since else "") + " ORDER BY id",
                        (cur.after, since) if since else (cur.after,)).fetchall()
    out = []
    for r in rows:
        cur.after = r["id"]
        detail = f": {r['detail']}" if r["detail"] else ""
        out.append(Event(_instant(r["at"]), Lane.HINDSIGHT, f"service {r['event']}{detail}",
                         f"hindsight.event#{r['id']}"))
    return out


def _hs_health(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    """A change of the supervisor's verdict (the first reading only sets the baseline)."""
    r = conn.execute("SELECT status, consecutive_failures, last_check_at, detail"
                     " FROM hindsight_service_state WHERE id=1").fetchone()
    if r is None:
        return []
    status = r["status"]
    previous, cur.mark = cur.mark, status
    if not previous or previous == status:
        return []
    failures = f" ({r['consecutive_failures']} failed checks)" if r["consecutive_failures"] else ""
    detail = f": {r['detail']}" if r["detail"] and status != "healthy" else ""
    return [Event(_instant(r["last_check_at"]) or datetime.now(UTC), Lane.HINDSIGHT,
                  f"health {previous} -> {status}{failures}{detail}", "hindsight.state")]


def _hs_operations(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    rows = conn.execute(
        "SELECT operation_id, kind, status, doc_count, submitted_at, settled_at,"
        " COALESCE(settled_at, submitted_at) AS at FROM hindsight_operations"
        " WHERE COALESCE(settled_at, submitted_at) >= ? ORDER BY at",
        (max(cur.mark, since or ""),)).fetchall()
    out = []
    for r in rows:
        cur.mark = max(cur.mark, r["at"])
        if (r["operation_id"], r["status"]) in cur.seen:
            continue
        cur.seen.add((r["operation_id"], r["status"]))
        out.append(Event(_instant(r["at"]), Lane.HINDSIGHT,
                         f"memory {r['kind'] or 'update'} of {r['doc_count']} document(s):"
                         f" {r['status']} (derived from the ledger's records, not authoritative)",
                         f"hindsight.op:{_short(r['operation_id'], 12)}"))
    return out


def _hs_reconcile(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    rows = conn.execute("SELECT id, at, trigger, status, report FROM hindsight_reconciliations"
                        " WHERE id > ?" + (" AND at >= ?" if since else "") + " ORDER BY id",
                        (cur.after, since) if since else (cur.after,)).fetchall()
    out = []
    for r in rows:
        cur.after = r["id"]
        rep = _json(r["report"]) or {}
        counts = ", ".join(f"{k} {rep[k]}" for k in ("server_documents", "missing", "drifted")
                           if k in rep)
        out.append(Event(_instant(r["at"]), Lane.HINDSIGHT,
                         f"memory bank checked against the ledger after {r['trigger']}:"
                         f" {r['status']}" + (f" ({counts})" if counts else ""),
                         f"hindsight.reconcile#{r['id']}"))
    return out


# executor events ─ proposals, approvals, real writes

_NOUN = {MOVE_OPERATION: "Calendar move", SEND_OPERATION: "email reply",
         DRAFT_OPERATION: "email draft"}


def _operation(action: dict) -> str:
    return str(action.get("operation") or "?")


def _noun(action: dict) -> str:
    return _NOUN.get(_operation(action), _operation(action))


def _proposal(action: dict) -> tuple[Lane, str]:
    if _operation(action) == MOVE_OPERATION:
        reply = (f" + confirmation reply {_short(action['confirmation'], 12)}, sent after the move"
                 if action.get("confirmation") else "")
        to = action.get("to") or {}
        return Lane.EXECUTOR, (f"proposed: move {_appointment(action.get('commitment_id'))} to "
                               f"{_slot(to.get('start'), to.get('end'))}{reply};"
                               " waiting for operator approval")
    if action.get("after"):
        return Lane.EXECUTOR, (f"proposed: {_noun(action)} in the customer's thread, sent only"
                               f" after {_short(action['after'], 12)}")
    return Lane.EXECUTOR, (f"proposed: {_noun(action)} for {_appointment(action.get('commitment_id'))};"
                           " waiting for operator approval")


def _executed(action: dict, detail: str) -> tuple[Lane, str]:
    op = _operation(action)
    if op == MOVE_OPERATION:
        to = action.get("to") or {}
        return Lane.CALENDAR, (f"Calendar event moved: {_appointment(action.get('commitment_id'))}"
                               f" now {_slot(to.get('start'), to.get('end'))} (Google accepted)")
    if op == SEND_OPERATION:
        return Lane.GMAIL, "email sent: " + (detail.removeprefix("created: ") or "Gmail accepted")
    if op == DRAFT_OPERATION:
        return Lane.GMAIL, "reply draft created in Gmail: " + (detail.removeprefix("created: ") or "created")
    return Lane.EXECUTOR, f"{op} done: {detail or 'created'}"


def _slot_chosen(detail: str) -> tuple[Lane, str]:
    """``<commitment>: <start>: <why>`` as the executor records it."""
    commitment, _, rest = detail.partition(": ")
    start, _, why = rest.partition(": ")
    if not _instant(start):
        return Lane.CALENDAR, f"slot chosen: {detail}"
    return Lane.CALENDAR, f"slot chosen for {_appointment(commitment)}: {_slot(start)} ({why})"


def _exec_line(event: str, detail: str, actor: str, action: dict) -> Optional[tuple[Lane, str]]:
    noun, who = _noun(action), actor or "operator"
    lines: dict[str, Callable[[], Optional[tuple[Lane, str]]]] = {
        "proposed": lambda: _proposal(action),
        "slot_chosen": lambda: _slot_chosen(detail),
        "availability_checked": lambda: (Lane.CALENDAR, f"availability re-checked before proposing: {detail}"),
        "approved": lambda: (Lane.OPERATOR, f"{who} approved the {noun} (approval {_short(detail, 12)})"),
        "rejected": lambda: (Lane.OPERATOR, f"{who} rejected the {noun}: {detail or 'no reason given'}"),
        "claimed": lambda: (Lane.EXECUTOR, f"{noun} claimed for execution"),
        "dispatched": lambda: (Lane.EXECUTOR, f"{noun} dispatched to Google ({detail})"),
        "executed": lambda: _executed(action, detail),
        "not_created": lambda: (Lane.GMAIL if _operation(action).startswith("gmail") else Lane.CALENDAR,
                                f"{noun} failed before reaching Google ({detail}); nothing was"
                                " created; it waits for an operator"),
        "reconciliation_required": lambda: (Lane.EXECUTOR, f"{noun} outcome unknown, reconciliation"
                                            f" required: {detail}"),
        "looked_up": lambda: (Lane.OPERATOR, f"{who} reconciled the {noun} against what Google holds"),
        "superseded": lambda: (Lane.EXECUTOR, f"proposal replaced by {_short(detail, 12)}"),
        "request_refused": lambda: (Lane.EXECUTOR, f"refused a proposal: {detail}"),
        "duplicate_execute": lambda: (Lane.EXECUTOR, f"{noun}: a second execute was refused (already done)"),
    }
    make = lines.get(event)
    return make() if make else None


def _exec_events(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    rows = conn.execute("SELECT id, at, request_id, event, actor, detail FROM events WHERE id > ?"
                        + (" AND at >= ?" if since else "") + " ORDER BY id",
                        (cur.after, since) if since else (cur.after,)).fetchall()
    ids = sorted({r["request_id"] for r in rows if r["request_id"]})
    actions = {}
    if ids:
        marks = ",".join("?" * len(ids))
        actions = {r["request_id"]: _json(r["action_json"]) or {} for r in conn.execute(
            f"SELECT request_id, action_json FROM requests WHERE request_id IN ({marks})", ids)}
    out = []
    for r in rows:
        cur.after = r["id"]
        rid = r["request_id"] or ""
        line = _exec_line(r["event"], r["detail"] or "", r["actor"] or "", actions.get(rid, {}))
        if line:
            lane, text = line
            suffix = f" [{_short(rid, 12)}]" if rid else ""
            out.append(Event(_instant(r["at"]), lane, text + suffix, f"exec#{r['id']}"))
    return out


# agent_trigger.db ─ autonomous turns

_ENDED = {"proposed": "proposed", "review": "needs review", "no_proposal": "proposed nothing",
          "failed": "failed", "interrupted": "was interrupted", "skipped": "skipped"}


def _trigger_text(event: str, key: str, detail: str) -> Optional[str]:
    parts = key.split(":")
    about = (f"{_appointment(parts[1])}, message gmail:{parts[-1]}" if parts[0] == "request"
             and len(parts) >= 4 else f"message gmail:{parts[-1]}")
    if event == "started":
        return f"turn started on its own for {about}"
    if event not in _ENDED:
        return None
    d = _json(detail)
    if not isinstance(d, dict):
        return f"{about}: {_ENDED[event]}: {detail}"
    tools = ", ".join(d.get("tools") or []) or "none"
    reqs = ", ".join(_short(i, 12) for i in d.get("request_ids") or []) or "none"
    return (f"turn finished for {about}: {_ENDED[event]} ({d.get('reason', '')}); requests {reqs};"
            f" tools {tools}; tokens {d.get('tokens', '?')}")


def _trigger_events(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    rows = conn.execute("SELECT id, key, at, event, detail FROM trigger_events WHERE id > ?"
                        + (" AND at >= ?" if since else "") + " ORDER BY id",
                        (cur.after, since) if since else (cur.after,)).fetchall()
    out = []
    for r in rows:
        cur.after = r["id"]
        text = _trigger_text(r["event"], r["key"] or "", r["detail"] or "")
        if text:
            out.append(Event(_instant(r["at"]), Lane.AGENT, text, f"trigger#{r['id']}"))
    return out


# agent state.db ─ the tool results the agent actually received

def _context_lines(d: dict) -> list[tuple[Lane, str]]:
    who = d.get("identity") or {}
    if who.get("status") != "verified":
        return [(Lane.AGENT, f"customer lookup: identity {who.get('status', '?')}; no customer data"
                             " returned")]
    cid = (d.get("customer") or {}).get("contact_id") or who.get("contact_id")
    lines = [(Lane.AGENT, f"read {_customer(cid)}'s context: {len(d.get('current') or [])}"
                          " commitment(s) from the ledger (authoritative)")]
    memory = d.get("memory") or {}
    status = str(memory.get("status") or "missing")
    if status == "ok":
        groups = {g: len(memory.get(g) or []) for g in
                  ("supporting", "no_longer_true", "unconfirmed", "uncertain", "context")}
        total = sum(groups.values())
        detail = ", ".join(f"{n} {g.replace('_', ' ')}" for g, n in groups.items() if n)
        lines.append((Lane.HINDSIGHT, f"recall for {_customer(cid)}: {total} memories"
                                      + (f" ({detail})" if detail else "")
                                      + "; supporting narrative only, checked against the ledger"))
    elif status.startswith("unavailable"):
        lines.append((Lane.HINDSIGHT, f"recall for {_customer(cid)} failed ({status});"
                                      " the agent had the ledger only"))
    else:
        lines.append((Lane.HINDSIGHT, f"not consulted for {_customer(cid)} ({status})"))
    return lines


def _slot_lines(d: dict) -> list[tuple[Lane, str]]:
    rules = d.get("rules") or {}
    span = f"{d.get('first_day', '?')} to {d.get('last_day', '?')} ({rules.get('time_zone', '?')})"
    slot = d.get("slot") or {}
    if slot.get("start"):
        return [(Lane.CALENDAR, f"agent searched availability {span}: earliest open slot "
                                f"{_slot(slot.get('start'), slot.get('end'))}")]
    return [(Lane.CALENDAR, f"agent searched availability {span}: no open slot")]


def _proposal_result(d: dict) -> list[tuple[Lane, str]]:
    if d.get("request_id"):
        return []                       # the executor's own 'proposed' line covers it
    return [(Lane.AGENT, f"proposal not accepted: {d.get('status', 'no request created')}")]


_TOOLS: dict[str, Callable[[dict], list[tuple[Lane, str]]]] = {
    "olo_customer_context": _context_lines,
    "olo_reschedule_slot": _slot_lines,
    "olo_propose_reply": _proposal_result,
    "olo_propose_calendar_move": _proposal_result,
    "olo_propose_reschedule": _proposal_result,
}


def _agent_tools(conn: sqlite3.Connection, cur: _Cursor, since: Optional[str]) -> list[Event]:
    since_epoch = _instant(since).timestamp() if since else None
    rows = conn.execute("SELECT id, tool_name, timestamp, content FROM messages"
                        " WHERE id > ? AND role = 'tool' AND tool_name IS NOT NULL"
                        + (" AND timestamp >= ?" if since else "") + " ORDER BY id",
                        (cur.after, since_epoch) if since else (cur.after,)).fetchall()
    out = []
    for r in rows:
        cur.after = r["id"]
        name = r["tool_name"]
        d = _json(r["content"])
        if not isinstance(d, dict):
            lines = [(Lane.AGENT, f"{name} returned an error")] if name in _TOOLS else []
        else:
            lines = _TOOLS.get(name, lambda _d: [(Lane.AGENT, f"used {name}")])(d)
        out.extend(Event(_instant(r["timestamp"]), lane, text, f"agent.msg#{r['id']}")
                   for lane, text in lines)
    return out


SOURCES: tuple[_Source, ...] = (
    _Source("ledger", "ingestion and ledger audit", _audit),
    _Source("ledger", "email handling", _resolutions),
    _Source("ledger", "commitment ledger", _versions),
    _Source("ledger", "Hindsight service", _hs_events),
    _Source("ledger", "Hindsight health", _hs_health),
    _Source("ledger", "Hindsight memory updates", _hs_operations),
    _Source("ledger", "Hindsight reconciliation", _hs_reconcile),
    _Source("executor", "executor", _exec_events),
    _Source("trigger", "agent turns", _trigger_events),
    _Source("agent", "agent tool results", _agent_tools),
)


# ── The feed ──────────────────────────────────────────────────────────────────

class Feed:
    """Polls every source once per ``poll``; returns its own notices, then what is new, oldest
    first."""

    def __init__(self, paths: Paths, since: Optional[datetime],
                 sources: Iterable[_Source] = SOURCES) -> None:
        self.paths = paths
        self.sources = tuple(sources)
        self.cursors = {s.label: _Cursor() for s in self.sources}
        self._since = _utc_text(since) if since else None
        self.down: dict[str, str] = {}          # db -> why it cannot be read

    def poll(self, now: Optional[datetime] = None) -> list[Event]:
        now = now or datetime.now(UTC)
        since = self._since
        events: list[Event] = []
        for db, group in self._by_db():
            try:
                conn = _open(getattr(self.paths, db))
            except (OSError, sqlite3.Error) as exc:
                events.extend(self._unavailable(db, exc, now))
                continue
            try:
                for s in group:
                    events.extend(s.read(conn, self.cursors[s.label], since))
            except sqlite3.Error as exc:
                events.extend(self._unavailable(db, exc, now))
                continue
            finally:
                conn.close()
            if db in self.down:
                del self.down[db]
                events.append(Event(now, Lane.VIEWER, f"reading the {db} records again"))
        notices = [e for e in events if e.lane is Lane.VIEWER]
        records = sorted((e for e in events if e.lane is not Lane.VIEWER and e.at is not None),
                         key=lambda e: e.at)
        return notices + records

    def _by_db(self) -> list[tuple[str, list[_Source]]]:
        groups: dict[str, list[_Source]] = {}
        for s in self.sources:
            groups.setdefault(s.db, []).append(s)
        return list(groups.items())

    def _unavailable(self, db: str, exc: BaseException, now: datetime) -> list[Event]:
        why = clean(f"{type(exc).__name__}: {exc}", 160)
        if self.down.get(db) == why:
            return []
        self.down[db] = why
        hint = ("; run it as root (on WSL, the distribution's default user)"
                if isinstance(exc, PermissionError) else "; will keep trying")
        return [Event(now, Lane.VIEWER, f"cannot read the {db} records ({why}){hint}")]

    def status_line(self, lead: str, now: datetime) -> Event:
        """When the pipeline last looked, from its own health records (nothing inferred)."""
        parts = [lead]
        try:
            conn = _open(self.paths.ledger)
        except (OSError, sqlite3.Error):
            return Event(now, Lane.VIEWER, parts[0] + "; ledger unreadable")
        try:
            for r in conn.execute("SELECT source, last_attempt_at, status FROM pipeline_health"
                                  " WHERE stage = 'ingest' ORDER BY source"):
                name = "Gmail" if "gmail" in r["source"] else "Calendar" if "gcal" in r["source"] \
                    else r["source"]
                parts.append(f"{name} checked {_clock(r['last_attempt_at'])} ({r['status']})")
            h = conn.execute("SELECT status, last_check_at FROM hindsight_service_state"
                             " WHERE id=1").fetchone()
            if h:
                parts.append(f"Hindsight {h['status']} (checked {_clock(h['last_check_at'])})")
        except sqlite3.Error:
            pass                          # older ledger without these tables: say what we have
        finally:
            conn.close()
        return Event(now, Lane.VIEWER, " | ".join(parts))


# ── Command line ──────────────────────────────────────────────────────────────

def _duration(text: str) -> timedelta:
    m = re.fullmatch(r"(\d+)([mhd])", text.strip())
    if not m:
        raise argparse.ArgumentTypeError("give a duration like 30m, 6h or 2d")
    n, unit = int(m.group(1)), m.group(2)
    return {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n)}[unit]


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="olo activity", description="Olo's real activity, read-only.")
    p.add_argument("--root", type=Path, required=True,
                   help="the business's deployment root (ledger/, exec/, agent/)")
    p.add_argument("--since", type=_duration, default=timedelta(hours=6),
                   help="history to show first (default 6h)")
    p.add_argument("--follow", "-f", action="store_true", help="keep watching for new activity")
    p.add_argument("--interval", type=float, default=3.0, help=argparse.SUPPRESS)
    return p


def format_event(e: Event) -> str:
    ref = f"  <{clean(e.ref, 40)}>" if e.ref else ""
    return f"{_local(e.at)}  {e.lane.value:<9}  {clean(e.text)}{ref}"


LEGEND = ("Olo activity (read-only). LEDGER lines are Olo's authoritative record; HINDSIGHT lines"
          " are derived memory, never authoritative. Each line ends with the record it came from.")


def follow(feed: Feed, write: Callable[[str], None], *, interval: float,
           quiet_after: timedelta = QUIET_AFTER, clock: Callable[[], datetime] = lambda: datetime.now(UTC),
           sleep: Callable[[float], None] = time.sleep, rounds: Optional[int] = None) -> None:
    """Poll forever (or ``rounds`` times); a quiet line after each ``quiet_after`` of silence."""
    last = clock()
    n = 0
    while rounds is None or n < rounds:
        sleep(interval)
        n += 1
        now = clock()
        events = feed.poll(now)
        for e in events:
            write(format_event(e))
        if any(e.lane is not Lane.VIEWER for e in events):
            last = now
        elif now - last >= quiet_after:
            write(format_event(feed.status_line(
                f"no new activity since {last.astimezone().strftime('%H:%M')}", now)))
            last = now


def main(argv: Optional[list[str]] = None) -> int:
    args = parser().parse_args(argv)
    feed = Feed(Paths.under(args.root), since=datetime.now(UTC) - args.since)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    def write(line: str) -> None:
        print(line, flush=True)

    try:
        write(LEGEND)
        history = feed.poll()
        for e in history:
            write(format_event(e))
        if not history:
            write(f"(nothing in the last {args.since})")
        write(format_event(feed.status_line("now", datetime.now(UTC))))
        if args.follow:
            write("Following; Ctrl+C to stop.")
            follow(feed, write, interval=args.interval)
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        sys.stderr.close()
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
