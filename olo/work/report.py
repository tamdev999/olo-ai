"""olo/work/report.py — what the operator sees of work: what is owed and what holds it up, work
items by status, what waits on a person (I13), and whether the scheduled pass runs.

* **One matter, once** (K3).  An undetermined item exists because its message's identity is in
  question.  It is shown with that question, and counted as the question alone.
* **Every handoff is reasoned** (I13).  Merging never carries a handoff's reason into the item that
  survives (olo.discovery.items, T4), whose own readers may not be allowed it.  The operator is:
  a survivor handed off with no reason is shown with the reasons of the items merged into it.
* **What only a person can take on is a handoff from the start** (K3).  Olo never prepares an item
  whose recipients may not know of one another, so it is listed whether or not anything handed it
  off.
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
from olo.discovery.items import HANDOFF_ONLY, ItemVersion, current, merged_tree
from olo.work.owed import active_sources, owed
from olo.work.run import NO_MODEL, REPEATS_SPENT

__all__ = ["REPEATED", "Failing", "Handoff", "conditions", "configuration", "failing", "handoffs",
           "in_question", "summary", "waiting_on_person"]

#: Attempts on one basis after which work that fails on its own is named (A57.4).
REPEATED = 3
#: Why Olo never prepares an item of these audiences.
FOR_A_PERSON = {Kind.HIDDEN: "its recipients cannot see one another, so only a person may answer",
                Kind.UNDETERMINED: "whose message it is was not settled, so only a person may"
                                   " answer"}
HANDED_OFF, APPROVAL = "handed_off", "awaiting_approval"
Signal = tuple[str, str]


@dataclass(frozen=True)
class Handoff:
    """An item a person has, or that only a person can take on (K3).  *reasons*: its own, or those
    of the items merged into it."""
    item_id: str
    source: str
    canonical: str
    since: str
    statement: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Failing:
    """Work that has failed again and again on one basis, or that has had no usable answer for a
    cause no one knows yet, and what waits for it."""
    task: str
    name: str
    attempts: int
    #: What came back of the last attempt.
    cause: str
    #: The failure is known to be the work's own (A57.6).
    own: bool
    #: Later messages whose commitments wait for this one (C18), and commitments past their due
    #: time that fire for nothing until it is read (A44).
    messages: int
    commitments: int

    def __str__(self) -> str:
        held = [f"{n} {what}" for n, what in ((self.messages, "later message(s)"),
                                              (self.commitments, "commitment(s) past due")) if n]
        doing = "" if self.own else ", and nothing yet says that the cause is its own"
        return (f"{self.name}: its {self.task} failed {self.attempts} time(s) ({self.cause}){doing};"
                f" it holds {' and '.join(held) or 'nothing else'}")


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
    """Items a person was handed or that are for handoff only (K3), earliest opened first; not
    those that are an identity question already asked (``in_question``)."""
    from olo.purges import item_as_read
    asked = {i.item_id for items in in_question(conn).values() for i in items}
    out = []
    for i in _items(conn):
        handed = i.status == HANDED_OFF
        if i.item_id in asked or not (handed or (i.kind in HANDOFF_ONLY and not i.finished)):
            continue
        out.append(Handoff(i.item_id, i.opened_source, i.opened_canonical,
                           _since(conn, i) if handed else i.opened_at,
                           item_as_read(conn, i).statement or "",
                           _reasons(conn, i) if handed else (FOR_A_PERSON[i.kind],)))
    return out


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


def _waiting_for(conn: sqlite3.Connection) -> Counter[Signal]:
    """How many messages' commitments wait for each message (C18)."""
    from olo.promises import due, owed_signals
    from olo.promises.order import blocked_by
    out: Counter[Signal] = Counter()
    for signal in owed_signals(conn):
        found = blocked_by(conn, *signal, due(conn, *signal).contacts)
        if found:
            out[found[0].signal] += 1
    return out


