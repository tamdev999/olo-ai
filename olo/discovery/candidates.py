"""olo/discovery/candidates.py — candidate gathering by hard keys only, in separate shared and
participant-private contexts (specification §6, Candidate gathering; Fable's M1–M3, M7, M8,
K1–K4, E2, E3).

For one canonical signal, code retrieves what §6 names — the signal's authored text and
sender; each counterparty's facts as code can state them (name, organisation, first and last
interaction dates, owner facts scoped to them, verbatim); work items open, finished within a
configurable window (30 days) or in the same thread; open commitments; earlier messages in the
same thread; provider records linked by ID; the business profile; time facts in words — and
places each piece only in a context every reader of it may see.  Nothing reads wording.

* **Candidates.**  An item is a candidate only through a participant in common (a member of
  both audiences), or — between items and signals with no outside party — a positive link: a
  provider thread in the same mailbox or a linked provider record (K2).  Sharing a thread
  alone never makes one.  Undetermined and hidden items are never candidates (K3); an
  undetermined signal has none.  ``olo.discovery.audience.reach`` decides; an item it refuses
  is not gathered.
* **Shared context (M2).**  Serves the signal's audience: what every member may see.  It holds
  the candidates every member may read (E2: the item's audience includes them all), thread
  messages every member was visibly on, the business's facts, and — only when the signal has
  one outside party in all — that party's own facts.  A Bcc recipient, several parties or an
  unsettled address restrict it to shared facts, with no stated cause.  A Calendar event
  names no attendee to another (M8).
* **Participant contexts (M2, K4).**  For each outside party, Bcc recipients included, with
  candidates not every member may read: the signal as that party may see it, their own facts,
  thread and candidates.  No two parties' private material is ever in one context.
* **Gaps (A12, A17).**  A party whose record has a gap — a message involving them that could not
  be read — has a participant context of their own, whether or not it has candidates, and
  only their pass is told (olo.waits.gaps).  The shared context, and everyone else's, is the
  same with a gap as without one.
* **Blocked candidates (E3).**  An expanded item not yet restated is never shown, but stays in
  the gathering (``blocked``) and in its ``snapshot``: the signal waits rather than being
  judged without it, so its temporary unavailability cannot open duplicate work.
* **Reconsideration (W6).**  The item that already answers the signal is not its own candidate:
  it keeps the signal whatever the passes say (``answering``).
* **Provider records (P1–P5).**  A record is read only through the provider-record layer
  (olo.ledger): its current state (``held_state``), never a version row, and — for a record
  with no counterparty — the parties of its newest revision (``newest_revision``).  A record
  held by a counterparty is stated only in that counterparty's own one-party context.  A
  record with none is stated in a context only when everyone it serves is an outside party on
  the newest revision (for a signal with no outside party: when that revision has none
  either); never for an undetermined or hidden signal.  The line gives the record's type, an
  opaque reference, its status and current time, nothing else.  An omitted record is simply
  absent; a record still links signals and items (K2) without being shown.
* **Commitments (C8, C19.3).**  A party's open commitments are stated in their own one-party
  context only.  While that party owes a replay, every commitment of theirs is unsettled: none
  is stated, and the signal still counts as having open work (M7), which is all triage learns.
* **Merged items (W7).**  An item's signals are those of its whole merge tree.
* **Scope (W5, M1, A16).**  A gathering's ``scope`` is everything its requests are restricted
  to: the signal's audience, every candidate and its version, the blocked ones, whether there is
  open work (M7), and the whole of what each view — the shared one, each participant's, and
  selection's — is shown, as it reads apart from the hour: the signal and each earlier thread
  message as now read, with the evidence each is read from, the business's and the
  counterparty's facts, candidates, records, open commitments and gap facts.  A judgement is
  written only while the scope gathered then is still the scope, and an answer is used again
  only for the same scope.  Selection is shown the view gathered with the passes (``chooser``).
"""
from __future__ import annotations

import dataclasses
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Optional

from olo.canonical import Basis
from olo.discovery.audience import (
    BUSINESS,
    UNKNOWN_AUTHOR,
    Kind,
    SignalAudience,
    reach,
    signal_audience,
)
from olo.discovery.items import ItemVersion, blocked, current, merged_tree
from olo.purges import (
    Shown,
    commitment_as_read,
    item_as_read,
    signals_shown,
    statement_of,
    wording_of,
)

__all__ = [
    "BusinessFacts",
    "CandidateView",
    "Context",
    "CounterpartyFacts",
    "GatherConfig",
    "Gathering",
    "Judged",
    "SignalView",
    "business_zone",
    "gather",
    "items_linked",
    "linked",
    "linked_records",
    "selection_view",
    "shared_signals",
    "view_context",
    "with_candidates",
    "words",
    "writer_context",
]

