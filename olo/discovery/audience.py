"""olo/discovery/audience.py — who a canonical signal, and a work item, is for (Fable's M1, M3,
K1–K5; specification §6, Work items and Candidate gathering).

Everything here is read from the recorded dispositions of a message's combined records
(olo.participants, olo.canonical R7), never from its text.

* **Members.**  An outside party is a contact (``contact:<id>``) or, while unsettled, its
  address (``address:<email>``).  The business's own addresses and automated senders are never
  members.  An address is *visible* when either record names it in a role other than Bcc.
* **Kind (K1).**  Derived in order: no kind while identity is pending or failed (no decision,
  obligation 6); ``undetermined`` while ambiguous; ``parties`` with at least one visible party,
  or with exactly one Bcc recipient and no visible party (that recipient is then the audience);
  ``hidden`` with several Bcc recipients and no visible party; ``none`` when identity is
  settled and no outside party is named.  An empty set is never a stored or comparable value.
* **Audience (M1).**  The visible parties; a Bcc recipient is never in an audience beside
  others, but restricts context (``restricted``), with no stated cause.  Every count is over
  the message's combined records, so an address found only in content counts (obligation 7;
  ``olo.participants.outside_parties`` counts one record, enough for its Calendar-only use).
* **Reach (M3, S3, K3–K5).**  ``reach`` says what a signal may do to an item once the same
  matter is confirmed: answer it, inform it, stop it safely, or nothing.
"""
from __future__ import annotations

import dataclasses
import sqlite3
from dataclasses import dataclass
from enum import Enum
from typing import Optional

__all__ = [
    "BUSINESS",
    "UNKNOWN_AUTHOR",
    "Kind",
    "Reach",
    "SignalAudience",
    "address_member",
    "addressees",
    "author_address",
    "contact_member",
    "equal_audiences",
    "member_addresses",
    "named_parties",
    "reach",
    "signal_audience",
]

#: The author of a business-side message.
BUSINESS = "business"
#: An author that is neither an outside party nor the business: an automated sender, or a
#: message whose records disagree on direction and whose sender is the business (R12), or a due
#: signal of the clock.
UNKNOWN_AUTHOR = "unknown"

_CONTACT = "contact:"
_BCC = "bcc"
_FROM_ROLES = ("from", "organizer")
_SETTLED = ("resolved", "unresolved", "skipped")


class Kind(str, Enum):
    PARTIES = "parties"
    NONE = "none"
    UNDETERMINED = "undetermined"
    HIDDEN = "hidden"


class Reach(str, Enum):
    ANSWER = "answer"
    INFORM = "inform"
    STOP = "stop"


def contact_member(contact_id: str) -> str:
    return f"{_CONTACT}{contact_id}"


def address_member(email: str) -> str:
    return f"address:{email}"


@dataclass(frozen=True)
class SignalAudience:
    """A canonical signal's audience as its combined records settle it."""
    kind: Kind
    #: The audience (M1): visible parties, or the sole Bcc recipient.
    members: frozenset[str]
    #: Bcc recipients not in the audience (never shown beside others; they restrict context).
    hidden: frozenset[str]
    #: ``BUSINESS``, ``UNKNOWN_AUTHOR`` or the author's member key.
    author: str

    @property
    def everyone(self) -> frozenset[str]:
        """Every outside party on the signal, visible or not."""
        return self.members | self.hidden

    @property
    def single(self) -> bool:
        """One outside party in all: one judging pass suffices (M2)."""
        return len(self.everyone) == 1

    @property
    def restricted(self) -> bool:
        """Context is shared-only: several parties, a hidden one, or an unsettled one."""
        return not self.single or any(m.startswith("address:") for m in self.everyone)


# ── Reading the combined records ─────────────────────────────────────────────

def _record_ids(conn: sqlite3.Connection, source: str, canonical: str) -> list[str]:
    from olo.canonical import records
    return [row[0] for row in records(conn, source, canonical).values()]


def _member(disposition: str, contact_id: Optional[str], decided: Optional[str],
            email: str) -> Optional[str]:
    if disposition == "own":
        return None
    if disposition == "participant" and contact_id:
        return contact_member(contact_id)
    if disposition == "contested" and decided:
        return contact_member(decided)
    return address_member(email)


