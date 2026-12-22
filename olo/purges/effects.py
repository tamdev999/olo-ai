"""olo/purges/effects.py — what a purge leaves behind it, recorded once in its own transaction
(Fable's A29–A34).

* Every derived text the purge reaches is named (``withheld_texts``; olo.purges.provenance).
* A work item whose statement is among them is owed another (A31).  It stays open; writing the new
  statement is a scheduled run's, which is not built.
* An item in preparation or awaiting approval whose proposal is reached takes a new version, so
  nothing prepared for the earlier one can be used (A32; olo.discovery.items.usable).
* A replay owed by a message the purge covers is released: its content cannot be judged again, and
  what it asserts stands (A30).  Left owed it would hold back every commitment to that
  counterparty for good, the clock's included.

No text, commitment, assertion or decision is changed, and no commitment version is written.  Both
purge writers call ``record_effects`` before they commit; ``reconcile`` calls it for the purges an
earlier build recorded, before anything else reads the database.
"""
from __future__ import annotations

import sqlite3
from typing import Optional

from olo.purges.derived import Text, statement_of
from olo.purges.provenance import Provenance

__all__ = ["record_effects", "summary"]

RELEASED = "purge"


def _unrecorded(conn: sqlite3.Connection) -> Optional[int]:
    return conn.execute("SELECT MIN(id) FROM audit_events WHERE action='content.purged' AND id"
                        " NOT IN (SELECT purge FROM purge_effects)").fetchone()[0]


def _standing_items(conn: sqlite3.Connection) -> list[tuple[str, int, str]]:
    """``(item, current version, status)`` of every item not merged into another."""
    return [tuple(r) for r in conn.execute(
        "SELECT v.item_id, v.version, v.status FROM work_item_versions v WHERE v.version=("
        "SELECT MAX(version) FROM work_item_versions WHERE item_id=v.item_id) AND"
        " v.status<>'merged' ORDER BY v.item_id")]


def _items(conn: sqlite3.Connection, provenance: Provenance, reached: frozenset[Text],
           now: str) -> None:
    from olo.discovery.items import PROPOSING, supersede
    for item, version, status in _standing_items(conn):
        for text in statement_of(conn, item, version) & reached:
            conn.execute("INSERT INTO work_restatements_owed (item_id, version, purge, owed_at)"
                         " VALUES (?,?,?,?)", (item, text.key[1], provenance.purge, now))
        if status in PROPOSING and provenance.reaches_proposal(item, reached):
            supersede(conn, item, f"superseded by purge {provenance.purge}", now)


def _release_replays(conn: sqlite3.Connection, provenance: Provenance, now: str) -> None:
    """An outcome that covers no one settles them, so what the message asserts still stands."""
    from olo.promises.order import latest_decision
    from olo.promises.records import (
        NOTHING,
        owing_replays,
        replays_owed,
        settle_replays,
        write_outcome,
    )
    for signal in sorted(owing_replays(conn)):
        if provenance.covers(signal):
            outcome = write_outcome(conn, *signal, latest_decision(conn, *signal).seq,
                                    f"{RELEASED}:{provenance.purge}", NOTHING, now)
            settle_replays(conn, *signal, replays_owed(conn, *signal), outcome)


def record_effects(conn: sqlite3.Connection, now: str) -> None:
    """The effects of every purge that has none recorded, oldest first.  Inside the purge's own
    transaction, or each in one of its own."""
    from olo.memory.schema import write_transaction
    while _unrecorded(conn) is not None:
        with write_transaction(conn, "purge_effects"):
            purge = _unrecorded(conn)
            if purge is None:
                return                                 # another process recorded it meanwhile
            provenance = Provenance(conn, purge)
            reached = provenance.reached()
            conn.executemany("INSERT INTO withheld_texts (kind, key, purge) VALUES (?,?,?)",
                             [(t.kind, t.stored_key, purge) for t in sorted(reached, key=str)])
            _items(conn, provenance, reached, now)
            _release_replays(conn, provenance, now)
            conn.execute("INSERT INTO purge_effects (purge, recorded_at) VALUES (?,?)",
                         (purge, now))


def summary(conn: sqlite3.Connection) -> dict[str, int]:
    """For health, counts alone: texts withheld, and unfinished items still owed a statement."""
    from olo.participants import _has_table
    if not _has_table(conn, "work_restatements_owed"):
        return {"texts_withheld": 0, "restatements_owed": 0}
    owed = {(r[0], r[1]) for r in conn.execute("SELECT item_id, version FROM"
                                               " work_restatements_owed")}
    return {
        "texts_withheld": conn.execute("SELECT COUNT(*) FROM withheld_texts").fetchone()[0],
        "restatements_owed": sum(
            status not in ("done", "dismissed")
            and any((item, t.key[1]) in owed for t in statement_of(conn, item, version))
            for item, version, status in _standing_items(conn)),
    }
