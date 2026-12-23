"""olo/waits/health.py — what an operator should see about missing information (A8, A12, A15).

Counts, times, source names and opaque references only (olo.waits.gaps.find opens one): no
name, address or text.  What never arrived for a message since its source was activated waits on a
person (``escalated``): it is listed, and no work item is made of it.  What never arrived for
history, and what the owner purged, is listed and waits on no one.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from olo.waits.gaps import Gap, standing
from olo.waits.missing import Missing
from olo.waits.records import CONTENT, PROMISEE, UNRESOLVED, WAITING, lost, waits
from olo.waits.tend import PURGED

__all__ = ["conditions", "escalated", "summary"]


def _all(conn: sqlite3.Connection) -> list[Gap]:
    from olo.canonical import canonical_signals
    return sorted(g for signal in canonical_signals(conn) for g in standing(conn, *signal))


def _escalates(conn: sqlite3.Connection, g: Gap) -> bool:
    """Whose message it is is already an identity question (I13): not counted twice."""
    from olo.boundary import activated, historical
    m = g.missing
    return (g.state == UNRESOLVED and m.what in (CONTENT, PROMISEE)
            and activated(conn, m.source) is not None
            and not historical(conn, m.source, m.canonical))


def escalated(conn: sqlite3.Connection) -> list[Gap]:
    """What never arrived for messages since activation, oldest first: read from the recorded
    ends of waits, so it costs nothing where there are none.  Each gap is its own wait's: one that
    ended otherwise — purged, say — is not listed for a neighbour that ended unresolved."""
    try:
        ended = {Missing(w.source, w.canonical, w.missing, w.subject) for w in waits(conn)
                 if w.state == UNRESOLVED and w.ended_by != PURGED}
        return sorted(g for signal in {(m.source, m.canonical) for m in ended}
                      for g in standing(conn, *signal) if g.missing in ended
                      and _escalates(conn, g))
    except sqlite3.OperationalError:
        return []                             # a database from before missing information


def _unavailable(conn: sqlite3.Connection) -> dict[str, str]:
    """Source → since when it has not answered, for what a wait is owed from it."""
    out: dict[str, str] = {}
    for w in waits(conn):
        since = w.unanswered_since if w.missing == CONTENT and w.state == WAITING else None
        if since is not None:
            out[w.source] = min(since, out.get(w.source, since))
    return out


def _unactivated(conn: sqlite3.Connection) -> list[str]:
    from olo.boundary import activated
    return [r[0] for r in conn.execute("SELECT DISTINCT source FROM signals ORDER BY source")
            if activated(conn, r[0]) is None]


def _in_business(conn: sqlite3.Connection) -> bool:
    """Some source has been activated.  Until then nothing is meant to be decided or asked for
    again, and neither is worth anyone's attention."""
    return conn.execute("SELECT 1 FROM source_activations LIMIT 1").fetchone() is not None


def summary(conn: sqlite3.Connection) -> dict[str, Any]:
    empty = {"gaps": [], "waiting": 0, "unresolved": 0, "escalated": 0, "oldest": None,
             "sources_unavailable": {}, "sources_lost": [], "sources_not_activated": [],
             "policy": None, "counted": False}
    try:
        from olo.waits.policy import policy_in_force
        gaps = _all(conn)
        policy = policy_in_force(conn)
        sources = [r[0] for r in conn.execute(
            "SELECT DISTINCT source FROM source_losses ORDER BY source")]
        return {
            "gaps": [{"ref": g.ref, "missing": g.missing.what, "state": g.state, "sent": g.at}
                     for g in gaps],
            "waiting": sum(g.state != UNRESOLVED for g in gaps),
            "unresolved": sum(g.state == UNRESOLVED for g in gaps),
            "escalated": len(escalated(conn)),
            "oldest": gaps[0].at if gaps else None,
            "sources_unavailable": _unavailable(conn),
            "sources_lost": [s for s in sources if lost(conn, s)],
            "sources_not_activated": _unactivated(conn),
            "policy": policy.version if policy else None,
            "counted": True}
    except sqlite3.OperationalError:
        return empty


def conditions(conn: sqlite3.Connection) -> list[tuple[str, str]]:
    """``(severity, message)`` for olo.health."""
    s = summary(conn)
    out = []
    started = s["counted"] and _in_business(conn)
    if s["escalated"]:
        out.append(("attention", f"{s['escalated']} message(s) since activation lack information"
                                 " that never arrived and need a person: "
                                 + ", ".join(g.ref for g in escalated(conn)[:10])))
    rest = s["unresolved"] - s["escalated"]
    if rest:
        out.append(("attention", f"{rest} other gap(s) in the record will not be filled unless the"
                                 " information arrives"))
    if s["waiting"]:
        out.append(("attention", f"{s['waiting']} gap(s) in the record wait for information, the"
                                 f" oldest from {s['oldest']}"))
        if started and s["policy"] is None:
            out.append(("degraded", "no approved retry policy is in force: nothing missing is"
                                    " asked for again, and no wait ends"))
    out += [("degraded", f"source {source} has not answered since {since}: what it owes stays"
                         " waited for") for source, since in s["sources_unavailable"].items()]
    if started and s["sources_not_activated"]:
        out.append(("attention", "not activated by the owner, so nothing from them is decided and"
                                 " what they hold with a counterparty is a gap in their record: "
                                 + ", ".join(s["sources_not_activated"])))
    return out