_CONTACT = "contact:"
_ADDRESS = "address:"


@dataclass(frozen=True)
class GatherConfig:
    #: Finished items stay candidates this long (specification §6: 30 days by default).
    finished_window_days: int = 30


@dataclass(frozen=True)
class SignalView:
    """A message or event as one view may see it."""
    handle: str
    sent: str
    author: str
    recipients: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class CandidateView:
    item_id: str
    version: int
    status: str
    statement: str
    opened: str
    finished: str


@dataclass(frozen=True)
class CounterpartyFacts:
    name: str
    organisation: str
    first_interaction: str
    last_interaction: str
    owner_facts: tuple[str, ...]
    open_commitments: tuple[str, ...]
    provider_records: tuple[str, ...]


@dataclass(frozen=True)
class BusinessFacts:
    name: str
    owner_facts: tuple[str, ...]


@dataclass(frozen=True)
class Context:
    """Everything one model request may see.  It names no one it does not show."""
    now: str
    signal: SignalView
    thread: tuple[SignalView, ...]
    business: BusinessFacts
    counterparty: Optional[CounterpartyFacts]
    candidates: tuple[CandidateView, ...]
    #: Linked provider records with no counterparty that everyone served may see (P1–P4).
    records: tuple[str, ...] = ()


@dataclass(frozen=True)
class Judged:
    """The signal a gathering is judged for, and its evidence (olo.canonical.Basis)."""
    source: str
    canonical: str
    basis: Basis
    #: The latest purge recorded before anything was gathered (olo.purges).
    purge: int = 0


@dataclass(frozen=True)
class Gathering:
    audience: SignalAudience
    shared: Context
    #: Outside party → their own context (only those with candidates not everyone may read, or
    #: with a gap in their record).
    private: dict[str, Context] = field(default_factory=dict)
    #: Every candidate (item, version), shown or blocked: W5 validates against it.
    snapshot: frozenset[tuple[str, int]] = frozenset()
    blocked: tuple[str, ...] = ()
    #: M7: some participant has unfinished work or an open commitment.
    open_work: bool = False
    #: Outside party → the gaps in their own record (A12): told to their pass alone (A17).
    gaps: dict[str, tuple] = field(default_factory=dict)
    #: What each view is shown, by view: ``shared``, ``selection`` (when there are
    #: candidates) and each participant's.
    shown: tuple[tuple[str, tuple], ...] = ()
    #: Selection's view, its candidates still to be added (``with_candidates``): None when the
    #: signal has no candidate.
    chooser: Optional[Context] = None
    #: The versions of the open commitments each view states, by view.  A context names none.
    commitments: tuple[tuple[str, tuple[tuple[str, int], ...]], ...] = ()
    #: What a due signal's words were made from (A44); empty for any other signal.
    clock: dict = field(default_factory=dict)
    #: Set by discovery when it judges (olo.discovery.passes.discover).
    judged: Optional[Judged] = None

    @property
    def has_candidates(self) -> bool:
        """Some pass has an item to match."""
        return bool(self.shared.candidates) or any(c.candidates for c in self.private.values())

    @property
    def scope(self) -> tuple:
        """W5, M1: everything the judgement's requests are restricted to."""
        return (self.audience, self.snapshot, self.blocked, self.shown, self.open_work,
                self.commitments, tuple(sorted(self.clock.items())))

    def shown_to(self, conn: sqlite3.Connection, view: str,
                 selected: frozenset[tuple[str, int]] = frozenset()) -> Shown:
        """The messages and derived texts one view's request shows (A29, A34).  *selected*: the
        items selection was asked about, which its view does not hold yet."""
        context = {"shared": self.shared, "selection": self.chooser, **self.private}[view]
        return Shown(
            signals_shown(v.handle for v in (context.signal, *context.thread)),
            frozenset(t for item in {*selected, *((c.item_id, c.version)
                                                  for c in context.candidates)}
                      for t in statement_of(conn, *item))
            | frozenset(t for cid, version in dict(self.commitments)[view]
                        for t in wording_of(conn, cid, version)))


# ── Time in words ────────────────────────────────────────────────────────────

def business_zone(conn: sqlite3.Connection):
    """The time zone the owner stated (UTC until a profile states one)."""
    from zoneinfo import ZoneInfo

    from olo.memory.vault import current_profile
    try:
        profile = current_profile(conn)
    except sqlite3.OperationalError:
        profile = None
    return ZoneInfo(profile.time_zone) if profile else UTC