def _addresses(conn: sqlite3.Connection, source: str, ids: list[str]) -> list[tuple]:
    """``(role, email, member)`` of every outside address on the message's records."""
    from olo.adapters.contacts import is_automated_sender
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    out = []
    for role, email, disposition, cid, decided in conn.execute(
            "SELECT role, email, disposition, contact_id, decided_contact_id FROM"
            f" signal_addresses WHERE source=? AND signal_id IN ({marks})"
            " ORDER BY signal_id, role, email", (source, *ids)):
        member = _member(disposition, cid, decided, email)
        if member is not None and not is_automated_sender(email):
            out.append((role, email, member))
    return out


def _unsettled(conn: sqlite3.Connection, source: str, ids: list[str]) -> bool:
    """Some record's identity is still pending or has failed (obligation 6)."""
    if not ids:
        return False
    marks = ",".join("?" * len(ids))
    return conn.execute(
        f"SELECT 1 FROM signal_resolution WHERE source=? AND signal_id IN ({marks})"
        " AND identity_status IN ('pending','failed')", (source, *ids)).fetchone() is not None


def _own_sender(conn: sqlite3.Connection, source: str, ids: list[str]) -> bool:
    if not ids:
        return False
    marks = ",".join("?" * len(ids))
    return conn.execute(
        f"SELECT 1 FROM signal_addresses WHERE source=? AND signal_id IN ({marks})"
        " AND role IN ('from','organizer') AND disposition='own'", (source, *ids)
    ).fetchone() is not None


def _author(conn: sqlite3.Connection, source: str, canonical: str,
            found: list[tuple]) -> str:
    """The business for its own messages and events it organises; the outside sender or
    organiser; otherwise no outside author — an automated sender, or a message read as
    counterparty-authored (R12) whose sender is the business's own."""
    from olo.canonical import direction
    said, _ = direction(conn, source, canonical)
    if said == "sent":
        return BUSINESS
    authors = sorted({m for role, _, m in found if role in _FROM_ROLES})
    if authors:
        return authors[0]
    if said is None and _own_sender(conn, source, _record_ids(conn, source, canonical)):
        return BUSINESS
    return UNKNOWN_AUTHOR


def signal_audience(conn: sqlite3.Connection, source: str,
                    canonical: str) -> Optional[SignalAudience]:
    """The canonical signal's audience (K1), or None while its identity is pending or failed
    (it receives no decision: obligation 6).  Every record counts: one record settled beside
    another whose identity is pending or failed is no audience — that record's addresses are
    not yet known.  A due signal names no address and has no author: it is for its commitment's
    counterparty (W8), or for whom its thread's last message is for (A48)."""
    from olo.canonical import identity_status
    from olo.clock import concerns
    due = concerns(conn, source, canonical)
    if due is not None and due.message is None:
        return SignalAudience(Kind.PARTIES, frozenset({contact_member(due.contact_id)}),
                              frozenset(), UNKNOWN_AUTHOR)
    if due is not None:
        of = signal_audience(conn, *due.message)
        return dataclasses.replace(of, author=UNKNOWN_AUTHOR) if of else None
    ids = _record_ids(conn, source, canonical)
    status = identity_status(conn, source, canonical)
    if (status not in _SETTLED and status != "ambiguous") or _unsettled(conn, source, ids):
        return None
    found = _addresses(conn, source, ids)
    author = _author(conn, source, canonical, found)
    visible = frozenset(m for role, _, m in found if role != _BCC)
    blind = frozenset(m for _, _, m in found) - visible
    if status == "ambiguous":
        return SignalAudience(Kind.UNDETERMINED, frozenset(), visible | blind, author)
    if visible:
        return SignalAudience(Kind.PARTIES, visible, blind, author)
    if len(blind) == 1:
        return SignalAudience(Kind.PARTIES, blind, frozenset(), author)
    if blind:
        return SignalAudience(Kind.HIDDEN, frozenset(), blind, author)
    return SignalAudience(Kind.NONE, frozenset(), frozenset(), author)


