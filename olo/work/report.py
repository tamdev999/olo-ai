"""olo/work/report.py — what the operator sees of work: what is owed and what holds it up, work
items by status, what waits on a person (I13), and whether the scheduled pass runs.

* **One matter, once** (K3).  An undetermined item exists because its message's identity is in
  question.  It is shown with that question, and counted as the question alone.
* **Every handoff is reasoned** (I13).  Merging never carries a handoff's reason into the item that
  survives (olo.discovery.items, T4), whose own readers may not be allowed it.  The operator is:
  a survivor handed off with no reason is shown with the reasons of the items merged into it.
* **Undecided is said** (100% of signals get a decision).  A message that cannot be decided yet,
  its identity settlement failed or its content not here, is counted beside those owed a decision:
  neither is complete.

Reasons and statements are read as a purge leaves them (olo.purges).  ``summary`` holds counts,
times and causes only.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from olo.discovery.audience import Kind
from olo.discovery.items import ItemVersion, current, merged_tree
from olo.work.run import NO_MODEL, active_sources, owed

__all__ = ["Handoff", "conditions", "configuration", "handoffs", "in_question", "summary",
           "waiting_on_person"]

HANDED_OFF, APPROVAL = "handed_off", "awaiting_approval"
Signal = tuple[str, str]


@dataclass(frozen=True)
class Handoff:
    """An item handed to a person.  *reasons*: its own, or those of the items merged into it."""
    item_id: str
    source: str
    canonical: str
    since: str
    statement: str
    reasons: tuple[str, ...]


# ── Work items ───────────────────────────────────────────────────────────────

def _items(conn: sqlite3.Connection) -> list[ItemVersion]:
    """Every item's current version, earliest opened first, without those merged away."""
    found = [current(conn, item) for (item,) in conn.execute(
        "SELECT id FROM work_items ORDER BY opened_at, id").fetchall()]
    return [i for i in found if not i.merged]


def _signals(conn: sqlite3.Connection, item_id: str) -> set[Signal]:
    return {(source, canonical) for member in merged_tree(conn, item_id)
            for source, canonical in conn.execute(
                "SELECT source, canonical_id FROM work_item_signals WHERE item_id=?", (member,))}


def in_question(conn: sqlite3.Connection) -> dict[Signal, list[ItemVersion]]:
    """Unfinished undetermined items by the message whose identity question each one is (K3):
    every ambiguous message it answers or was opened by."""
    from olo.canonical import ambiguous_signals
    asked = {(q["source"], q["signal"]) for q in ambiguous_signals(conn)}
    out: dict[Signal, list[ItemVersion]] = {}
    for item in _items(conn) if asked else ():
        if item.kind is Kind.UNDETERMINED and not item.finished:
            for signal in sorted(_signals(conn, item.item_id) & asked):
                out.setdefault(signal, []).append(item)
    return out


def _reasons(conn: sqlite3.Connection, item: ItemVersion) -> tuple[str, ...]:
    from olo.purges import item_as_read
    own = item_as_read(conn, item).reason
    if own:
        return (own,)
    out = []
    for member in merged_tree(conn, item.item_id):
        if member == item.item_id:
            continue
        (last,) = conn.execute("SELECT MAX(version) FROM work_item_versions WHERE item_id=? AND"
                               " status<>'merged'", (member,)).fetchone()
        gone = item_as_read(conn, current(conn, member, last))
        if gone.status == HANDED_OFF and gone.reason:
            out.append(gone.reason)
    return tuple(dict.fromkeys(out))


def _since(conn: sqlite3.Connection, item: ItemVersion) -> str:
    """When its present unbroken handoff began."""
    (at,) = conn.execute(
        "SELECT MIN(written_at) FROM work_item_versions WHERE item_id=? AND version > COALESCE("
        "(SELECT MAX(version) FROM work_item_versions WHERE item_id=? AND status<>?), 0)",
        (item.item_id, item.item_id, HANDED_OFF)).fetchone()
    return at


def handoffs(conn: sqlite3.Connection) -> list[Handoff]:
    """Items a person was handed, earliest opened first; not those that are an identity question
    already asked (``in_question``)."""
    from olo.purges import item_as_read
    asked = {i.item_id for items in in_question(conn).values() for i in items}
    return [Handoff(i.item_id, i.opened_source, i.opened_canonical, _since(conn, i),
                    item_as_read(conn, i).statement or "", _reasons(conn, i))
            for i in _items(conn) if i.status == HANDED_OFF and i.item_id not in asked]


# ── What is owed, and what cannot be decided yet ─────────────────────────────

def _why_waiting(conn: sqlite3.Connection, source: str, canonical: str) -> str:
    """Why a message never decided is not decidable."""
    from olo.canonical import Waiting, basis, records
    ids = [row[0] for row in records(conn, source, canonical).values()]
    if conn.execute("SELECT 1 FROM signal_resolution WHERE source=? AND identity_status='failed'"
                    f" AND signal_id IN ({','.join('?' * len(ids))}) LIMIT 1",
                    (source, *ids)).fetchone():
        return "identity settlement failed"
    now = basis(conn, source, canonical)
    return now.reason if isinstance(now, Waiting) else "not decidable"


