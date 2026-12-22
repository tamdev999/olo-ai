"""olo/purges/reading.py — a stored record as a reader may see it (Fable's A26).

A purge rewrites no record: what a person wrote to describe a purged message or event — an email's
subject, an event's title, place and notes, the name of an attached file — stays in it.  Nothing
that takes a record out of the store for a model, memory, a timeline or a person is given those
fields: it reads them through ``as_read``.  They are withheld by name, never by their wording.

Everything else is read as stored: identifiers and links, times, addresses with their names,
direction and audience.  Code may compare a withheld field where the value appears in nothing it
produces (``olo.verified_reply``).  Whether a record is purged is ``rule``'s to say.

**What a pass wrote** from a purged message, or from such words, is withheld from the same readers
(A29, A34): a work item's statement is then the neutral one (A31), a commitment's wording the fixed
form (A35: never an earlier wording), a proposal's text a mark.  Identity, counterparty, due time,
state, versions and sources are read as stored, and so are the owner's own words.  Which text is
withheld is ``derived``'s to say.
"""
from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Optional

from olo.purges.derived import (
    OUTCOME,
    Text,
    latest_purge,
    reason_of,
    statement_of,
    withheld,
    wording_of,
)
from olo.purges.rule import Copy, covered, stored_document

if TYPE_CHECKING:
    from olo.discovery.items import ItemVersion
    from olo.memory.business_commitments import CommitmentVersion
    from olo.memory.outcomes import Outcome

__all__ = ["WITHHELD", "WITHHELD_COMMITMENT", "as_read", "commitment_as_read", "item_as_read",
           "outcome_as_read", "withheld_record"]

#: What stands where a reason or a proposal is withheld.
WITHHELD = "(withheld by the owner's purge)"
#: A30: the fixed form of a commitment; its due time is stated beside it, as any other's is.
WITHHELD_COMMITMENT = "A commitment to this counterparty, wording withheld by the owner's purge"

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
    if withheld_record(conn, source, record, kind, payload):
        return None, _described_no_more(payload)
    return subject, dict(payload)


def withheld_record(conn: sqlite3.Connection, source: str, record: str, kind: str,
                    payload: Mapping[str, Any]) -> bool:
    """The owner purged the message or event this record is of."""
    copy = Copy(record, kind, payload, lambda: stored_document(conn, source, payload))
    return bool(covered(conn, source, (copy,)))


# ── What a pass wrote ────────────────────────────────────────────────────────

def item_as_read(conn: sqlite3.Connection, item: ItemVersion) -> ItemVersion:
    """A work item's version for a reader."""
    from olo.discovery.wording import CHECK
    if not latest_purge(conn):
        return item
    if withheld(conn, statement_of(conn, item.item_id, item.version)):
        item = dataclasses.replace(item, statement=CHECK)
    if withheld(conn, reason_of(conn, item.item_id, item.version)):
        item = dataclasses.replace(item, reason=WITHHELD)
    return item


def commitment_as_read(conn: sqlite3.Connection, c: CommitmentVersion) -> CommitmentVersion:
    """A commitment's version for a reader (A30, A35)."""
    if latest_purge(conn) and withheld(conn, wording_of(conn, c.commitment_id, c.version)):
        return dataclasses.replace(c, promise=WITHHELD_COMMITMENT)
    return c


def outcome_as_read(conn: sqlite3.Connection, o: Outcome) -> Outcome:
    """A recorded outcome for a reader: what was proposed is a pass's; the reason is the
    owner's own, and theirs to keep."""
    if withheld(conn, (Text(OUTCOME, (o.id,)),)):
        return dataclasses.replace(o, proposal=WITHHELD)
    return o
