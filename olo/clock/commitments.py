"""olo/clock/commitments.py — a commitment whose due time has come (Fable's W8, A6, A20, A30, C8,
C19.3, C20.2, A44).

Eligibility is ``olo.memory.business_commitments.due_commitments``.  The due signal is of the
source whose message states the due time, at that time, so that source's boundary governs it (A6).
Its audience is the commitment's counterparty; no one is its author.  The counterparty has an open
commitment, so Jev alone never dismisses it (M7).

What it says is whose commitment is due and when, and what has been recorded of it since: made by
code when it is read, from the commitment's version at that moment (``basis``), never stored and
never by a model.  The promise's own words are in the counterparty's open commitments, as any
request reads them.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Optional

from olo.clock.firings import COMMITMENT, Firing, fired, instant

__all__ = ["basis", "due", "participants", "parties", "says", "still"]


def due(conn: sqlite3.Connection, now: str, contact_id: Optional[str] = None) -> list[Firing]:
    """What is due at *now* and has not fired."""
    from olo.memory import business_commitments as commitments
    out = []
    for d in commitments.due_commitments(conn, now, contact_id):
        if fired(conn, COMMITMENT, d.commitment_id, d.due_at):
            continue
        at = instant(d.due_at)
        source, _ = commitments.due_sources(conn, d.contact_id)[d.commitment_id]
        out.append(Firing(COMMITMENT, d.commitment_id, at, d.version, d.contact_id, source,
                          f"due:{d.commitment_id}:{at}", d.late, now))
    return out


def still(conn: sqlite3.Connection, now: str, f: Firing) -> Optional[Firing]:
    """*f* as it stands now, or None: it moved on, or another run fired it."""
    return next((d for d in due(conn, now, f.contact_id)
                 if (d.thing, d.due_at) == (f.thing, f.due_at)), None)


def participants(conn: sqlite3.Connection, f: Firing) -> dict[str, str]:
    return {f.contact_id: "counterparty"}


def parties(conn: sqlite3.Connection, f: Firing) -> frozenset[str]:
    from olo.discovery.audience import contact_member
    return frozenset({contact_member(f.contact_id)})


def basis(conn: sqlite3.Connection, f: Firing) -> dict[str, Any]:
    """The version its words are made from (A44)."""
    from olo.memory.business_commitments import current_commitment
    return {"commitment": f.thing, "version": current_commitment(conn, f.thing).version}


# ── What it says ─────────────────────────────────────────────────────────────

_SINCE = {
    "fulfilled": " The business has since been recorded as having kept it.",
    "withdrawn": " The business has since taken it back.",
    "retracted": " No message supports it any longer.",
}


def _since(conn: sqlite3.Connection, f: Firing, now: str) -> str:
    """What has been recorded of the commitment since it was due at that time."""
    from olo.discovery.candidates import words
    from olo.memory.business_commitments import current_commitment
    c = current_commitment(conn, f.thing)
    if c.status != "open":
        return _SINCE[c.status]
    if not c.due_at:
        return " It has since had no due time."
    if instant(c.due_at) != f.due_at:
        return f" It has since been given another due time: {words(conn, c.due_at, now)}."
    return ""


def says(conn: sqlite3.Connection, f: Firing, now: str) -> str:
    from olo.discovery.candidates import words
    row = conn.execute("SELECT display_name FROM contacts WHERE id=?", (f.contact_id,)).fetchone()
    who = (row[0] if row else "") or "this counterparty"
    return (f"A commitment the business made to {who} has reached its due time:"
            f" {words(conn, f.due_at, now)}.{_since(conn, f, now)}")