def _instant(value: str) -> Optional[datetime]:
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def words(conn: sqlite3.Connection, value: Optional[str], now: Optional[str] = None) -> str:
    """An instant stated in words in the business's time zone, with its distance from *now*."""
    moment = _instant(value) if value else None
    if moment is None:
        return ""
    zone = business_zone(conn)
    local = moment.astimezone(zone)
    text = f"{local:%A} {local.day} {local:%B %Y} at {local:%H:%M} ({zone})"
    return text + _distance(local.date(), zone, now)


def _distance(day, zone, now: Optional[str]) -> str:
    """How many of the business's calendar days *day* is from *now* (NB3: calendar dates in
    the business's time zone, never elapsed hours)."""
    ref = _instant(now) if now else None
    if ref is None:
        return ""
    days = (ref.astimezone(zone).date() - day).days
    return {0: ", today"}.get(days, f", {abs(days)} day{'s' if abs(days) != 1 else ''}"
                                    f" {'ago' if days > 0 else 'ahead'}")


def _day_words(conn: sqlite3.Connection, value: Optional[str], now: str) -> str:
    """A calendar date (an all-day slot) in words, with its distance from *now*."""
    from datetime import date
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return ""
    return f"{day:%A} {day.day} {day:%B %Y}" + _distance(day, business_zone(conn), now)


# ── The signal and its thread, as a view sees them ───────────────────────────

def _representation(conn: sqlite3.Connection, source: str, canonical: str
                    ) -> Optional[tuple[str, str, dict, str]]:
    """``(record, kind, payload, message time)``, the payload without what a purge withholds."""
    from olo.canonical import representation
    from olo.purges import as_read
    rep = representation(conn, source, canonical)
    if rep is None:
        return None
    record, kind, stored, occurred = conn.execute(
        "SELECT external_id, kind, payload, occurred_at FROM signals WHERE source=? AND"
        " external_id=?", (source, rep[1])).fetchone()
    payload = json.loads(stored) if isinstance(stored, str) else dict(stored or {})
    return record, kind, as_read(conn, source, record, kind, None, payload)[1], occurred


def _viewer(view: frozenset[str]) -> str:
    """The contact a one-party view may see as (their own Bcc entries); '' otherwise."""
    only = next(iter(view)) if len(view) == 1 else ""
    return only[len(_CONTACT):] if only.startswith(_CONTACT) else ""


def _entries(value: object) -> list[str]:
    out = []
    for a in value if isinstance(value, list) else []:
        if isinstance(a, dict) and (a.get("email") or "").strip():
            name = (a.get("name") or a.get("display_name") or "").strip()
            email = a["email"].strip().lower()
            out.append(f"{name} <{email}>" if name else email)
    return out


def _people(kind: str, payload: dict) -> tuple[str, tuple[str, ...]]:
    from olo.participants import CALENDAR_KINDS
    if kind in CALENDAR_KINDS:
        organiser = (payload.get("organizer_email") or "").strip().lower()
        return organiser, tuple(_entries(payload.get("attendees")))
    hdr = payload.get("headers") or {}
    author = _entries(payload.get("from") or hdr.get("from"))
    seen = [e for role in ("to", "cc", "bcc") for e in _entries(payload.get(role) or hdr.get(role))]
    return (author[0] if author else ""), tuple(dict.fromkeys(seen))


def _text(conn: sqlite3.Connection, source: str, record_id: str, kind: str,
          payload: dict) -> str:
    from olo.participants import CALENDAR_KINDS
    from olo.signal_content import load_prepared_signal
    if kind in CALENDAR_KINDS:
        return str(payload.get("summary") or payload.get("title") or "")
    prepared = load_prepared_signal(conn, source, record_id)
    return prepared.authored_text or prepared.full_text


def _signal_view(conn: sqlite3.Connection, source: str, canonical: str,
                 view: frozenset[str], now: str) -> Optional[SignalView]:
    """None: nothing is stored, or it is a due signal whose words are held (olo.clock)."""
    from olo import clock
    from olo.participants import participant_view
    row = _representation(conn, source, canonical)
    if row is None or clock.silenced(conn, source, canonical):
        return None
    due = clock.concerns(conn, source, canonical)
    if due is not None:
        return SignalView(f"sig:{source}:{canonical}", words(conn, row[3], now), "", (),
                          clock.says(conn, due, now))
    payload = row[2]
    seen = participant_view(conn, _viewer(view), {
        "record": {"source": source, "external_id": row[0], "kind": row[1],
                   "payload": payload}})["record"]["payload"]
    author, recipients = _people(row[1], seen)
    return SignalView(f"sig:{source}:{canonical}", words(conn, row[3], now), author,
                      recipients, _text(conn, source, row[0], row[1], payload))


