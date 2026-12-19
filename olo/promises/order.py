"""olo/promises/order.py — when a signal's writer is owed, what it waits for, and what a late
change replays (Fable's C3, C6, C9–C11, C14, C17–C19.6).

**Owed** (``due``), always for the signal's latest decision, and only while no new decision is
owed:

* *The decision's own run.*  A business-side message whose full content was judged, with an
  identified audience, when its promise was not conclusively "no", when someone in its audience
  had an open commitment as of the message, or when it still asserts anything of a commitment
  (C6, C11, C17).  A message now read as the counterparty's, or with no audience of its own,
  that still does is settled by rule alone, with no model (C3, C10).
* *A replay* a late change caused, for the counterparties named (C19).
* *A party who left* the message's audience: it asserts nothing of theirs any more, by rule (C9).

**Waiting** (``blocked``): the writer waits while an earlier business-side message sharing a
participant is undecided, waits for content, is owed a decision or is owed its own outcome
(C14, C18).  A party who left an earlier message still shares it until it stops asserting
anything of their commitments.  A message whose identity is pending, failed or ambiguous has
no known participants and blocks nothing; it is a late arrival once it settles.  A rule-only
run waits for nothing.

**Replays** (``later_signals``): after an outcome changed what its message leaves of someone's
commitment, even if its current state did not (C19.6), every later business-side message to them
whose own writer had already finished, or was not called for, is owed again for them alone
(C19, C19.2).
"""
from __future__ import annotations

import dataclasses
import json
import sqlite3
from dataclasses import dataclass
from typing import Optional

from olo.canonical import CONTENT, Waiting, basis, decidable, direction
from olo.discovery.audience import Kind, SignalAudience, signal_audience
from olo.promises.chronology import Position, chronicles, position, sourced_contacts
from olo.promises.records import DECISION, Replay, asserters, has_outcome, replays_owed

__all__ = [
    "Decision",
    "Due",
    "Later",
    "addressed",
    "blocked",
    "decided_signals",
    "due",
    "later_signals",
    "latest_decision",
    "not_required",
]

_CONTACT = "contact:"
SENT = "sent"


@dataclass(frozen=True)
class Decision:
    seq: int
    representation: str
    #: The recorded promise conclusion; None when the decision asked no one.
    promise: Optional[bool]


@dataclass(frozen=True)
class Due:
    """One run the signal's writer owes."""
    kind: str                         # "decision", "replay" or "audience"
    seq: int
    #: Settled by code alone: nothing is extracted or matched.
    by_rule: bool
    #: The counterparties whose commitments this run may change.
    contacts: frozenset[str]
    replays: frozenset[Replay] = frozenset()

    @property
    def cause(self) -> str:
        if self.kind == DECISION:
            return DECISION
        triggers = "+".join(str(t) for t in sorted({r.trigger for r in self.replays}))
        return ":".join(p for p in (self.kind, triggers, ",".join(sorted(self.contacts))) if p)

    def only(self, contacts: frozenset[str]) -> Due:
        """The replay for *contacts* alone."""
        return dataclasses.replace(
            self, contacts=contacts,
            replays=frozenset(r for r in self.replays if r.contact_id in contacts))


def addressed(audience: Optional[SignalAudience]) -> frozenset[str]:
    """The identified people a message was visibly addressed to: those a commitment can be
    made to (C2, C3, C15)."""
    if audience is None or audience.kind != Kind.PARTIES:
        return frozenset()
    return frozenset(m[len(_CONTACT):] for m in audience.members if m.startswith(_CONTACT))


