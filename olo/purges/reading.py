"""olo/purges/reading.py — a stored record as a reader may see it (Fable's A26).

A purge rewrites no record: what a person wrote to describe a purged message or event — an email's
subject, an event's title, place and notes, the name of an attached file — stays in it.  Nothing
that takes a record out of the store for a model, memory, a timeline or a person is given those
fields: it reads them through ``as_read``.  They are withheld by name, never by their wording.

Everything else is read as stored: identifiers and links, times, addresses with their names,
direction and audience.  Code may compare a withheld field where the value appears in nothing it
produces (``olo.verified_reply``).  Whether a record is purged is ``rule``'s to say.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any, Optional

from olo.purges.rule import Copy, covered, stored_document

__all__ = ["as_read"]

#: Where a record describes its message or event, however its adapter named it.
_FIELDS = ("subject", "summary", "title", "location", "description", "notes")
#: Lists whose entries name a file.
_FILES = ("attachments", "calendar_parts")


def _without(fields: Mapping[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {k: v for k, v in fields.items() if k not in names}


def _described_no_more(payload: Mapping[str, Any]) -> dict[str, Any]:
    out = _without(payload, _FIELDS)
    if isinstance(out.get("headers"), dict):
        out["headers"] = _without(out["headers"], _FIELDS)
    for name in _FILES:
        if isinstance(out.get(name), list):
            out[name] = [_without(e, ("filename",)) if isinstance(e, dict) else e
                         for e in out[name]]
    return out


def as_read(conn: sqlite3.Connection, source: str, record: str, kind: str,
            subject: Optional[str], payload: Mapping[str, Any]
            ) -> tuple[Optional[str], dict[str, Any]]:
    """``(subject, payload)`` of a stored record for a reader: as stored, or, when the owner
    purged its message or event, without the fields that describe it."""
    copy = Copy(record, kind, payload, lambda: stored_document(conn, source, payload))
    if covered(conn, source, (copy,)):
        return None, _described_no_more(payload)
    return subject, dict(payload)
