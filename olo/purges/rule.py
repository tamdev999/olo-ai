"""olo/purges/rule.py — which stored or arriving content the owner has purged (Fable's A23–A27).

A copy of a message's content was stored, and the audit log then records a purge of its source
(``content.purged``): the message is purged, whether or not the copy still existed by then.

* **The message, not a record or a hash.**  A message's content is held by its content record and
  by the record of its calendar parts; a copy of either covers both.  Two messages may share the
  bytes of one calendar part, and each answers for itself.
* **A calendar event is purged revision by revision.**  What arrives is a repeat, and purged, when
  its revision marker (the provider's ``updated``) is that of a copy the purge covers; when it is
  that copy's content under a new marker, told by the digest Olo kept; or when it has no marker
  that says which revision it is.  Any other revision is new content: Olo never held it.  The
  event is the provider's own identifier for it, in whichever calendar of the source it is read
  and in no other source (A27); a title, a time or a guest list never makes two events one.
* **"After" is the audit log's order**, in which the purge and the batch that stored the copy
  committed, never a clock.  The batch is the ``batch.committed`` entry written in the record's
  own transaction, found by its run and by its instant.  That instant and a marker are compared
  for equality alone.
* **Ties favour the purge (A24).**  Of two batches the log cannot tell apart the earlier is taken,
  and a copy whose batch the log does not name is covered by any purge.
* **Content never held is not covered**: a message known by its metadata alone when the purge was
  recorded, or a message or event first seen since.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Optional

from olo.signals import canonical_json

__all__ = ["EVENTS", "EVENT_KINDS", "POSITION", "Copy", "covered", "first_stored", "message_of",
           "purge_of", "purged", "stored_document"]

EVENT_KINDS = ("calendar.event.cancelled", "calendar.event.changed")
#: The condition the index on event identifiers is kept under (olo.store).
EVENTS = "s.kind IN ('calendar.event.cancelled','calendar.event.changed')"
_CALENDAR_PARTS = "ics:"
#: What tells one record of an event's words from another of the same words: the revision, the
#: calendar it was read in, and the document's digest and link, which follow from those.
_NOT_CONTENT = ("updated", "sequence", "calendar_id", "content_refs", "html_link")

#: Where in the audit log the batch that stored record ``s`` committed; 0 when it is not named.
POSITION = ("COALESCE((SELECT MIN(a.id) FROM audit_events a WHERE a.action='batch.committed'"
            " AND a.at=s.ingested_at AND json_extract(a.detail, '$.run_id')=s.run_id), 0)")


@dataclass(frozen=True)
class Copy:
    """Content stored, or about to be, as one record holds it."""
    record: str
    kind: str
    payload: Mapping[str, Any]
    #: The bytes of its document, read only if the rule needs them.
    document: Callable[[], Optional[bytes]]


def stored_document(conn: sqlite3.Connection, source: str,
                    payload: Mapping[str, Any]) -> Optional[bytes]:
    """The bytes of the document a stored record names; None when they are not stored."""
    from olo.blobs import read_blob
    sha = _digest(payload)
    return read_blob(source, sha, conn) if sha else None


def message_of(kind: str, external_id: str) -> str:
    """The message a record belongs to: its canonical signal, or that of its calendar parts."""
    from olo.adapters.gmail_calendar import CALENDAR_KIND
    from olo.canonical import canonical_id
    if kind == CALENDAR_KIND and external_id.startswith(_CALENDAR_PARTS):
        return external_id[len(_CALENDAR_PARTS):]
    return canonical_id(kind, external_id)


# ── Purges, in the log's order ───────────────────────────────────────────────

def _purges(conn: sqlite3.Connection, source: str) -> tuple[int, ...]:
    return tuple(r[0] for r in conn.execute(
        "SELECT id FROM audit_events WHERE action='content.purged' AND"
        " json_extract(detail, '$.source')=? ORDER BY id", (source,)))


def _after(purges: tuple[int, ...], position: Optional[int]) -> Optional[int]:
    """The purge that first covered a copy stored at *position*, if one did."""
    if position is None:
        return None
    return next((p for p in purges if p > position), None)


# ── A message ────────────────────────────────────────────────────────────────

def _message(conn: sqlite3.Connection, source: str, message: str,
             purges: tuple[int, ...]) -> Optional[int]:
    """The purge that covers this message's content.  A record with no content reference held
    none: metadata alone is no copy."""
    (position,) = conn.execute(
        f"SELECT MIN({POSITION}) FROM signals s WHERE s.source=? AND s.external_id IN (?,?,?)"
        " AND json_array_length(s.payload, '$.content_refs') > 0",
        (source, message, f"c:{message}", f"{_CALENDAR_PARTS}{message}")).fetchone()
    return _after(purges, position)


# ── A calendar event's revision ──────────────────────────────────────────────

@dataclass(frozen=True)
class _Purged:
    """A revision's copy that a purge covers."""
    record: str
    payload: Mapping[str, Any]
    purge: int