def thread_id(conn: sqlite3.Connection, source: str, canonical: str) -> str:
    """The provider's thread the signal is of; a due signal's, when it is of a thread's last
    message, is that message's (A48)."""
    from olo.clock import stands_for
    row = _representation(conn, *(stands_for(conn, source, canonical) or (source, canonical)))
    if row is None:
        return ""
    return str(row[2].get("thread_id") or "")


def _thread(conn: sqlite3.Connection, source: str, canonical: str) -> list[str]:
    """Earlier canonical signals of the same provider thread in the same mailbox."""
    from olo.canonical import canonical_id
    thread = thread_id(conn, source, canonical)
    if not thread:
        return []
    mine = _representation(conn, source, canonical)
    out: dict[str, None] = {}
    for ext, kind in conn.execute(
            "SELECT external_id, kind FROM signals WHERE source=? AND"
            " json_extract(payload, '$.thread_id')=? AND occurred_at < ? ORDER BY occurred_at",
            (source, thread, mine[3])):
        other = canonical_id(kind, ext)
        if other != canonical:
            out.setdefault(other, None)
    return list(out)


def _visible_to(conn: sqlite3.Connection, source: str, canonical: str,
                view: frozenset[str]) -> bool:
    """Every party the view serves was on this message: visibly, or — a one-party view — as
    the party's own Bcc entry.  A message still ambiguous is visible to no view."""
    other = signal_audience(conn, source, canonical)
    if other is None or other.kind == Kind.UNDETERMINED:
        return False
    if not view:
        return other.kind == Kind.NONE          # no outside party: the business's own
    return view <= (other.everyone if len(view) == 1 else other.members)


def _thread_views(conn: sqlite3.Connection, source: str, canonical: str,
                  view: frozenset[str], now: str) -> tuple[SignalView, ...]:
    return tuple(v for other in _thread(conn, source, canonical)
                 if _visible_to(conn, source, other, view)
                 and (v := _signal_view(conn, source, other, view, now)) is not None)


# ── Facts ────────────────────────────────────────────────────────────────────

def _business(conn: sqlite3.Connection) -> BusinessFacts:
    from olo.memory.vault import current_facts, current_profile
    try:
        profile = current_profile(conn)
        facts = tuple(f.statement for f in current_facts(conn)
                      if f.status == "stated" and not f.scope_contact_id)
    except sqlite3.OperationalError:
        return BusinessFacts("", ())
    return BusinessFacts(profile.name if profile else "", facts)


def linked_records(conn: sqlite3.Connection, source: str, canonical: str) -> frozenset[str]:
    """Provider records linked by ID to the signal: a record version citing one of its
    records, the record the provider-record stage recorded one of them on (a revision that
    changed nothing still names its record), or a meeting its invitation names by iCalendar
    UID."""
    from olo.canonical import records
    from olo.ledger import alias_target
    from olo.signal_content import load_prepared_signal
    found: set[str] = set()
    try:
        for row in records(conn, source, canonical).values():
            found |= {r[0] for r in conn.execute(
                "SELECT DISTINCT record_id FROM provider_record_versions WHERE notes=?",
                (f"sig:{source}:{row[0]}",))}
            found |= {r[0] for r in conn.execute(
                "SELECT r.id FROM signal_resolution sr JOIN provider_records r"
                " ON r.id = sr.commitment_id WHERE sr.source=? AND sr.signal_id=?",
                (source, row[0]))}
            for uid in load_prepared_signal(conn, source, row[0]).ical_uids:
                target = alias_target(conn, f"ical:{uid}")
                found |= {target} if target else set()
    except sqlite3.OperationalError:
        return frozenset()
    return frozenset(found)


def _interactions(conn: sqlite3.Connection, contact_id: str) -> tuple[Optional[str], ...]:
    from olo.clock import KIND
    return conn.execute(
        "SELECT MIN(s.occurred_at), MAX(s.occurred_at) FROM signal_participants p JOIN signals s"
        " ON s.source = p.source AND s.external_id = p.signal_id WHERE p.contact_id=?"
        " AND s.kind<>?", (contact_id, KIND)).fetchone()


def _when(conn: sqlite3.Connection, start: Optional[str], day: Optional[str], now: str) -> str:
    return words(conn, start, now) if start else _day_words(conn, day, now)


def _record_line(conn: sqlite3.Connection, record_id: str, now: str) -> str:
    """P4: the record's type, an opaque reference, its status and its current time — from
    its current holder's current state (olo.ledger.held_state), or nothing ('').  Never a
    person, a title, a provider key, a time it held before or its history."""
    from olo.ledger import STATUS_AWAITING_RESPONSE, STATUS_CANCELLED, held_state
    state = held_state(conn, record_id)
    if state is None:
        return ""
    if state["status"] == STATUS_CANCELLED:
        said = "cancelled"
    elif state["status"] == STATUS_AWAITING_RESPONSE:
        when = _when(conn, state["slot_start"], state["slot_date"], now)
        said = f"awaiting the business's response, at {when}" if when else ""
    else:
        when = _when(conn, state["scheduled_start"], state["scheduled_date"], now)
        said = f"scheduled for {when}" if when else ""
    return f"{state['record_type']} {record_id}: {said}" if said else ""


