"""olo/dispatch/queue.py — the items a preparation turn may be started on (Fable's A50).

Read from olo.db each time, and never stored: an item is here for as long as it is all of this —

* open, and not merged away;
* opened by a source the owner has activated;
* of a determined audience, and one that may be prepared for at all (K1: a hidden audience's item
  is for handoff only);
* owed no statement (E3, A31, A59), and owed no decision on any signal it answers.

**Order.**  The most urgent first, then the earliest opened.  An item with no urgency score comes
before every scored one: what is not known to be able to wait does not.  An item's urgency is the
highest its signals' latest decisions gave it.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Optional

__all__ = ["Queued", "ineligible", "queue"]


@dataclass(frozen=True)
class Queued:
    item: str
    version: int
    opened_at: str
    #: 0 to 1; None: no decision scored it.
    urgency: Optional[float]


def _answered(conn: sqlite3.Connection, item: str) -> list[tuple[str, str]]:
    """The signals the item answers, those of items merged into it included (W7)."""
    from olo.discovery.items import ANSWERS, merged_tree
    return [(source, canonical) for member in merged_tree(conn, item)
            for source, canonical in conn.execute(
                "SELECT source, canonical_id FROM work_item_signals WHERE item_id=? AND relation=?",
                (member, ANSWERS)).fetchall()]


def ineligible(conn: sqlite3.Connection, item: str) -> str:
    """Why no turn may be started on the item now, or ''."""
    from olo.boundary import activated
    from olo.discovery.items import HANDOFF_ONLY, current, unstated
    from olo.discovery.passes import decision_owed
    now = current(conn, item)
    if now.status != "open":
        return f"it is {now.status}"
    if activated(conn, now.opened_source) is None:
        return "its source is not activated"
    if now.kind in HANDOFF_ONLY:
        return f"its audience is {now.kind.value}"
    if unstated(conn, now):
        return "it is owed a statement"
    if any(decision_owed(conn, *signal) for signal in _answered(conn, item)):
        return "a signal it answers is owed a decision"
    return ""


def _urgency(conn: sqlite3.Connection, item: str) -> Optional[float]:
    from olo.discovery.evidence import urgency
    return max((u for s in _answered(conn, item) if (u := urgency(conn, *s)) is not None),
               default=None)


def queue(conn: sqlite3.Connection) -> list[Queued]:
    """Every eligible item, in the order turns start."""
    found = []
    for item, version, opened in conn.execute(
            "SELECT w.id, v.version, w.opened_at FROM work_items w JOIN work_item_versions v ON"
            " v.item_id=w.id AND v.version=(SELECT MAX(version) FROM work_item_versions WHERE"
            " item_id=w.id) WHERE v.status='open'").fetchall():
        if not ineligible(conn, item):
            found.append(Queued(item, version, opened, _urgency(conn, item)))
    return sorted(found, key=lambda q: (q.urgency is not None, -(q.urgency or 0.0), q.opened_at,
                                        q.item))