def _purged_revisions(conn: sqlite3.Connection, source: str, events: set[str],
                      purges: tuple[int, ...]) -> dict[str, list[_Purged]]:
    out: dict[str, list[_Purged]] = {}
    for event in sorted(events):
        for record, payload, position in conn.execute(
                f"SELECT s.external_id, s.payload, {POSITION} FROM signals s WHERE s.source=?"
                f" AND {EVENTS} AND json_extract(s.payload, '$.event_id')=?"
                " AND json_array_length(s.payload, '$.content_refs') > 0 ORDER BY s.id",
                (source, event)):
            purge = _after(purges, position)
            if purge is not None:
                out.setdefault(event, []).append(_Purged(record, json.loads(payload), purge))
    return out


def _marker(payload: Mapping[str, Any]) -> Optional[datetime]:
    """The provider's revision marker; None when there is none, or it names no revision."""
    try:
        said = datetime.fromisoformat(str(payload.get("updated") or ""))
    except ValueError:
        return None
    return said.astimezone(UTC) if said.tzinfo else None


def _digest(payload: Mapping[str, Any]) -> Optional[str]:
    refs = payload.get("content_refs") or []
    return refs[0].get("sha256") if refs else None


def _as_revision(document: Callable[[], Optional[bytes]],
                 of: Mapping[str, Any]) -> Iterator[str]:
    """The digests a document would have had as revision *of*.  The digest Olo keeps covers the
    marker, the change counter and the calendar read, so the same words under a new marker are
    found by putting that revision's in their place.  A counter of 0 may have been left out."""
    try:
        doc = json.loads(document() or b"")
    except (ValueError, zlib.error):                    # a damaged copy says nothing
        return
    if not isinstance(doc, dict):
        return
    said = {"updated": of.get("updated") or None, "calendar_id": of.get("calendar_id")}
    counter = of.get("sequence") or 0
    for sequence in ((counter,) if counter else (0, None)):
        revised = {**doc, **said, "sequence": sequence}
        yield hashlib.sha256(canonical_json(
            {k: v for k, v in revised.items() if v is not None or k not in (*said, "sequence")}
        ).encode()).hexdigest()


def _same_record(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    return all(a.get(k) == b.get(k) for k in {*a, *b} if k not in _NOT_CONTENT)


def _repeats(copy: Copy, old: _Purged) -> bool:
    marker, digest = _marker(copy.payload), _digest(old.payload)
    if (marker is None or copy.record == old.record or marker == _marker(old.payload)
            or digest is not None and digest == _digest(copy.payload)):
        return True
    if copy.document() is None:
        # Its document is not held, being withheld or lost.  Where the record says nothing that
        # the purged one does not, that it was new cannot be shown (A24, ties).
        return _same_record(copy.payload, old.payload)
    return digest is not None and digest in _as_revision(copy.document, old.payload)


def _revision(copy: Copy, old: list[_Purged]) -> Optional[int]:
    """The purge that covers this revision.  One stored before a purge is covered by it."""
    own = [p.purge for p in old if p.record == copy.record]
    return min(own or [p.purge for p in old if _repeats(copy, p)], default=None)


# ── The rule ─────────────────────────────────────────────────────────────────

def covered(conn: sqlite3.Connection, source: str, copies: Iterable[Copy]) -> dict[str, int]:
    """Those of *copies* the owner purged: record → the audit entry of the purge."""
    purges = _purges(conn, source)
    if not purges:
        return {}
    copies = list(copies)
    events = {str(c.payload["event_id"]) for c in copies
              if c.kind in EVENT_KINDS and c.payload.get("event_id")}
    old = _purged_revisions(conn, source, events, purges) if events else {}
    out = {}
    for c in copies:
        event = c.payload.get("event_id") if c.kind in EVENT_KINDS else None
        purge = (_revision(c, old.get(str(event), [])) if event
                 else _message(conn, source, message_of(c.kind, c.record), purges))
        if purge is not None:
            out[c.record] = purge
    return out


def purged(conn: sqlite3.Connection, source: str, message: str) -> bool:
    """The owner purged this message's content."""
    return _message(conn, source, message, _purges(conn, source)) is not None


def purge_of(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[int]:
    """The purge that first covered a canonical signal, by any of its records; None: none."""
    from olo.canonical import records
    rows = records(conn, source, canonical).values()
    copies = [Copy(r[0], r[1], payload, lambda p=payload: stored_document(conn, source, p))
              for r in rows for payload in (json.loads(r[2]),)]
    return min(covered(conn, source, copies).values(), default=None)


def first_stored(conn: sqlite3.Connection, source: str, canonical: str) -> int:
    """Where in the audit log a canonical signal's first record was stored; 0 when the log does
    not say: nothing was written from it any earlier."""
    return conn.execute(
        f"SELECT COALESCE(MIN({POSITION}), 0) FROM signals s WHERE s.source=? AND s.external_id"
        " IN (?,?,?)", (source, canonical, f"c:{canonical}", f"{_CALENDAR_PARTS}{canonical}")
    ).fetchone()[0]