def _revision_parties(conn: sqlite3.Connection, record_id: str
                      ) -> Optional[tuple[Kind, frozenset[str]]]:
    """P2: the kind and outside parties of the newest revision of the record's provider
    object (olo.ledger.newest_revision), or None — withheld — when that revision is missing,
    unreadable, not yet processed, refused by the ledger, ambiguous, or its identity pending
    or failed."""
    from olo.canonical import canonical_of
    from olo.ledger import newest_revision
    found = newest_revision(conn, record_id)
    if found.status != "found":
        return None
    canonical = canonical_of(conn, found.source, found.signal_id)
    sig = signal_audience(conn, found.source, canonical) if canonical else None
    if sig is None or sig.kind not in (Kind.PARTIES, Kind.NONE):
        return None
    return sig.kind, sig.everyone


def _shown_records(conn: sqlite3.Connection, sig: SignalAudience, view: frozenset[str],
                   records: frozenset[str], now: str) -> tuple[str, ...]:
    """P1: the linked records with no counterparty this context may state."""
    from olo.ledger import counterparty
    if sig.kind not in (Kind.PARTIES, Kind.NONE):
        return ()
    out = []
    for record_id in sorted(records):
        if counterparty(conn, record_id):
            continue                          # stated in its holder's own context only
        parties = _revision_parties(conn, record_id)
        if parties is None:
            continue
        kind, members = parties
        allowed = (kind == Kind.NONE) if sig.kind == Kind.NONE else (
            kind == Kind.PARTIES and bool(view) and view <= members)
        if allowed and (line := _record_line(conn, record_id, now)):
            out.append(line)
    return tuple(out)


def _commitment_lines(conn: sqlite3.Connection, contact_id: str, now: str) -> tuple[str, ...]:
    """The counterparty's open commitments as their context states them; () while unsettled.
    One due before its source was activated is shown as that: it never fires (A6)."""
    from olo.memory.business_commitments import overdue_at_activation
    found = _open_commitments(conn, contact_id) or []
    overdue = overdue_at_activation(conn, contact_id) if found else frozenset()

    def due(c) -> str:
        if not c.due_at:
            return ""
        mark = "; due before activation" if c.commitment_id in overdue else ""
        return f" (due {words(conn, c.due_at, now)}{mark})"
    return tuple(f"{commitment_as_read(conn, c).promise}{due(c)}" for c in found)


def _stated(conn: sqlite3.Connection, view: frozenset[str]) -> tuple[tuple[str, int], ...]:
    """The commitment versions ``_commitment_lines`` states in this view's context."""
    viewer = _viewer(view)
    if not viewer:
        return ()
    try:
        found = _open_commitments(conn, viewer) or []
    except sqlite3.OperationalError:
        return ()
    return tuple((c.commitment_id, c.version) for c in found)


def _held_lines(conn: sqlite3.Connection, contact_id: str, records: frozenset[str],
                now: str) -> tuple[str, ...]:
    """The linked provider records held by this counterparty."""
    from olo.ledger import counterparty
    return tuple(line for r in sorted(records) if counterparty(conn, r) == contact_id
                 and (line := _record_line(conn, r, now)))


def _open_commitments(conn: sqlite3.Connection, contact_id: str) -> Optional[list]:
    """The counterparty's open commitments; None while they are unsettled (C19.3, C20.2)."""
    from olo.memory.business_commitments import commitments_of, unsettled_counterparties
    if contact_id in unsettled_counterparties(conn, contact_id):
        return None
    return [c for c in commitments_of(conn, contact_id) if c.status == "open"]


def _counterparty(conn: sqlite3.Connection, contact_id: str, records: frozenset[str],
                  now: str) -> Optional[CounterpartyFacts]:
    from olo.memory.vault import current_facts
    row = conn.execute("SELECT c.display_name, COALESCE(o.name, '') FROM contacts c LEFT JOIN"
                       " organizations o ON o.id = c.organization_id WHERE c.id=?",
                       (contact_id,)).fetchone()
    if row is None:
        return None
    first, last = _interactions(conn, contact_id)
    try:
        facts = tuple(f.statement for f in current_facts(conn)
                      if f.status == "stated" and f.scope_contact_id == contact_id)
        promises = _commitment_lines(conn, contact_id, now)
    except sqlite3.OperationalError:
        facts, promises = (), ()
    return CounterpartyFacts(row[0], row[1], words(conn, first, now), words(conn, last, now),
                             facts, promises, _held_lines(conn, contact_id, records, now))