def _clocks_held(conn: sqlite3.Connection, now: str) -> Counter[Signal]:
    """How many commitments past their due time each message holds (A44)."""
    from olo.clock.unread import holders
    from olo.memory.business_commitments import held_commitments
    out: Counter[Signal] = Counter()
    for commitment, _ in held_commitments(conn, now):
        (contact,) = conn.execute("SELECT contact_id FROM business_commitments WHERE id=?",
                                  (commitment,)).fetchone()
        out.update(holders(conn, f"contact:{contact}"))
    return out


def failing(conn: sqlite3.Connection, now: str) -> list[Failing]:
    """Work owed that has failed ``REPEATED`` times or more on its present basis, and all that has
    failed on it at all while no one knows whose doing it is (A57.6.5), by message time."""
    from olo.work.turns import pieces
    found = [p for p in pieces(conn, now)
             if p.seen.unattributed or p.seen.failed and p.seen.attempts >= REPEATED]
    if not found:
        return []
    messages, commitments = _waiting_for(conn), _clocks_held(conn, now)
    return [Failing(p.work.task, ":".join(filter(None, p.signal)), p.seen.attempts, p.seen.cause,
                    p.seen.failed, messages[p.signal], commitments[p.signal]) for p in found]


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


def _held(conn: sqlite3.Connection, now: str) -> dict[str, Any]:
    """Commitments past their due time that fire for nothing yet (A44)."""
    from olo.clock import held_back
    count, oldest = held_back(conn, now)
    return {"held": count, "held_oldest": oldest}


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """For olo.health's backlog."""
    from olo import clock
    from olo.discovery.thresholds import in_force
    from olo.signals import format_utc
    from olo.store import utc_now
    from olo.work.settings import JEV_VERSION
    empty: dict[str, Any] = {
        "items": {}, "handoffs": 0, "configuration": [],
        "undecided": {"owed": 0, "owed_oldest": None, "blocked": {}, "blocked_oldest": None},
        "failing": [],
        "clock": {"fired": 0, "late_at_most": 0, "held": 0, "held_oldest": None},
        "jev": {"version": JEV_VERSION, "may_dismiss": False}}
    try:
        thresholds = in_force(conn, JEV_VERSION)
        return {"items": dict(Counter(i.status for i in _items(conn))),
                "handoffs": len(handoffs(conn)), "configuration": configuration(conn),
                "undecided": _undecided(conn),
                "failing": [str(f) for f in failing(conn, format_utc(utc_now()))],
                "clock": {**clock.summary(conn), **_held(conn, format_utc(utc_now()))},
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
        held = _held(conn, now.isoformat())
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
    if held["held"]:
        out.append(("attention", f"{held['held']} commitment(s) past their due time wait for a"
                                 " message of their counterparty's to be read, the oldest due"
                                 f" {held['held_oldest']}"))
    left = s["undecided"]
    if left["owed"]:
        out.append(("attention", f"{left['owed']} message(s) owed a decision, the oldest from"
                                 f" {left['owed_oldest']}"))
    if left["blocked"]:
        out.append(("attention", f"{sum(left['blocked'].values())} message(s) cannot be decided yet,"
                                 f" the oldest from {left['blocked_oldest']}: " + ", ".join(
                                     f"{n} {why}" for why, n in sorted(left["blocked"].items()))))
    if s["failing"]:
        out.append(("attention", f"{len(s['failing'])} piece(s) of work keep failing and stay owed: "
                                 + "; ".join(s["failing"])))
    if detail.get("stopped"):
        out.append(("attention", "the last work pass left work owed: "
                                 + "; ".join(detail["stopped"])))
    if detail.get("repeats_cut"):
        out.append(("attention", f"{REPEATS_SPENT}: it is asked again tomorrow"))
    if detail.get("jev_silent_since"):
        out.append(("attention", f"Jev has not answered since {detail['jev_silent_since']}: triage"
                                 " decides everything"))
    if at is not None and not _has_model(detail):
        out.append(("attention", f"{NO_MODEL} (olo.models in config.yaml)"))
    return out
