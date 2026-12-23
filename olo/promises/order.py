"""olo/promises/order.py — when a signal's writer is owed, what it waits for, and what a late
change replays (Fable's C3, C6, C9–C11, C14, C17–C20.7).

**Owed** (``due``), always under the signal's latest decision:

* *An invalidation* (C20.3), before anything else the signal owes: it asserts something of a
  counterparty's commitments and, by the records as they now stand, is not the business's (C10)
  or not addressed to them (C9, C20.7).  It covers them alone and is settled by code, with no
  model.  It waits for nothing: not for the decision the change may be owed, nor for an earlier
  message (C20.4).  A replay owed for such a counterparty is settled the same way (C20.6).

and then, only while no new decision is owed:

* *The decision's own run.*  A business-side message whose full content was judged, with an
  identified audience, when its promise was not conclusively "no", when someone in its audience
  had an open commitment as of the message, or when it still asserts anything of a commitment
  (C6, C11, C17).
* *A replay* a late change caused, for the counterparties named (C19).

**Waiting** (``blocked``): the writer waits while an earlier business-side message sharing a
participant is undecided, waits for content, is owed a decision or is owed its own outcome
(C14, C18).  It waits for content while the source may still supply it, whatever was decided on the
message's metadata, and stops once that wait has ended unresolved (A7, A8).  An earlier message
owed an invalidation holds back the later ones to whom it
covers, though they may have left it.  A message whose identity is pending, failed or ambiguous
has no known participants and blocks nothing else; it is a late arrival once it settles.  Nor
does one of a source the owner has not activated (A44.3): only their activation would end that
wait.  It is a gap that the writer is told of (olo.waits.gaps), and a late arrival once its source
is activated.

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
from olo.discovery.audience import (
    Kind,
    SignalAudience,
    address_member,
    addressees,
    signal_audience,
)
from olo.memory.business_commitments import supports
from olo.promises.chronology import Position, chronicles, position, sourced_contacts
from olo.promises.records import (
    DECISION,
    Replay,
    asserted_by,
    asserters,
    has_outcome,
    promisee_reference,
    replays_owed,
)
from olo.purges import purged
from olo.waits.missing import content_missing
from olo.waits.records import CONTENT as MISSING_CONTENT
from olo.waits.records import unresolved

__all__ = [
    "Decision",
    "Due",
    "Later",
    "blocked",
    "blocked_by",
    "decided_signals",
    "due",
    "due_by_rule",
    "later_signals",
    "latest_decision",
    "not_required",
    "signals_with",
]

INVALIDATION, REPLAY = "invalidation", "replay"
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
    kind: str                         # "decision", "replay" or "invalidation"
    seq: int
    #: Settled by code alone: nothing is extracted or matched, and nothing is asserted.
    by_rule: bool
    #: The counterparties whose commitments this run may change.
    contacts: frozenset[str]
    replays: frozenset[Replay] = frozenset()
    #: An invalidation's facts: the message's direction and audience as the records state them.
    facts: str = ""

    @property
    def cause(self) -> str:
        """The outcome's identity beside the signal and decision (C12).  An invalidation's is the
        facts (C20.5): the same ones are one outcome, changed ones another."""
        if self.kind == DECISION:
            return DECISION
        if self.kind == INVALIDATION:
            return f"{INVALIDATION}:{self.facts}"
        triggers = "+".join(str(t) for t in sorted({r.trigger for r in self.replays}))
        return ":".join(p for p in (self.kind, triggers, ",".join(sorted(self.contacts))) if p)

    def only(self, contacts: frozenset[str]) -> Due:
        """The replay for *contacts* alone."""
        return dataclasses.replace(
            self, contacts=contacts,
            replays=frozenset(r for r in self.replays if r.contact_id in contacts))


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
    """C6, C11, C17: whether the writer runs for this decision."""
    if (direction(conn, source, canonical)[0] != SENT or decision.representation != CONTENT
            or audience is None or audience.kind != Kind.PARTIES):
        return False
    return (decision.promise is not False
            or bool(sourced_contacts(conn, source, canonical))
            or _open_before(conn, addressees(conn, source, canonical),
                            position(conn, source, canonical)))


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


def _facts(conn: sqlite3.Connection, source: str, canonical: str) -> str:
    """The message's direction and audience as the records now state them, naming no address."""
    people = sorted(addressees(conn, source, canonical))
    audience = signal_audience(conn, source, canonical)
    others = sorted(promisee_reference(source, canonical, m) for m in (
        audience.members if audience else ()) if m.startswith(address_member("")))
    kind = audience.kind.value if audience else "unsettled"
    said = direction(conn, source, canonical)[0] or "unknown"
    return f"{said}:{kind}:{','.join((*people, *others))}"


def _unsupported(conn: sqlite3.Connection, source: str,
                 canonical: str) -> tuple[frozenset[str], frozenset[Replay]]:
    """C20.1, C20.6: the counterparties of whose commitments the signal asserts something it does
    not support now, and the replays it owes for anyone it does not."""
    def lost(contact: str) -> bool:
        return not supports(conn, source, canonical, contact)
    return (frozenset(c for c in {c for c, _ in asserted_by(conn, source, canonical)} if lost(c)),
            frozenset(r for r in replays_owed(conn, source, canonical) if lost(r.contact_id)))