def _open_work(conn: sqlite3.Connection, sig: SignalAudience, items: list[ItemVersion]) -> bool:
    """M7: some participant has unfinished work or an open commitment, or commitments that
    are unsettled (C19.3)."""
    if any(not (i.finished or i.merged) for i in items):
        return True
    for member in sorted(sig.everyone):
        if member.startswith(_CONTACT):
            try:
                found = _open_commitments(conn, member[len(_CONTACT):])
                if found is None or found:
                    return True
            except sqlite3.OperationalError:
                return False
    return False


# ── Candidate items ──────────────────────────────────────────────────────────

def _items_of(conn: sqlite3.Connection, member: str) -> set[str]:
    found = {r[0] for r in conn.execute(
        "SELECT DISTINCT item_id FROM work_item_audience WHERE member=?", (member,))}
    if member.startswith(_CONTACT):
        found |= {r[0] for r in conn.execute(
            "SELECT item_id FROM work_item_identified WHERE contact_id=?",
            (member[len(_CONTACT):],))}
    return found


def _item_signals(conn: sqlite3.Connection, item_id: str) -> list[tuple[str, str]]:
    """Every signal attached to the item or to an item merged into it, first recorded first."""
    tree = merged_tree(conn, item_id)
    marks = ",".join("?" * len(tree))
    return [(r[0], r[1]) for r in conn.execute(
        "SELECT source, canonical_id FROM work_item_signals WHERE item_id IN"
        f" ({marks}) GROUP BY source, canonical_id ORDER BY MIN(recorded_at), source,"
        " canonical_id", tree)]


def linked(conn: sqlite3.Connection, source: str, canonical: str, item_id: str) -> bool:
    """K2: the signal and the item share a provider thread in one mailbox, or a linked
    provider record.  Sender, subject or the absence of participants is never a link."""
    thread = thread_id(conn, source, canonical)
    records = linked_records(conn, source, canonical)
    for src, other in _item_signals(conn, item_id):
        if src == source and thread and thread_id(conn, src, other) == thread:
            return True
        if records & linked_records(conn, src, other):
            return True
    return False


def items_linked(conn: sqlite3.Connection, a: str, b: str) -> bool:
    """K5: two items share a provider thread in one mailbox or a linked provider record."""
    return any(linked(conn, src, other, b) for src, other in _item_signals(conn, a))


def _none_items(conn: sqlite3.Connection, source: str, canonical: str) -> set[str]:
    rows = conn.execute(
        "SELECT DISTINCT v.item_id FROM work_item_versions v WHERE v.audience_kind=? AND"
        " v.version=(SELECT MAX(version) FROM work_item_versions WHERE item_id=v.item_id)",
        (Kind.NONE.value,))
    return {r[0] for r in rows if linked(conn, source, canonical, r[0])}


def _finished_at(conn: sqlite3.Connection, item: ItemVersion) -> Optional[str]:
    row = conn.execute(
        "SELECT MIN(written_at) FROM work_item_versions WHERE item_id=? AND version >"
        " COALESCE((SELECT MAX(version) FROM work_item_versions WHERE item_id=? AND status"
        " NOT IN ('done','dismissed')), 0)", (item.item_id, item.item_id)).fetchone()
    return row[0] if row else None


def _in_window(conn: sqlite3.Connection, item: ItemVersion, source: str, canonical: str,
               cfg: GatherConfig, now: str) -> bool:
    if not item.finished:
        return True
    ended, ref = _instant(_finished_at(conn, item) or ""), _instant(now)
    if ended and ref and ref - ended <= timedelta(days=cfg.finished_window_days):
        return True
    thread = thread_id(conn, source, canonical)
    return bool(thread) and any(src == source and thread_id(conn, src, other) == thread
                                for src, other in _item_signals(conn, item.item_id))


def _audience_of(conn: sqlite3.Connection, item: ItemVersion) -> frozenset[str]:
    from olo.discovery.items import _as_identified, _identified
    return _as_identified(item.audience, _identified(conn, item.item_id))