def _undecided(conn: sqlite3.Connection) -> dict[str, Any]:
    from olo.canonical import canonical_signals
    from olo.promises.chronology import position
    waiting = owed(conn)
    never = {tuple(r) for r in conn.execute(
        "SELECT DISTINCT source, canonical_id FROM processed_signals")}
    active, known = active_sources(conn), set(waiting)
    blocked = [s for s in canonical_signals(conn)
               if s[0] in active and s not in never and s not in known]

    def oldest(signals: Iterable[Signal]) -> Optional[str]:
        return min((position(conn, *s).at for s in signals), default=None)
    return {"owed": len(waiting), "owed_oldest": oldest(waiting),
            "blocked": dict(Counter(_why_waiting(conn, *s) for s in blocked)),
            "blocked_oldest": oldest(blocked)}


# ── Health ───────────────────────────────────────────────────────────────────

def _last_pass(conn: sqlite3.Connection) -> tuple[Optional[str], dict[str, Any]]:
    row = conn.execute("SELECT last_attempt_at, detail FROM pipeline_health WHERE stage='work'"
                       " ORDER BY last_attempt_at DESC LIMIT 1").fetchone()
    return (row[0], json.loads(row[1] or "{}")) if row else (None, {})


def _begun(conn: sqlite3.Connection) -> bool:
    """The owner has activated some source: until then nothing is meant to be decided."""
    return conn.execute("SELECT 1 FROM source_activations LIMIT 1").fetchone() is not None


def configuration(conn: sqlite3.Connection) -> list[str]:
    """Questions of configuration only a person can settle (I13), once the business has begun."""
    from olo.boundary import activated
    from olo.waits.policy import policy_in_force
    if not _begun(conn):
        return []
    out = [f"source {source} is not activated" for (source,) in conn.execute(
        "SELECT DISTINCT source FROM signals ORDER BY source").fetchall()
        if activated(conn, source) is None]
    if policy_in_force(conn) is None:
        out.append("no retry policy is approved")
    at, detail = _last_pass(conn)
    if at is not None:
        if not _has_model(detail):
            out.append(NO_MODEL)
        out += detail.get("refused", [])
    return out


def _has_model(detail: dict[str, Any]) -> bool:
    """Whether the last pass had a model to decide with."""
    return bool(detail.get("models", {}).get("generative"))


def waiting_on_person(conn: sqlite3.Connection) -> dict[str, int]:
    """Work's categories of I13, counted."""
    try:
        approvals = sum(i.status == APPROVAL for i in _items(conn))
        return {"handoffs": len(handoffs(conn)), "approvals": approvals,
                "configuration": len(configuration(conn))}
    except sqlite3.OperationalError:
        return {"handoffs": 0, "approvals": 0, "configuration": 0}


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """For olo.health's backlog."""
    from olo import clock
    from olo.discovery.thresholds import in_force
    from olo.work.settings import JEV_VERSION
    empty: dict[str, Any] = {
        "items": {}, "handoffs": 0, "configuration": [],
        "undecided": {"owed": 0, "owed_oldest": None, "blocked": {}, "blocked_oldest": None},
        "clock": {"fired": 0, "late_at_most": 0}, "jev": {"version": JEV_VERSION,
                                                          "may_dismiss": False}}
    try:
        thresholds = in_force(conn, JEV_VERSION)
        return {"items": dict(Counter(i.status for i in _items(conn))),
                "handoffs": len(handoffs(conn)), "configuration": configuration(conn),
                "undecided": _undecided(conn), "clock": clock.summary(conn),
                "jev": {"version": JEV_VERSION,
                        "may_dismiss": thresholds is not None
                        and thresholds.work_dismiss is not None}}
    except sqlite3.OperationalError:
        return empty                                  # a database from before work items


def conditions(conn: sqlite3.Connection, s: dict[str, Any], now: datetime,
               stale_after: timedelta) -> list[tuple[str, str]]:
    """``(severity, message)`` for olo.health, of the ``summary`` *s*."""
    try:
        if not _begun(conn):
            return []
        at, detail = _last_pass(conn)
    except sqlite3.OperationalError:
        return []
    out = []
    if at is None or now - datetime.fromisoformat(at) > stale_after:
        out.append(("stalled", f"no scheduled work pass has finished since {at or 'ever'}: nothing"
                               " is decided, written or fired"))
    if s["handoffs"]:
        out.append(("attention", f"{s['handoffs']} work item(s) handed to a person"
                                 " (hermes olo review)"))
    if s["items"].get(APPROVAL):
        out.append(("attention", f"{s['items'][APPROVAL]} work item(s) wait for an approval"))
    left = s["undecided"]
    if left["owed"]:
        out.append(("attention", f"{left['owed']} message(s) owed a decision, the oldest from"
                                 f" {left['owed_oldest']}"))
    if left["blocked"]:
        out.append(("attention", f"{sum(left['blocked'].values())} message(s) cannot be decided yet,"
                                 f" the oldest from {left['blocked_oldest']}: " + ", ".join(
                                     f"{n} {why}" for why, n in sorted(left["blocked"].items()))))
    if at is not None and not _has_model(detail):
        out.append(("attention", f"{NO_MODEL} (olo.models in config.yaml)"))
    return out