def author_address(conn: sqlite3.Connection, source: str, canonical: str) -> str:
    """The outside address the message came from, which everyone on it may see; '' for none."""
    return next((email for role, email, _ in _addresses(
        conn, source, _record_ids(conn, source, canonical)) if role in _FROM_ROLES), "")


def named_parties(conn: sqlite3.Connection, source: str,
                  canonical: str) -> tuple[frozenset[str], frozenset[str]]:
    """``(visible, blind-copied)`` outside parties the addresses recorded so far name on the
    message, whatever its identity still waits for."""
    found = _addresses(conn, source, _record_ids(conn, source, canonical))
    visible = frozenset(m for role, _, m in found if role != _BCC)
    return visible, frozenset(m for _, _, m in found) - visible


def addressees(conn: sqlite3.Connection, source: str, canonical: str) -> frozenset[str]:
    """The contacts the message is visibly addressed to, or its sole Bcc recipient, by the
    addresses recorded so far: those a commitment can be made to (C2, C3, C15).  For a settled
    ``parties`` audience, its identified members.  A further record whose identity is still
    pending takes no one off the message, though there is no audience to judge it on yet."""
    named, blind = named_parties(conn, source, canonical)
    if not named:
        named = blind if len(blind) == 1 else frozenset()
    return frozenset(m[len(_CONTACT):] for m in named if m.startswith(_CONTACT))


def member_addresses(conn: sqlite3.Connection, source: str, canonical: str,
                     audience: SignalAudience) -> dict[str, tuple[str, ...]]:
    """Each audience member's addresses as everyone in the audience may see them (the
    commitment writer names its promisees by them, C2): those visible on the message, or — for
    the sole Bcc recipient — the ones blind-copied."""
    visible: dict[str, set[str]] = {m: set() for m in audience.members}
    blind: dict[str, set[str]] = {m: set() for m in audience.members}
    for role, email, member in _addresses(conn, source, _record_ids(conn, source, canonical)):
        if member in audience.members:
            (blind if role == _BCC else visible)[member].add(email)
    return {m: tuple(sorted(visible[m] or blind[m])) for m in visible}


# ── What a signal may do to an item (M3, S3, K3–K5) ──────────────────────────

_NEVER_JOIN = (Kind.UNDETERMINED, Kind.HIDDEN)


def _parties_reach(sig: SignalAudience, audience: frozenset[str]) -> Optional[Reach]:
    if not audience & sig.everyone:
        return None                                    # no participant in common
    if audience <= sig.members:
        if sig.author in audience:
            return Reach.ANSWER
        if sig.author in (BUSINESS, UNKNOWN_AUTHOR) and audience == sig.members:
            return Reach.ANSWER                        # S3: exact audience only
        return Reach.INFORM
    if len(audience) == 1 and audience <= sig.hidden:
        return Reach.INFORM                            # a one-person item, its member in Bcc
    return Reach.STOP


def reach(sig: SignalAudience, item_kind: Kind, item_audience: frozenset[str],
          linked: bool) -> Optional[Reach]:
    """What *sig* may do to an item of *item_kind* and *item_audience* once the same matter is
    confirmed (None: the item is not a candidate).  *linked*: the two share a provider thread
    in one mailbox or a linked provider record (K2; needed only between ``none`` kinds)."""
    if item_kind in _NEVER_JOIN or sig.kind == Kind.UNDETERMINED:
        return None
    if sig.kind == Kind.NONE or item_kind == Kind.NONE:
        both_none = sig.kind == item_kind == Kind.NONE
        return Reach.ANSWER if both_none and linked else None
    if sig.kind == Kind.HIDDEN:
        # K4: each hidden recipient's own one-person item may be informed, nothing joins.
        return Reach.INFORM if len(item_audience) == 1 and item_audience <= sig.hidden else None
    return _parties_reach(sig, item_audience)


def equal_audiences(kind_a: Kind, audience_a: frozenset[str], kind_b: Kind,
                    audience_b: frozenset[str], linked: bool) -> bool:
    """W7/K5: the same named parties, or two ``none`` items with a positive link.  The absence
    of participants is never equality; undetermined and hidden items never merge."""
    if kind_a != kind_b or kind_a in _NEVER_JOIN:
        return False
    if kind_a == Kind.NONE:
        return linked
    return audience_a == audience_b
