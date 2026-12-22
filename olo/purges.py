"""olo/purges.py — the owner's purge of a message's content is a standing fact (Fable's A23, A24;
specification §6, Missing information).

A message is purged once the audit log records a purge of its source (``content.purged``) after
a copy of its content was stored.  From then on no ordinary operation stores its content:
``olo.store.ingest_batch``, the one place content is inserted, asks here inside the storing
transaction, so what a source returns across a purge is never committed.  Only its content is
covered: its records, addresses and direction are stored as before.

* **The message, not a record or a hash.**  A message's content is held by its content record and
  by the record of its calendar parts; a copy of either covers both.  Two messages may share the
  bytes of one calendar part, and each answers for itself.
* **"After" is the audit log's order**, in which the purge and the batch that stored the copy
  committed, never a clock.  The batch is the ``batch.committed`` entry written in the record's
  own transaction, found by its run and by its instant, which are compared for equality alone.
* **Ties favour the purge (A24).**  Of two batches the log cannot tell apart the earlier is taken,
  and a copy whose batch the log does not name is covered by any purge.
* **Content never held is not covered**: a message known by its metadata alone when the purge was
  recorded, or first seen since, has its content stored, and asked for again if it is lost.

Nothing lifts a purge: an owner-authorised restoration is not built.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable

__all__ = ["message_of", "purged", "purged_messages"]

_CALENDAR_PARTS = "ics:"

#: The message has held content that was stored before the purge at audit position ``:purge``.
_HELD_BEFORE = (
    "SELECT 1 FROM signals s WHERE s.source=:source AND s.external_id IN"
    " (:message, 'c:' || :message, 'ics:' || :message)"
    " AND json_array_length(s.payload, '$.content_refs') > 0"
    " AND COALESCE((SELECT MIN(a.id) FROM audit_events a WHERE a.action='batch.committed'"
    "   AND a.at=s.ingested_at AND json_extract(a.detail, '$.run_id')=s.run_id), 0) < :purge")


def message_of(kind: str, external_id: str) -> str:
    """The message a record belongs to: its canonical signal, or that of its calendar parts."""
    from olo.adapters.gmail_calendar import CALENDAR_KIND
    from olo.canonical import canonical_id
    if kind == CALENDAR_KIND and external_id.startswith(_CALENDAR_PARTS):
        return external_id[len(_CALENDAR_PARTS):]
    return canonical_id(kind, external_id)


def purged_messages(conn: sqlite3.Connection, source: str,
                    messages: Iterable[str]) -> frozenset[str]:
    """Those of *messages* whose content the owner purged."""
    (purge,) = conn.execute(
        "SELECT MAX(id) FROM audit_events WHERE action='content.purged' AND"
        " json_extract(detail, '$.source')=?", (source,)).fetchone()
    if purge is None:
        return frozenset()
    return frozenset(m for m in messages if conn.execute(
        _HELD_BEFORE, {"source": source, "message": m, "purge": purge}).fetchone() is not None)


def purged(conn: sqlite3.Connection, source: str, message: str) -> bool:
    """The owner purged this message's content."""
    return bool(purged_messages(conn, source, (message,)))
