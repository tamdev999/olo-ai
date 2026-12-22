"""olo/purges/reconcile.py — no purged content survives an upgrade (Fable's A25).

A build from before A23 could store a purged message's content again.  ``reconcile`` applies the
rule (olo.purges.rule) to every copy stored and removes what a purge covers.

* **When.**  ``olo.store.migrate`` calls it, which is the first thing every process that writes the
  database does and the start of every worker run.  A process that only reads cannot: until a
  reconciliation has once completed, ``olo.blobs`` gives no reader any content of a database that
  records a purge, and so none while the first is under way or was interrupted.
* **How.**  Code alone: no model, budget, approval or clock.  Each message is one transaction,
  which reads the rule again, removes its copies, records the wait as ended by the owner's purge
  and writes one audit entry (``content.removed``) naming the purge and an opaque reference to
  the message.  It can be interrupted anywhere and run again; with nothing to remove it writes
  nothing.
* **Bytes another message rightly holds stay**: copies are kept by hash, and one that was not
  purged may have the same calendar part.
* **Nothing else is undone.**  What was derived from a copy is treated as the purge command treats
  it.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from olo.purges.rule import EVENT_KINDS, POSITION, Copy, covered, message_of

__all__ = ["copies_removed", "reconcile"]

REMOVED = "content.removed"

_REFS = "json_each(s.payload, '$.content_refs')"
_SHA = "json_extract(r.value, '$.sha256')"
#: CROSS JOIN keeps the order: each reference looks its copy up, and no copy is scanned for.
_STORED = (f"EXISTS (SELECT 1 FROM {_REFS} r CROSS JOIN content_blobs b WHERE b.source=s.source"
           f" AND b.sha256={_SHA})")
#: The records whose content is stored: every event's, and any other whose message had a copy
#: stored before the latest purge.  Which of them the purge covers is the rule's to say.
_CANDIDATES = (
    f"SELECT s.external_id, s.kind FROM signals s WHERE s.source=:source AND {_STORED} AND"
    " (s.kind IN (:cancelled, :changed) OR EXISTS (SELECT 1 FROM signals h WHERE"
    "   h.source=s.source AND json_array_length(h.payload, '$.content_refs') > 0 AND"
    "   h.external_id IN (s.external_id, 'c:' || substr(s.external_id, 5),"
    "                     'ics:' || substr(s.external_id, 3))"
    f"  AND {POSITION.replace('s.', 'h.')} < :latest)) ORDER BY s.id")


def _copies(conn: sqlite3.Connection, source: str, records: Iterable[str]) -> list[Copy]:
    """Those of *records* whose content is stored."""
    from olo.blobs import read_blob
    out = []
    for record in records:
        row = conn.execute(f"SELECT s.kind, s.payload FROM signals s WHERE s.source=? AND"
                           f" s.external_id=? AND {_STORED}", (source, record)).fetchone()
        if row is not None:
            payload = json.loads(row[1])
            sha = payload["content_refs"][0]["sha256"]
            out.append(Copy(record, row[0], payload,
                            lambda sha=sha: read_blob(source, sha, conn)))
    return out


@dataclass(frozen=True)
class _Shared:
    """The hashes that several records of a source named, among its records up to ``upto``: read
    once, so that a removal looks only at those and at records stored since."""
    hashes: frozenset[str]
    upto: int

    @classmethod
    def read(cls, conn: sqlite3.Connection, source: str) -> _Shared:
        (upto,) = conn.execute("SELECT COALESCE(MAX(id), 0) FROM signals").fetchone()
        return cls(frozenset(r[0] for r in conn.execute(
            f"SELECT {_SHA} sha FROM signals s, {_REFS} r WHERE s.source=? AND s.id <= ?"
            " GROUP BY sha HAVING COUNT(DISTINCT s.id) > 1", (source, upto))), upto)


def _held_by_another(conn: sqlite3.Connection, source: str, sha: str, shared: _Shared) -> bool:
    """Some record that no purge covers holds these bytes too."""
    records = [r[0] for r in conn.execute(
        f"SELECT DISTINCT s.external_id FROM signals s, {_REFS} r WHERE s.source=? AND s.id > ?"
        f" AND {_SHA}=?", (source, 0 if sha in shared.hashes else shared.upto, sha))]
    copies = _copies(conn, source, records)
    return len(covered(conn, source, copies)) < len(copies)


def _remove(conn: sqlite3.Connection, source: str, message: str, records: list[str],
            shared: _Shared, now: datetime) -> int:
    """One message's removal, whole or not at all; how many copies it removed."""
    from olo.memory.schema import write_transaction
    from olo.signals import format_utc
    from olo.store import _audit
    from olo.waits.missing import Missing, reference
    from olo.waits.records import CONTENT
    from olo.waits.tend import end_purged
    with write_transaction(conn, "purge_reconciliation"):
        copies = _copies(conn, source, records)
        purges = covered(conn, source, copies)
        doomed = {ref["sha256"] for c in copies if c.record in purges
                  for ref in c.payload["content_refs"]}
        removed = sum(conn.execute("DELETE FROM content_blobs WHERE source=? AND sha256=?",
                                   (source, sha)).rowcount
                      for sha in sorted(doomed) if not _held_by_another(conn, source, sha, shared))
        if removed:
            _audit(conn, "reconciliation", REMOVED, {
                "source": source, "purge": min(purges.values()),
                "message": reference(Missing(source, message, CONTENT)), "copies": removed,
            }, now=now)
            end_purged(conn, source, message, format_utc(now))
    return removed


def _purged_again(conn: sqlite3.Connection, source: str, latest: int
                  ) -> Iterator[tuple[str, list[str]]]:
    """Each message with stored content that a purge covers, and its records, oldest first."""
    found = [r[0] for r in conn.execute(_CANDIDATES, {
        "source": source, "latest": latest, "cancelled": EVENT_KINDS[0],
        "changed": EVENT_KINDS[1]})]
    messages: dict[str, list[str]] = {}
    copies = _copies(conn, source, found)
    purges = covered(conn, source, copies)
    for c in copies:
        if c.record in purges:
            messages.setdefault(message_of(c.kind, c.record), []).append(c.record)
    yield from messages.items()


def reconcile(conn: sqlite3.Connection, now: Optional[datetime] = None) -> int:
    """Remove every stored copy of content the owner purged; how many were removed.  *now* stamps
    what is written and decides nothing."""
    from olo.memory.schema import write_transaction
    from olo.signals import format_utc
    from olo.store import utc_now
    now = now or utc_now()
    removed = 0
    for source, latest in conn.execute(
            "SELECT json_extract(detail, '$.source') source, MAX(id) FROM audit_events WHERE"
            " action='content.purged' GROUP BY source ORDER BY source").fetchall():
        again = list(_purged_again(conn, source, latest))
        shared = _Shared.read(conn, source) if again else None
        for message, records in again:
            removed += _remove(conn, source, message, records, shared, now)
    if conn.execute("SELECT 1 FROM purge_reconciliation").fetchone() is None:
        with write_transaction(conn, "purge_reconciliation"):
            conn.execute("INSERT OR IGNORE INTO purge_reconciliation (id, completed_at)"
                         " VALUES (1, ?)", (format_utc(now),))
    return removed


def copies_removed(conn: sqlite3.Connection) -> int:
    """For health: how many copies reconciliations have removed from this database."""
    return conn.execute("SELECT COALESCE(SUM(json_extract(detail, '$.copies')), 0) FROM"
                        " audit_events WHERE action=?", (REMOVED,)).fetchone()[0]