def _candidates(conn: sqlite3.Connection, source: str, canonical: str, sig: SignalAudience,
                cfg: GatherConfig, now: str, answering: Optional[str]) -> list[ItemVersion]:
    """Every item the signal may reach (``reach``) through a participant in common or a
    positive link, in the window: current versions, merged items and the item already
    answering the signal excluded."""
    if sig.kind == Kind.UNDETERMINED:
        return []
    ids: set[str] = set()
    for member in sig.everyone:
        ids |= _items_of(conn, member)
    if sig.kind == Kind.NONE:
        ids |= _none_items(conn, source, canonical)
    ids.discard(answering)
    out = []
    for item_id in sorted(ids):
        item = current(conn, item_id)
        if item.merged or not _in_window(conn, item, source, canonical, cfg, now):
            continue
        link = item.kind == Kind.NONE and linked(conn, source, canonical, item_id)
        if reach(sig, item.kind, _audience_of(conn, item), link) is not None:
            out.append(item)
    return out


def _view(conn: sqlite3.Connection, item: ItemVersion, now: str) -> CandidateView:
    item = item_as_read(conn, item)
    return CandidateView(item.item_id, item.version, item.status, item.statement or "",
                         words(conn, item.opened_at, now),
                         words(conn, _finished_at(conn, item), now) if item.finished else "")


def _shared_view(sig: SignalAudience) -> frozenset[str]:
    """Whom the shared pass serves: the audience; an undetermined or hidden signal serves no
    one (no party-scoped context at all)."""
    if sig.kind in (Kind.UNDETERMINED, Kind.HIDDEN):
        return frozenset()
    return sig.everyone if sig.single else sig.members


def selection_view(sig: SignalAudience) -> frozenset[str]:
    """S1/S3: whom a selection request serves — the author's view; the shared view for a
    business or authorless message."""
    if sig.author in (BUSINESS, UNKNOWN_AUTHOR) or sig.single:
        return sig.everyone if sig.single else sig.members
    return frozenset({sig.author})


def _readable_by(conn: sqlite3.Connection, sig: SignalAudience, item: ItemVersion,
                 view: frozenset[str]) -> bool:
    if item.kind == Kind.NONE:
        return sig.kind == Kind.NONE
    return bool(view) and view <= _audience_of(conn, item)


def _owner(sig: SignalAudience, audience: frozenset[str]) -> str:
    """The one participant pass a non-shared candidate is judged in: the author's when the
    author is in its audience, else the first party of the signal in it."""
    if sig.author in audience and sig.author in sig.everyone:
        return sig.author
    return min(audience & sig.everyone)


def _context(conn: sqlite3.Connection, source: str, canonical: str, sig: SignalAudience,
             view: frozenset[str], items: list[ItemVersion], records: frozenset[str],
             now: str, calendar: bool, facts: bool) -> Context:
    signal = _signal_view(conn, source, canonical, view, now)
    if calendar and len(view) != 1:
        signal = SignalView(signal.handle, signal.sent, signal.author, (), signal.text)
    viewer = _viewer(view)
    return Context(
        words(conn, now), signal, _thread_views(conn, source, canonical, view, now),
        _business(conn),
        _counterparty(conn, viewer, records, now) if facts and viewer else None,
        tuple(_view(conn, i, now) for i in items),
        _shown_records(conn, sig, view, records, now))


def _read_from(conn: sqlite3.Connection, source: str, handle: str) -> tuple:
    """The evidence a thread message is read from now (olo.canonical.basis): its representation,
    record and content digest, participants and identity."""
    from olo.canonical import Basis, basis
    found = basis(conn, source, handle.split(":", 2)[2])
    return dataclasses.astuple(found) if isinstance(found, Basis) else (repr(found),)


def _restriction(conn: sqlite3.Connection, source: str, canonical: str, sig: SignalAudience,
                 view: frozenset[str], items: list[ItemVersion], records: frozenset[str],
                 calendar: bool, facts: bool) -> tuple:
    """Everything one view is shown (W5, A16): the same context rendered with no distance from
    now — so the same facts are the same at any hour — and the evidence each thread message is
    read from, so a message read anew is a new basis even where it reads the same."""
    seen = _context(conn, source, canonical, sig, view, items, records, "", calendar, facts)
    return (dataclasses.astuple(seen),
            tuple(_read_from(conn, source, v.handle) for v in seen.thread))


def _gaps(conn: sqlite3.Connection, sig: SignalAudience) -> dict[str, tuple]:
    """A12, A17: the gaps in each party's own record, for that party's pass alone.  A signal
    whose audience is undetermined has no party's pass."""
    from olo.waits.gaps import gaps_of
    if sig.kind not in (Kind.PARTIES, Kind.HIDDEN):
        return {}
    return {m: found for m in sorted(sig.everyone) if (found := gaps_of(conn, m))}


