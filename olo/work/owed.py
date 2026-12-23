"""olo/work/owed.py — what the business's records leave owed to a pass."""
from __future__ import annotations

import sqlite3

__all__ = ["active_sources", "owed", "unstated_items"]


def active_sources(conn: sqlite3.Connection) -> set[str]:
    """Sources with signals that the owner has activated (A1)."""
    from olo.boundary import activated
    return {source for (source,) in conn.execute("SELECT DISTINCT source FROM signals")
            if activated(conn, source) is not None}


def owed(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """Every signal of an activated source whose decision is owed, in message-time order (A1: an
    unactivated source's are the owner's to begin)."""
    from olo.canonical import canonical_signals
    from olo.discovery import decision_owed
    from olo.promises.chronology import position
    active = active_sources(conn)
    return sorted((s for s in canonical_signals(conn)
                   if s[0] in active and decision_owed(conn, *s)),
                  key=lambda s: position(conn, *s))


def unstated_items(conn: sqlite3.Connection) -> list[str]:
    """Every item owed a statement (E3, A31, A59), earliest opened first."""
    from olo.discovery.items import NEUTRAL, current, unstated
    found = conn.execute(
        "SELECT w.id FROM work_items w JOIN work_item_versions v ON v.item_id=w.id AND v.version="
        "(SELECT MAX(version) FROM work_item_versions WHERE item_id=w.id) WHERE v.statement IS NULL"
        " OR w.id IN (SELECT item_id FROM work_restatements_owed) OR w.id IN (SELECT item_id FROM"
        " work_item_versions WHERE cause=?) ORDER BY w.opened_at, w.id", (NEUTRAL,)).fetchall()
    return [item for (item,) in found if unstated(conn, current(conn, item))]