def latest_decision(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[Decision]:
    row = conn.execute(
        "SELECT p.seq, p.representation, e.evidence FROM processed_signals p LEFT JOIN"
        " decision_evidence e ON e.source=p.source AND e.canonical_id=p.canonical_id AND"
        " e.seq=p.seq WHERE p.source=? AND p.canonical_id=? ORDER BY p.seq DESC LIMIT 1",
        (source, canonical)).fetchone()
    if row is None:
        return None
    shared = json.loads(row[2]).get("shared") if row[2] else None
    return Decision(row[0], row[1], shared.get("promise") if shared else None)


def _open_before(conn: sqlite3.Connection, contacts: frozenset[str], at: Position) -> bool:
    for contact in sorted(contacts):
        for c in chronicles(conn, contact).values():
            state = None if c.retracted else c.before(at)
            if state is not None and state.status == "open":
                return True
    return False


def _called_for(conn: sqlite3.Connection, source: str, canonical: str, decision: Decision,
                audience: Optional[SignalAudience]) -> bool:
    """C6, C11, C17: whether the writer runs for this decision of a business-side message."""
    if (decision.representation != CONTENT or audience is None
            or audience.kind != Kind.PARTIES):
        return False
    return (decision.promise is not False
            or bool(sourced_contacts(conn, source, canonical))
            or _open_before(conn, addressed(audience), position(conn, source, canonical)))


def _settled_decision(conn: sqlite3.Connection, source: str,
                      canonical: str) -> Optional[Decision]:
    """The latest decision, unless a new one is owed or the signal is not decidable (C13)."""
    from olo.discovery.passes import decision_owed
    decision = latest_decision(conn, source, canonical)
    if (decision is None or decidable(conn, source, canonical) is None
            or decision_owed(conn, source, canonical)):
        return None
    return decision


def decided_signals(conn: sqlite3.Connection) -> list[Position]:
    """Every signal with a decision, in message-time order: the only ones that can owe a run."""
    return sorted(position(conn, *signal) for signal in conn.execute(
        "SELECT DISTINCT source, canonical_id FROM processed_signals").fetchall())


def due(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[Due]:
    """The run this signal's writer owes now, or None."""
    decision = _settled_decision(conn, source, canonical)
    if decision is None:
        return None
    audience = signal_audience(conn, source, canonical)
    business = direction(conn, source, canonical)[0] == SENT
    standing = sourced_contacts(conn, source, canonical)
    owed = replays_owed(conn, source, canonical)
    people = addressed(audience) if business else frozenset()
    left = frozenset() if audience is None or audience.kind == Kind.UNDETERMINED \
        else standing - people
    if not has_outcome(conn, source, canonical, decision.seq):
        if business and _called_for(conn, source, canonical, decision, audience):
            return Due(DECISION, decision.seq, False, people | left, owed)
        if left and not people:
            return Due(DECISION, decision.seq, True, left, owed)
    if owed:
        contacts = frozenset(r.contact_id for r in owed)
        return Due("replay", decision.seq, not contacts & people, contacts, owed)
    if left:
        return Due("audience", decision.seq, True, left)
    return None


def not_required(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[int]:
    """The decision whose own run nothing calls for and no outcome records yet, else None."""
    decision = _settled_decision(conn, source, canonical)
    if decision is None or has_outcome(conn, source, canonical, decision.seq):
        return None
    found = due(conn, source, canonical)
    return None if found is not None and found.kind == DECISION else decision.seq


# ── Order ────────────────────────────────────────────────────────────────────

def _signals_with(conn: sqlite3.Connection, contacts: frozenset[str]) -> list[Position]:
    """Every canonical signal with one of *contacts* among its participants, or still asserting
    something of a commitment to them (they may have left it, C9), by position."""
    from olo.canonical import canonical_of
    if not contacts:
        return []
    marks = ",".join("?" * len(contacts))
    names = sorted(contacts)
    found = {signal for contact in names for signal in asserters(conn, contact)}
    for source, sid in conn.execute(
            f"SELECT source, signal_id FROM signal_participants WHERE contact_id IN ({marks})"
            f" UNION SELECT source, signal_id FROM signal_resolution WHERE contact_id IN"
            f" ({marks})", (*names, *names)).fetchall():
        canonical = canonical_of(conn, source, sid)
        if canonical is not None:
            found.add((source, canonical))
    return sorted(position(conn, *signal) for signal in found)


def _why_unsettled(conn: sqlite3.Connection, at: Position,
                   contacts: frozenset[str]) -> Optional[str]:
    """Why this earlier signal still holds later ones to *contacts* back (C18), or None."""
    from olo.discovery.passes import decision_owed
    from olo.participants import participants_of
    source, canonical = at.signal
    if signal_audience(conn, source, canonical) is None:
        return None                                  # identity pending or failed
    standing = sourced_contacts(conn, source, canonical)
    if direction(conn, source, canonical)[0] != SENT and not standing:
        return None                                  # not a business-side message
    from olo.canonical import records
    record = next(iter(records(conn, source, canonical).values()))[0]
    shared = (frozenset(participants_of(conn, source, record)) | standing) & contacts
    if not shared:
        return None
    if isinstance(basis(conn, source, canonical), Waiting):
        return "waits for its content"
    if decision_owed(conn, source, canonical):
        return "is owed a decision"
    found = due(conn, source, canonical)
    if found is not None and (found.kind == DECISION or found.contacts & shared):
        return "is owed its commitment outcome"
    return None


def blocked(conn: sqlite3.Connection, source: str, canonical: str,
            contacts: frozenset[str]) -> Optional[str]:
    """Why a writer run for *contacts* must wait (C14, C18), or None."""
    mine = position(conn, source, canonical)
    for at in _signals_with(conn, contacts):
        if at >= mine:
            break
        why = _why_unsettled(conn, at, contacts)
        if why:
            return f"an earlier message ({at.source}:{at.canonical}) {why}"
    return None


@dataclass(frozen=True)
class Later:
    """A later message a change replays: who it was addressed to, and — when its own run was
    never called for — the decision that record is owed for."""
    source: str
    canonical: str
    contacts: frozenset[str]
    unrecorded: Optional[int]


def later_signals(conn: sqlite3.Connection, source: str, canonical: str,
                  contacts: frozenset[str]) -> list[Later]:
    """C19: the later business-side messages to *contacts* whose own writer finished or was not
    called for.  One still to run sees the change on its own run."""
    mine = position(conn, source, canonical)
    out = []
    for at in _signals_with(conn, contacts):
        if at <= mine or direction(conn, *at.signal)[0] != SENT:
            continue
        shared = addressed(signal_audience(conn, *at.signal)) & contacts
        decision = latest_decision(conn, *at.signal)
        if not shared or decision is None or decision.representation != CONTENT:
            continue
        unrecorded = not_required(conn, *at.signal)
        if unrecorded is not None or has_outcome(conn, *at.signal):
            out.append(Later(*at.signal, shared, unrecorded))
    return out