def gather(conn: sqlite3.Connection, source: str, canonical: str, now: str,
           cfg: GatherConfig = GatherConfig(),
           answering: Optional[str] = None) -> Optional[Gathering]:
    """The shared and participant contexts of one canonical signal (None: its identity is
    pending or failed, or it is a due signal held by its counterparty, so it receives no
    decision: olo.clock.held).  *answering*: the item already answering it, which
    is not its candidate."""
    from olo.clock import basis as due_basis
    from olo.clock import held as due_held
    from olo.participants import CALENDAR_KINDS
    sig = signal_audience(conn, source, canonical)
    if sig is None or due_held(conn, source, canonical):
        return None
    found = _candidates(conn, source, canonical, sig, cfg, now, answering)
    held = [i for i in found if blocked(i)]
    shown = [i for i in found if not blocked(i)]
    view = _shared_view(sig)
    shared = [i for i in shown if _readable_by(conn, sig, i, view)]
    mine: dict[str, list[ItemVersion]] = {}
    for item in shown:
        if item not in shared:
            mine.setdefault(_owner(sig, _audience_of(conn, item)), []).append(item)
    gaps = _gaps(conn, sig)
    for member in gaps:
        mine.setdefault(member, [])
    row = _representation(conn, source, canonical)
    calendar = row is not None and row[1] in CALENDAR_KINDS
    records = linked_records(conn, source, canonical)
    common = _context(conn, source, canonical, sig, view, shared, records, now, calendar,
                      facts=sig.single)
    private = {m: _context(conn, source, canonical, sig, frozenset({m}), items, records, now,
                           calendar, facts=True) for m, items in sorted(mine.items())}
    shown = [("shared", _restriction(conn, source, canonical, sig, view, shared, records,
                                     calendar, facts=sig.single))]
    chooser = None
    if found:
        who = selection_view(sig)
        chooser = _context(conn, source, canonical, sig, who, [], records, now, calendar,
                           facts=len(who) == 1)
        shown.append(("selection", _restriction(conn, source, canonical, sig, who, [], records,
                                                calendar, facts=len(who) == 1)))
    shown += [(m, (*_restriction(conn, source, canonical, sig, frozenset({m}), mine[m],
                                 records, calendar, facts=True),
                   tuple((g.ref, g.words, g.at) for g in gaps.get(m, ()))))
              for m in private]
    return Gathering(
        audience=sig,
        shared=common,
        private=private,
        snapshot=frozenset((i.item_id, i.version) for i in found),
        blocked=tuple(i.item_id for i in held),
        open_work=_open_work(conn, sig, found),
        gaps=gaps,
        shown=tuple(shown),
        chooser=chooser,
        clock=due_basis(conn, source, canonical),
        commitments=(("shared", _stated(conn, view) if sig.single else ()),
                     ("selection", _stated(conn, selection_view(sig))
                      if found and len(selection_view(sig)) == 1 else ()),
                     *((m, _stated(conn, frozenset({m}))) for m in private)))


def with_candidates(conn: sqlite3.Connection, context: Context, items: list[ItemVersion],
                    now: str) -> Context:
    """*context* showing *items*: selection's request, from the view gathered with the passes
    (the caller has checked that the view may read each: S1's selection in the author's
    view)."""
    return dataclasses.replace(context, candidates=tuple(_view(conn, i, now) for i in items))


def view_context(conn: sqlite3.Connection, source: str, canonical: str, view: frozenset[str],
                 items: list[ItemVersion], now: str) -> Context:
    """The context of one view of the signal showing *items* (the caller has checked that the
    view may read each: S1's selection in the author's view)."""
    from olo.participants import CALENDAR_KINDS
    row = _representation(conn, source, canonical)
    return _context(conn, source, canonical, signal_audience(conn, source, canonical), view,
                    items, linked_records(conn, source, canonical), now,
                    row is not None and row[1] in CALENDAR_KINDS, facts=len(view) == 1)


def writer_context(conn: sqlite3.Connection, source: str, canonical: str, view: frozenset[str],
                   now: str) -> Context:
    """The commitment writer's context of one view (C4): the message and its thread as that view
    sees them and the business's facts; no counterparty facts, work items or records."""
    return _context(conn, source, canonical, signal_audience(conn, source, canonical), view, [],
                    frozenset(), now, False, facts=False)


def shared_signals(conn: sqlite3.Connection, item_id: str, now: str) -> tuple[SignalView, ...]:
    """The item's signals — its merge tree's included — its whole current audience may see, as
    that audience sees them (M5, E4, T4): what a restated statement and preparation are given.  The rest stay recorded,
    withheld.  Never the item's earlier statements, reasons or proposals."""
    item = current(conn, item_id)
    audience = _audience_of(conn, item)
    out = []
    for src, other in _item_signals(conn, item_id):
        if _visible_to(conn, src, other, audience):
            seen = _signal_view(conn, src, other, audience, now)
            if seen is not None:
                out.append(seen)
    return tuple(out)
