"""olo/clock/scan.py — the scheduled scan, and what a due signal says when it is read (Fable's W8,
A44, A44.1, A48; C19.3).

``fire`` takes everything due, earliest first, and for each writes the due signal and its firing
record in one transaction that reads its eligibility again: nothing that changed since the scan
fires, and a crash leaves both or neither.

A due signal is decided as any signal is, except that it waits while its counterparty holds the
clock (``held``).  Due signals hold no one: two of one counterparty are each decided, in the order
of their due times (A44.1).
"""
from __future__ import annotations

import sqlite3
from types import MappingProxyType, ModuleType
from typing import Any, Optional

from olo.clock import commitments, threads
from olo.clock.firings import COMMITMENT, THREAD, Firing, concerns, store
from olo.clock.unread import holders

__all__ = ["basis", "fire", "held", "held_back", "says", "silenced", "stands_for"]

_KINDS: MappingProxyType[str, ModuleType] = MappingProxyType(
    {COMMITMENT: commitments, THREAD: threads})


def fire(conn: sqlite3.Connection, now: str, run_id: str) -> list[Firing]:
    """Fire everything due at *now* that has not fired, as work of the run *run_id*; returns what
    fired."""
    from olo.memory.schema import write_transaction
    out = []
    for found in sorted((f for kind in _KINDS.values() for f in kind.due(conn, now)),
                        key=lambda f: (f.due_at, f.canonical_id)):
        kind = _KINDS[found.kind]
        with write_transaction(conn, "clock_firing"):
            f = kind.still(conn, now, found)
            if f is None:
                continue
            store(conn, f, kind.participants(conn, f), run_id)
            out.append(f)
    return out


def held_back(conn: sqlite3.Connection, now: str) -> tuple[int, Optional[str]]:
    """How many commitments past their due time are held, and the oldest due time (A44)."""
    from olo.memory.business_commitments import held_commitments
    found = held_commitments(conn, now)
    return len(found), found[0][1] if found else None


# ── Reading a due signal ─────────────────────────────────────────────────────

def stands_for(conn: sqlite3.Connection, source: str,
               canonical: str) -> Optional[tuple[str, str]]:
    """The message whose audience, participants and thread are this due signal's; None: it is a
    commitment's, or no due signal."""
    f = concerns(conn, source, canonical)
    return f.message if f else None


def silenced(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """Whether a due signal's words may be in no request: its commitment is unsettled (C19.3)."""
    from olo.memory.business_commitments import unsettled_counterparties
    f = concerns(conn, source, canonical)
    return (f is not None and f.contact_id is not None
            and f.contact_id in unsettled_counterparties(conn, f.contact_id))


def held(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[str]:
    """Why this due signal is not decided yet, or None."""
    f = concerns(conn, source, canonical)
    if f is None:
        return None
    if silenced(conn, source, canonical):
        return "the counterparty's commitments are unsettled"
    if any(holders(conn, m) for m in _KINDS[f.kind].parties(conn, f)):
        return "a message of the counterparty's is not read yet"
    return None


def basis(conn: sqlite3.Connection, source: str, canonical: str) -> dict[str, Any]:
    """What a due signal's words are made from now, for the decision's evidence and its stale check
    (A44, W5); empty for any other signal."""
    f = concerns(conn, source, canonical)
    return _KINDS[f.kind].basis(conn, f) if f else {}


def says(conn: sqlite3.Connection, f: Firing, now: str) -> str:
    """The due signal's words, as a reader of the counterparty's record is given them."""
    return _KINDS[f.kind].says(conn, f, now)