def due_by_rule(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[Due]:
    """What this signal owes that code alone settles now, whatever else it or any other signal
    waits for (C20.3, C20.4, C20.6); None: nothing."""
    standing, replays = _unsupported(conn, source, canonical)
    contacts = standing | {r.contact_id for r in replays}
    if not contacts:
        return None
    seq = latest_decision(conn, source, canonical).seq
    if standing:
        return Due(INVALIDATION, seq, True, contacts, replays, _facts(conn, source, canonical))
    return Due(REPLAY, seq, True, contacts, replays)


def due(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[Due]:
    """The run this signal's writer owes now, or None."""
    by_rule = due_by_rule(conn, source, canonical)
    if by_rule is not None:
        return by_rule
    decision = _settled_decision(conn, source, canonical)
    if decision is None:
        return None
    owed = replays_owed(conn, source, canonical)
    if not has_outcome(conn, source, canonical, decision.seq) and _called_for(
            conn, source, canonical, decision, signal_audience(conn, source, canonical)):
        return Due(DECISION, decision.seq, False, addressees(conn, source, canonical), owed)
    if owed:
        return Due(REPLAY, decision.seq, False, frozenset(r.contact_id for r in owed), owed)
    return None


def not_required(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[int]:
    """The decision whose own run nothing calls for and no outcome records yet, else None: not
    while whom the message is to is not known, because a record's identity is pending or the
    audience is undetermined.  Such a message covers no one, not even by asserting nothing
    (A10)."""
    decision = _settled_decision(conn, source, canonical)
    audience = signal_audience(conn, source, canonical)
    if (decision is None or audience is None or audience.kind == Kind.UNDETERMINED
            or has_outcome(conn, source, canonical, decision.seq)
            or _called_for(conn, source, canonical, decision, audience)):
        return None
    return decision.seq


# ── Order ────────────────────────────────────────────────────────────────────

def signals_with(conn: sqlite3.Connection, contacts: frozenset[str]) -> list[Position]:
    """Every canonical signal with one of *contacts* among its participants, or still asserting
    something of a commitment to them (they may have left it, C20.7), by position."""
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
    from olo.boundary import activated
    from olo.discovery.passes import decision_owed
    from olo.participants import participants_of
    source, canonical = at.signal
    if activated(conn, source) is None:
        return None                                  # nothing Olo owes would end the wait (A44.3)
    by_rule = due_by_rule(conn, source, canonical)
    if by_rule is not None and by_rule.contacts & contacts:
        return "is owed its commitment outcome"
    if signal_audience(conn, source, canonical) is None:
        return None                                  # identity pending or failed
    if direction(conn, source, canonical)[0] != SENT:
        return None                                  # not a business-side message
    from olo.canonical import records
    record = next(iter(records(conn, source, canonical).values()))[0]
    shared = frozenset(participants_of(conn, source, record)) & contacts
    if not shared:
        return None
    if content_missing(conn, source, canonical):
        return None if unresolved(conn, source, canonical, MISSING_CONTENT) \
            else "waits for its content"
    if isinstance(basis(conn, source, canonical), Waiting):
        return "waits for its content"               # here, and its switch not yet recorded
    if decision_owed(conn, source, canonical):
        return "is owed a decision"
    found = due(conn, source, canonical)
    if found is not None and (found.kind == DECISION or found.contacts & shared):
        return "is owed its commitment outcome"
    return None


def blocked_by(conn: sqlite3.Connection, source: str, canonical: str,
               contacts: frozenset[str]) -> Optional[tuple[Position, str]]:
    """The earliest message a writer run for *contacts* must wait for, and why (C14, C18)."""
    mine = position(conn, source, canonical)
    for at in signals_with(conn, contacts):
        if at >= mine:
            break
        why = _why_unsettled(conn, at, contacts)
        if why:
            return at, why
    return None


def blocked(conn: sqlite3.Connection, source: str, canonical: str,
            contacts: frozenset[str]) -> Optional[str]:
    """Why a writer run for *contacts* must wait, or None."""
    found = blocked_by(conn, source, canonical, contacts)
    return found and f"an earlier message ({found[0].source}:{found[0].canonical}) {found[1]}"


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
    called for.  One still to run sees the change on its own run.  One the owner purged is not
    judged again: what it asserts stands (A30)."""
    mine = position(conn, source, canonical)
    out = []
    for at in signals_with(conn, contacts):
        if (at <= mine or direction(conn, *at.signal)[0] != SENT
                or purged(conn, *at.signal)):
            continue
        shared = addressees(conn, *at.signal) & contacts
        decision = latest_decision(conn, *at.signal)
        if not shared or decision is None or decision.representation != CONTENT:
            continue
        unrecorded = not_required(conn, *at.signal)
        if unrecorded is not None or has_outcome(conn, *at.signal):
            out.append(Later(*at.signal, shared, unrecorded))
    return out
