"""olo/promises/health.py — what an operator should see about commitment writing (Fable's C14, C15,
C19.3, C20.2): outcomes owed and the oldest, runs that failed, whose commitments are unsettled and
why — messages that no longer support what they assert, replays outstanding — and promisees for
whom no commitment could be recorded.

Counts and times only: no name, address or promise.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Optional

from olo.canonical import direction
from olo.memory.business_commitments import unsettled_counterparties
from olo.promises.effects import ready
from olo.promises.order import INVALIDATION, SENT, decided_signals, due, not_required
from olo.promises.records import DECISION, replays_owed, unknown_promises

__all__ = ["conditions", "summary"]

_EMPTY = {"outcomes_owed": 0, "outcomes_owed_oldest": None, "outcomes_waiting": 0,
          "outcomes_failed": 0, "invalidations_owed": 0, "replays_owed": 0,
          "replays_owed_oldest": None, "counterparties_unsettled": 0,
          "promisees_not_recorded": 0, "unknown_promises": 0}


def _promisees_not_recorded(conn: sqlite3.Connection) -> int:
    """C15: unsettled promisees of each signal's latest decision run (one since identified is
    decided again, and leaves the count when that run records them).  A message since found to
    be the counterparty's, or judged again with nothing to call for the writer, has none."""
    return sum(
        len(json.loads(unresolved)) for source, canonical, unresolved in conn.execute(
            "SELECT o.source, o.canonical_id, o.unresolved FROM commitment_outcomes o WHERE"
            " o.cause=? AND o.unresolved<>'[]' AND o.seq=(SELECT MAX(seq) FROM"
            " commitment_outcomes WHERE source=o.source AND canonical_id=o.canonical_id AND"
            " cause=o.cause)", (DECISION,)).fetchall()
        if direction(conn, source, canonical)[0] == SENT
        and not_required(conn, source, canonical) is None)


def summary(conn: sqlite3.Connection) -> dict[str, Optional[int | str]]:
    out = dict(_EMPTY)
    try:
        out["promisees_not_recorded"] = _promisees_not_recorded(conn)
        out["unknown_promises"] = len(unknown_promises(conn))
        out["counterparties_unsettled"] = len(unsettled_counterparties(conn))
        failed = {(r[0], r[1]) for r in conn.execute(
            "SELECT source, canonical_id FROM commitment_failures")}
        for at in decided_signals(conn):
            replays = replays_owed(conn, *at.signal)
            if replays:
                out["replays_owed"] += len({r.contact_id for r in replays})
                out["replays_owed_oldest"] = out["replays_owed_oldest"] or at.at
            owed = due(conn, *at.signal)
            if owed is None:
                continue
            out["outcomes_owed"] += 1
            out["invalidations_owed"] += owed.kind == INVALIDATION
            out["outcomes_owed_oldest"] = out["outcomes_owed_oldest"] or at.at
            out["outcomes_failed"] += at.signal in failed
            out["outcomes_waiting"] += isinstance(ready(conn, *at.signal, owed), str)
    except sqlite3.OperationalError:
        return dict(_EMPTY)                     # a database from before the commitment writer
    return out


def conditions(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """``(severity, message)`` for olo.health."""
    s = summary(conn)
    out = []
    if s["outcomes_failed"]:
        out.append(("degraded", f"{s['outcomes_failed']} message(s) whose commitment writer"
                                " failed: nothing was written, and each is retried"))
    if s["outcomes_owed"]:
        out.append(("attention", f"{s['outcomes_owed']} message(s) owed a commitment outcome,"
                                 f" the oldest from {s['outcomes_owed_oldest']};"
                                 f" {s['outcomes_waiting']} wait for an earlier message"))
    if s["counterparties_unsettled"]:
        out.append(("attention", f"{s['counterparties_unsettled']} counterparty(ies) with"
                                 f" unsettled commitments: {s['invalidations_owed']} message(s)"
                                 " no longer support what they asserted;"
                                 f" {s['replays_owed']} replay(s) owed, the oldest from"
                                 f" {s['replays_owed_oldest']}"))
    if s["promisees_not_recorded"]:
        out.append(("attention", f"{s['promisees_not_recorded']} promisee(s) of the business's"
                                 " messages have no settled identity: no commitment to them is"
                                 " recorded"))
    if s["unknown_promises"]:
        out.append(("attention", f"{s['unknown_promises']} message(s) refer to a promise Olo has"
                                 " no record of: nothing is matched to it and nothing changes"))
    return out
