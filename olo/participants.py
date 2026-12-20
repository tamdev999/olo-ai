"""olo/participants.py — a signal has participants, not one counterparty (decision A).

Specification §6 (Participants, Ambiguous identity, Calendar attendees) and §5 (amendment A3),
with Fable's X2 rulings.  Every outside address on a signal is resolved on its own by the
exact-identifier rule; the signal appears in each participant's timeline and counterparty memory;
nothing else about one participant reaches another; a Bcc recipient is never shown to others.

Recorded dispositions
---------------------
``signal_addresses`` (olo.store) holds every address a signal names, once per header it appears
in, with its disposition: ``own`` (the business's), ``participant`` (settled to ``contact_id``),
``contested`` (claimed by more than one contact or in recorded dispute; an operator's decision on
it for this signal is ``decided_contact_id``) or ``unknown`` (no contact; never dropped).
``settle`` decides them inside the caller's write transaction, so a signal's new contacts, its
dispositions and its participant set are written together or not at all:

* own and participant dispositions are permanent: settling again changes only unknown and
  contested ones, so the participant set only grows;
* the business's own identifiers are own; an operator's decision on an address makes it that
  contact's on this signal (and no other address); a contested address found at a signal's
  first settlement makes it ambiguous as a whole (no participants, no contact created); once a
  signal is settled it is never made ambiguous — an address contested since stays unknown,
  settled to no claimant, and is settled under the date rule when the dispute closes;
* an active identifier of one contact settles to that contact, unless another contact has ever
  held it and the signal is dated before the holder acquired it; a dispute resolved in the
  holder's favour settles the signals that were ambiguous because of it;
* an unknown address creates a contact only on sound evidence, and only if no contact has ever
  held it: a recipient of mail the business sent; the sender of mail it received; a co-recipient
  of received mail whose recipients include one of the business's own identifiers; and, of an
  event the business is on, its organiser and attendees (none of an event it is not on).
  Automated senders never get one.

``signal_participants`` holds the resulting set (contact → its most visible role), which every
reader of a signal's membership uses; ``signal_resolution.contact_id`` keeps the sole participant
(None when there are several).  ``participants_rule`` is 1 once a row is settled under this rule;
a row settled before it (NULL) reads as its single resolved contact until olo.runner migrates it.

What each participant sees
--------------------------
Decided by the signal's recorded dispositions, never by who holds an address now
(``participant_view``, ``rendered_content``): the To and Cc recipients every recipient sees; of
the Bcc, only the entries settled to the viewer; of a calendar event, the organiser, the business
and the viewer's own entries — other attendees are always removed, and with no participant no
outside attendee is shown.  Exact reads and projected documents use this one rendering; the
privileged reader (worker, operator) still opens the complete original, which is never changed.
Counterparty memory: a signal with one participant is projected as ``sig:<source>:<id>``; with
several, once per participant as ``sigfor:<contact id>:sig:<source>:<id>``, tagged and scoped to
that participant alone and naming only it (``email_context``).  A representation the participant
set no longer matches is superseded (``superseded_document``) and retired; scoped recall admits
only the current, confirmed rendering (olo.memory.recall).
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Optional

__all__ = [
    "PARTICIPANT_KINDS",
    "Address",
    "MessageSettlement",
    "Settlement",
    "addresses",
    "affected_addresses",
    "attributed_by_history",
    "claims",
    "contested",
    "contested_addresses",
    "decide_address",
    "document_id",
    "document_owners",
    "email_context",
    "first_contested",
    "is_claimant",
    "is_participant",
    "known_participants",
    "message_records",
    "names_outside_party",
    "number_decision",
    "outside_addresses",
    "outside_parties",
    "owner_of_document",
    "participant_view",
    "participants_of",
    "provider_counterparty",
    "record_participants",
    "rendered_content",
    "settle",
    "settle_message",
    "strongest",
    "superseded_document",
]

#: Email and calendar kinds: their participants are read from addresses.  Every other kind keeps
#: its single-customer lookup (olo.adapters.contacts.resolve_signal_identity).
EMAIL_KINDS = frozenset({"email.received", "email.sent", "email.content"})
CALENDAR_KINDS = frozenset({"calendar.event.created", "calendar.event.changed",
                            "calendar.event.cancelled", "calendar.event.updated"})
PARTICIPANT_KINDS = EMAIL_KINDS | CALENDAR_KINDS
#: Roles from the most visible to the least: a contact named in several takes the first.
ROLES = ("from", "to", "cc", "bcc", "organizer", "attendee", "counterparty")
RULE = 1
#: The document of one participant's copy of a signal with several (see module).
_COPY = "sigfor:"
_RECIPIENTS = ("to", "cc", "bcc")


@dataclass(frozen=True)
class Address:
    role: str
    email: str
    name: str


def _parsed(value: object) -> list[tuple[str, str]]:
    out = []
    for addr in value if isinstance(value, list) else []:
        if isinstance(addr, dict):
            email = (addr.get("email") or "").strip().lower()
            if email and "@" in email:
                out.append((email, (addr.get("name") or addr.get("display_name")
                                    or addr.get("displayName") or "").strip()))
    return out


def _email_headers(payload: dict) -> list[tuple[str, object]]:
    hdr = payload.get("headers") or {}
    return [(role, payload.get(role) or hdr.get(role)) for role in ("from", *_RECIPIENTS)]


def _calendar_headers(payload: dict) -> list[tuple[str, object]]:
    organiser = [{"email": payload.get("organizer_email") or "",
                  "name": payload.get("organizer_display_name") or ""}]
    return [("organizer", organiser), ("attendee", payload.get("attendees") or [])]


def addresses(kind: str, payload: dict) -> tuple[Address, ...]:
    """Every address the signal names, once per header it appears in (the business's own and
    automated senders included)."""
    if kind in EMAIL_KINDS:
        fields = _email_headers(payload)
    elif kind in CALENDAR_KINDS:
        fields = _calendar_headers(payload)
    else:
        return ()
    seen: dict[tuple[str, str], Address] = {}
    for role, value in fields:
        for email, name in _parsed(value):
            seen.setdefault((role, email), Address(role, email, name))
    return tuple(seen.values())


def _role_rank(role: str) -> int:
    return ROLES.index(role) if role in ROLES else len(ROLES)


def _sent(kind: str, payload: dict) -> bool:
    return kind == "email.sent" or (kind == "email.content" and payload.get("direction") == "sent")


def _own(kind: str, payload: dict, own_identifiers: Iterable[tuple[str, str]]) -> set[str]:
    """The business's own addresses on this signal: its known identifiers, the From of its sent
    mail, and the entries a calendar event marks as the calendar's own."""
    from olo.adapters.contacts import own_identifiers_of
    own = {v.strip().lower() for t, v in own_identifiers if t == "email"}
    own |= {v for t, v in own_identifiers_of(kind, payload) if t == "email"}
    if kind in CALENDAR_KINDS:
        if payload.get("organizer_self"):
            own.add((payload.get("organizer_email") or "").strip().lower())
        own |= {e for e, _ in _parsed([a for a in payload.get("attendees") or []
                                       if isinstance(a, dict) and a.get("self")])}
    return own


def outside_addresses(kind: str, payload: dict,
                      own_identifiers: Iterable[tuple[str, str]] = ()) -> tuple[Address, ...]:
    """The single-counterparty lookup's outside addresses, each once in its most visible role:
    every address but the business's own and automated senders, and of received mail its
    recipients only when one of the business's own identifiers is among them (read only:
    olo.adapters.contacts.resolve_signal_identity and the operator's candidates).  Settlement
    records every address (``settle``)."""
    from olo.adapters.contacts import is_automated_sender
    own = _own(kind, payload, own_identifiers)
    found = addresses(kind, payload)
    if kind in EMAIL_KINDS and not _sent(kind, payload) and not any(
            a.email in own for a in found if a.role in _RECIPIENTS):
        found = tuple(a for a in found if a.role == "from")
    best: dict[str, Address] = {}
    for a in found:
        if a.email in own or is_automated_sender(a.email):
            continue
        if a.email not in best or _role_rank(a.role) < _role_rank(best[a.email].role):
            best[a.email] = a
    return tuple(best.values())


def strongest(roles: dict[str, str], cid: str, role: str) -> None:
    """Record *cid* in *role* unless it already holds a more visible one."""
    if cid not in roles or _role_rank(role) < _role_rank(roles[cid]):
        roles[cid] = role


def known_participants(found: Iterable[Address],
                       identifier_map: dict[tuple[str, str], str]) -> dict[str, str]:
    """The contacts the rolodex index attributes *found* addresses to (contact id → role)."""
    roles: dict[str, str] = {}
    for a in found:
        cid = identifier_map.get(("email", a.email))
        if cid:
            strongest(roles, cid, a.role)
    return roles


# ── Who an address belongs to ────────────────────────────────────────────────

def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (name,)).fetchone() is not None


def contested(conn: sqlite3.Connection, emails: Iterable[str]) -> list[str]:
    """The *emails* in recorded dispute or claimed by more than one active contact."""
    out = []
    for email in emails:
        disputed = conn.execute(
            "SELECT 1 FROM identifier_conflicts WHERE identifier_type='email'"
            " AND identifier_value=? AND resolved_contact_id IS NULL LIMIT 1",
            (email,)).fetchone() if _has_table(conn, "identifier_conflicts") else None
        if disputed or len(_claimants(conn, email)) > 1:
            out.append(email)
    return sorted(out)


def _claimants(conn: sqlite3.Connection, email: str) -> set[str]:
    if not _has_table(conn, "contact_identifiers"):
        return set()
    return {r[0] for r in conn.execute(
        "SELECT contact_id FROM contact_identifiers WHERE identifier_type='email'"
        " AND identifier_value=? AND revoked_at IS NULL", (email,))}


def claims(conn: sqlite3.Connection, email: str) -> tuple[frozenset[str], frozenset[str]]:
    """``(contacts with an active claim to *email*, contacts in an open dispute over it)``: all
    that settling the address depends on."""
    disputed = conn.execute(
        "SELECT existing_contact_id, new_contact_id FROM identifier_conflicts WHERE"
        " identifier_type='email' AND identifier_value=? AND resolved_contact_id IS NULL",
        (email,)).fetchall() if _has_table(conn, "identifier_conflicts") else []
    return frozenset(_claimants(conn, email)), frozenset(c for pair in disputed for c in pair)


def _holder(conn: sqlite3.Connection, email: str) -> str:
    found = _claimants(conn, email)
    return next(iter(found)) if len(found) == 1 else ""


def _holders_ever(conn: sqlite3.Connection, email: str) -> set[str]:
    """Every contact that has ever held *email*, revoked or transferred included."""
    found = {r[0] for r in conn.execute(
        "SELECT contact_id FROM contact_identifiers WHERE identifier_type='email'"
        " AND identifier_value=?", (email,))} if _has_table(conn, "contact_identifiers") else set()
    if _has_table(conn, "identifier_ownership_history"):
        found |= {r[0] for r in conn.execute(
            "SELECT contact_id FROM identifier_ownership_history WHERE identifier_type='email'"
            " AND identifier_value=? AND event_type IN ('assigned','transferred_in')", (email,))}
    return found


def _instant(value: object) -> Optional[datetime]:
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _tenure_start(conn: sqlite3.Connection, holder: str, email: str) -> Optional[datetime]:
    """When *holder*'s current holding of *email* began (its first acquisition since any other
    contact's last event on it); None when that cannot be told, which settles nothing."""
    events = [(cid, ev, _instant(at)) for cid, ev, at in conn.execute(
        "SELECT contact_id, event_type, occurred_at FROM identifier_ownership_history"
        " WHERE identifier_type='email' AND identifier_value=?", (email,))] if _has_table(
        conn, "identifier_ownership_history") else []
    others = [at for cid, _, at in events if cid != holder and at is not None]
    since = max(others) if others else None
    starts = [at for cid, ev, at in events if cid == holder and at is not None
              and ev in ("assigned", "transferred_in") and (since is None or at >= since)]
    return min(starts) if starts else None


def _dispute_winner(conn: sqlite3.Connection, email: str) -> str:
    if not _has_table(conn, "identifier_conflicts"):
        return ""
    row = conn.execute(
        "SELECT resolved_contact_id FROM identifier_conflicts WHERE identifier_type='email'"
        " AND identifier_value=? AND resolved_contact_id IS NOT NULL"
        " ORDER BY resolved_at DESC, id DESC LIMIT 1", (email,)).fetchone()
    return row[0] if row else ""


def _settles_to(conn: sqlite3.Connection, holder: str, email: str, occurred_at: str,
                was_contested: bool) -> bool:
    """Whether a signal dated *occurred_at* carrying *email* settles to its holder (see module:
    the prior-holder date rule and the resolved-dispute exception)."""
    if was_contested and _dispute_winner(conn, email) == holder:
        return True
    if not (_holders_ever(conn, email) - {holder}):
        return True
    start, at = _tenure_start(conn, holder, email), _instant(occurred_at)
    return start is not None and at is not None and at >= start


def is_claimant(conn: sqlite3.Connection, contact_id: str, email: str) -> bool:
    """*contact_id* holds *email*, or claims it in an unresolved dispute."""
    if contact_id in _claimants(conn, email):
        return True
    return _has_table(conn, "identifier_conflicts") and conn.execute(
        "SELECT 1 FROM identifier_conflicts WHERE identifier_type='email' AND identifier_value=?"
        " AND resolved_contact_id IS NULL AND ? IN (existing_contact_id, new_contact_id)",
        (email, contact_id)).fetchone() is not None


# ── Settlement ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class _Row:
    role: str
    email: str
    name: str
    disposition: str
    contact_id: str = ""
    decided: str = ""
    decision_id: Optional[int] = None


@dataclass(frozen=True)
class Settlement:
    """A signal's dispositions once settled: ``participants`` (contact → role; none while any
    address is ``contested``) and the contacts created for it (email → contact id)."""
    participants: dict
    contested: tuple
    created: dict
    changed: bool


def _recorded(conn: sqlite3.Connection, source: str, signal_id: str) -> dict:
    return {(r[0], r[1]): _Row(r[0], r[1], r[2], r[3], r[4] or "", r[5] or "", r[6])
            for r in conn.execute(
                "SELECT role, email, name, disposition, contact_id, decided_contact_id,"
                " decision_id FROM signal_addresses WHERE source=? AND signal_id=?",
                (source, signal_id))}


def _decide(conn: sqlite3.Connection, a: Address, prior: Optional[_Row], own: set[str],
            occurred_at: str, settled_before: bool) -> _Row:
    """One address's disposition (see module).  *settled_before*: the signal's first settlement
    found no contested address, so an address contested since stays unsettled (unknown)."""
    if prior and prior.disposition in ("own", "participant"):
        return prior
    if a.email in own:
        return _Row(a.role, a.email, a.name, "own")
    if prior and prior.decided:
        return replace(prior, disposition="participant", contact_id=prior.decided)
    was = prior.disposition if prior else ""
    if contested(conn, [a.email]):
        return _Row(a.role, a.email, a.name,
                    "unknown" if settled_before and was != "contested" else "contested")
    holder = _holder(conn, a.email)
    if holder and _settles_to(conn, holder, a.email, occurred_at, was == "contested"):
        return _Row(a.role, a.email, a.name, "participant", holder)
    return _Row(a.role, a.email, a.name, "unknown")


def _evidence(kind: str, payload: dict, rows: list[_Row]) -> list[str]:
    """The unknown addresses a contact may be created for (see module)."""
    from olo.adapters.contacts import is_automated_sender
    own_roles = {r.role for r in rows if r.disposition == "own"}
    if kind in CALENDAR_KINDS:
        # An event the business is on: its organiser is a sender, its attendees recipients of
        # what the business sent or co-recipients with it; one it is not on creates nothing.
        sound = {"organizer", "attendee"} if own_roles else set()
    elif _sent(kind, payload):
        sound = set(_RECIPIENTS)
    else:
        sound = {"from"} | (set(_RECIPIENTS) if own_roles & set(_RECIPIENTS) else set())
    return sorted({r.email for r in rows if r.disposition == "unknown" and r.role in sound
                   and not is_automated_sender(r.email)})


def _write(conn: sqlite3.Connection, source: str, signal_id: str, rows: list[_Row]) -> None:
    conn.execute("DELETE FROM signal_addresses WHERE source=? AND signal_id=?",
                 (source, signal_id))
    conn.executemany(
        "INSERT INTO signal_addresses (source, signal_id, role, email, name, disposition,"
        " contact_id, decided_contact_id, decision_id) VALUES (?,?,?,?,?,?,?,?,?)",
        [(source, signal_id, r.role, r.email, r.name, r.disposition, r.contact_id or None,
          r.decided or None, r.decision_id) for r in rows])


def settle(conn: sqlite3.Connection, *, source: str, signal_id: str, kind: str, payload: dict,
           occurred_at: str, own_identifiers: Iterable[tuple[str, str]], now: str, status: str,
           attributed: Optional[dict] = None, create: bool = True) -> Settlement:
    """Decide and record a signal's dispositions inside the caller's write transaction (see
    module); *status* is its identity now, *attributed* (email → contact) addresses already
    settled before dispositions were recorded.  The caller writes the participant set and the
    status.  Raises IdentityResolutionError (the transaction rolled back) only if a contact it
    creates turns out claimed — which the caller's write lock precludes."""
    from olo.adapters.contacts import observed_within
    from olo.canonical import effective
    kind, payload = effective(conn, source, signal_id, kind, payload)    # R12
    prior = _recorded(conn, source, signal_id)
    recorded_before = bool(prior)
    sibling_settled = _carry_from_siblings(conn, source, signal_id, kind, payload, prior)
    for a in addresses(kind, payload):
        cid = (attributed or {}).get(a.email)
        if cid and (a.role, a.email) not in prior:
            prior[(a.role, a.email)] = _Row(a.role, a.email, a.name, "participant", cid)
    own = _own(kind, payload, own_identifiers)
    # Whole-signal ambiguity governs a signal's first settlement only (Fable, X2): once settled
    # (resolved or unresolved; recorded dispositions with none contested), never again.  A
    # message's two records are one signal (olo.canonical, R10): once either is settled, the
    # other re-settles it — never ambiguous, a contested address arriving later unsettled.
    ambiguous = not sibling_settled and (status == "ambiguous" or any(
        r.disposition == "contested" for r in prior.values()))
    settled_before = not ambiguous and (status in ("resolved", "unresolved") or recorded_before
                                        or sibling_settled)
    rows = [_decide(conn, a, prior.get((a.role, a.email)), own, occurred_at, settled_before)
            for a in addresses(kind, payload)]
    disputed = tuple(sorted({r.email for r in rows if r.disposition == "contested"}))
    created: dict[str, str] = {}
    if not disputed and create:          # create=False: the message is ambiguous as a whole
        for email in _evidence(kind, payload, rows):
            if not _holders_ever(conn, email):
                name = next((r.name for r in rows if r.email == email and r.name), "")
                created[email] = observed_within(conn, name, "email", email, source, now)
        rows = [replace(r, disposition="participant", contact_id=created[r.email])
                if created.get(r.email) and r.disposition == "unknown" else r for r in rows]
    changed = sorted(rows, key=_key) != sorted(_recorded(conn, source, signal_id).values(),
                                                key=_key)
    if changed:
        _write(conn, source, signal_id, rows)
    roles: dict[str, str] = {}
    for r in rows:
        if r.disposition == "participant":
            strongest(roles, r.contact_id, r.role)
    return Settlement({} if disputed else roles, disputed, created, changed)


def first_contested(conn: sqlite3.Connection, source: str, signal_id: str, kind: str,
                    payload: dict, own_identifiers: Iterable[tuple[str, str]]) -> bool:
    """Whether a record names an address contested now (not the business's own): at a
    message's first settlement, one on either record makes the message ambiguous (R10)."""
    from olo.canonical import effective
    kind, payload = effective(conn, source, signal_id, kind, payload)
    own = _own(kind, payload, own_identifiers)
    return bool(contested(conn, [a.email for a in addresses(kind, payload) if a.email not in own]))


def _carry_from_siblings(conn: sqlite3.Connection, source: str, signal_id: str, kind: str,
                         payload: dict, prior: dict) -> bool:
    """A message's other record's settled entries, carried into this record's *prior* (R7, R8:
    the canonical signal carries every address of both records; existing own and participant
    entries, and an operator's decision, stand — a later holder of an address gains no older
    message).  Returns whether that record is settled (R10)."""
    from olo.canonical import siblings
    settled = False
    carried: dict = {}
    for sid in siblings(conn, source, signal_id):
        row = conn.execute("SELECT identity_status FROM signal_resolution WHERE source=? AND"
                           " signal_id=?", (source, sid)).fetchone()
        settled = settled or (row is not None and row[0] in ("resolved", "unresolved"))
        for (role, email), r in _recorded(conn, source, sid).items():
            if r.disposition in ("own", "participant") or r.decided:
                carried.setdefault((role, email), r)
                carried.setdefault(("", email), r)
    for a in addresses(kind, payload):
        if (a.role, a.email) in prior:
            continue
        found = carried.get((a.role, a.email)) or carried.get(("", a.email))
        if found is not None:
            prior[(a.role, a.email)] = replace(found, role=a.role, name=a.name or found.name)
    return settled


@dataclass(frozen=True)
class MessageSettlement:
    """Every record of one canonical message settled together (``settle_message``):
    ``ambiguous`` with the message's ``contested`` addresses, or each record's participants
    (signal id → contact → role); the contacts created, and whether each record's recorded
    dispositions changed."""
    ambiguous: bool
    contested: tuple
    participants: dict
    created: dict
    changed: dict


def settle_message(conn: sqlite3.Connection, *, source: str, records: list,
                   own_identifiers: Iterable[tuple[str, str]], now: str) -> MessageSettlement:
    """Settle every record of one canonical message inside the caller's write transaction
    (olo.canonical, R8, R10).  *records*: ``(signal id, kind, payload, occurred at, status)``.

    When no record was settled before (initial settlement), every record is settled first
    without creating a contact, under a savepoint: a contested address on any of them leaves
    the whole message ambiguous — recorded so, nothing created.  Only when none is contested is
    the trial undone and every record settled for real, contacts created as the rule allows.
    Once any record is settled, each re-settles under that settlement (never ambiguous)."""
    records = list(records)
    initial = len(records) > 1 and not any(r[4] in ("resolved", "unresolved") for r in records)

    def run(create: bool) -> dict:
        return {sid: settle(conn, source=source, signal_id=sid, kind=kind, payload=payload,
                            occurred_at=occurred, own_identifiers=own_identifiers, now=now,
                            status=status, create=create)
                for sid, kind, payload, occurred, status in records}
    if initial:
        conn.execute("SAVEPOINT olo_message")
        trial = run(create=False)
        contested = tuple(sorted({e for t in trial.values() for e in t.contested}))
        if contested:
            conn.execute("RELEASE SAVEPOINT olo_message")
            return MessageSettlement(True, contested, {sid: {} for sid in trial}, {},
                                     {sid: t.changed for sid, t in trial.items()})
        conn.execute("ROLLBACK TO SAVEPOINT olo_message")
        conn.execute("RELEASE SAVEPOINT olo_message")
    done = run(create=True)
    contested = tuple(sorted({e for t in done.values() for e in t.contested}))
    created: dict = {}
    for t in done.values():
        created.update(t.created)
    return MessageSettlement(bool(contested), contested,
                             {sid: ({} if contested else dict(t.participants))
                              for sid, t in done.items()},
                             created, {sid: t.changed for sid, t in done.items()})


def message_records(conn: sqlite3.Connection, source: str, signal_id: str) -> list:
    """``(signal id, kind, payload, occurred at, identity status)`` of every record of the
    canonical message *signal_id* belongs to (itself first)."""
    from olo.canonical import siblings
    out = []
    for sid in (signal_id, *siblings(conn, source, signal_id)):
        row = conn.execute(
            "SELECT s.kind, s.payload, s.occurred_at, sr.identity_status FROM signals s"
            " JOIN signal_resolution sr ON sr.signal_id=s.external_id AND sr.source=s.source"
            " WHERE s.source=? AND s.external_id=?", (source, sid)).fetchone()
        if row is not None and row[0] in PARTICIPANT_KINDS:
            payload = json.loads(row[1]) if isinstance(row[1], str) else dict(row[1] or {})
            out.append((sid, row[0], payload, row[2], row[3]))
    return out


def _key(r: _Row) -> tuple:
    return (r.role, r.email, r.disposition, r.contact_id, r.decided, r.decision_id or 0)


def _held_when(conn: sqlite3.Connection, contact_id: str, email: str,
               occurred_at: str) -> bool:
    """The ownership history shows *contact_id* holding *email* at *occurred_at*; False when
    it cannot tell — the signal's date or any event's time unreadable (fail closed)."""
    at = _instant(occurred_at)
    if at is None or not _has_table(conn, "identifier_ownership_history"):
        return False
    holding = False
    events = [(_instant(t), i, cid, ev) for i, cid, ev, t in conn.execute(
        "SELECT id, contact_id, event_type, occurred_at FROM identifier_ownership_history"
        " WHERE identifier_type='email' AND identifier_value=?", (email,))]
    if any(t is None for t, *_ in events):
        return False
    for t, _, cid, ev in sorted(events):
        if t > at:
            break
        if cid == contact_id:
            holding = ev in ("assigned", "transferred_in") or (
                holding and ev not in ("revoked", "transferred_out"))
    return holding


def attributed_by_history(conn: sqlite3.Connection, contact_id: str, kind: str, payload: dict,
                          occurred_at: str) -> dict:
    """The signal's addresses history attributes to *contact_id*, the contact the
    one-counterparty rule settled it on (email → contact): held by it at the signal's date, or
    held by it now and never by another contact (Fable, X2: the migration)."""
    out = {}
    for a in addresses(kind, payload):
        if contact_id and (_held_when(conn, contact_id, a.email, occurred_at) or (
                contact_id in _claimants(conn, a.email)
                and not _holders_ever(conn, a.email) - {contact_id})):
            out[a.email] = contact_id
    return out


def affected_addresses(conn: sqlite3.Connection, source: str,
                       own_identifiers: Iterable[tuple[str, str]]) -> list[str]:
    """The unknown and contested addresses of *source*'s signals whose settlement may have
    changed: an unknown one now the business's or held by a contact, or — on a signal still
    ambiguous — contested since (it is recorded contested there, for an operator to decide); a
    contested one no longer contested, or decided by an operator."""
    own = {v.strip().lower() for t, v in own_identifiers if t == "email"}
    out = set()
    for email, disposition, decided, ambiguous in conn.execute(
            "SELECT DISTINCT a.email, a.disposition, a.decided_contact_id,"
            " sr.identity_status = 'ambiguous' FROM signal_addresses a"
            " JOIN signal_resolution sr ON sr.source = a.source AND sr.signal_id = a.signal_id"
            " WHERE a.source=? AND a.disposition IN ('unknown','contested')", (source,)):
        if disposition == "contested":
            moved = bool(decided) or not contested(conn, [email])
        else:
            moved = email in own or bool(_holder(conn, email)) or bool(
                ambiguous and contested(conn, [email]))
        if moved:
            out.add(email)
    return sorted(out)


# ── Operator decisions ───────────────────────────────────────────────────────

def contested_addresses(conn: sqlite3.Connection, source: str, signal_id: str) -> list[str]:
    """The signal's contested addresses no operator has decided — of a message, once per
    address across its records (R10: one question per contested address per message)."""
    from olo.canonical import siblings
    return sorted({r[0] for sid in (signal_id, *siblings(conn, source, signal_id))
                   for r in conn.execute(
                       "SELECT email FROM signal_addresses WHERE source=? AND signal_id=?"
                       " AND disposition='contested' AND decided_contact_id IS NULL",
                       (source, sid))})


def decide_address(conn: sqlite3.Connection, source: str, signal_id: str, email: str,
                   contact_id: str) -> int:
    """Record an operator's decision on one contested address of this signal (the caller's
    transaction) — of a message, on each of its records (R9: the decision applies to the whole
    signal; the other record settles by it on re-settlement); its decision id is added by
    ``number_decision``."""
    from olo.canonical import siblings
    return sum(conn.execute(
        "UPDATE signal_addresses SET decided_contact_id=? WHERE source=? AND signal_id=?"
        " AND email=? AND disposition='contested' AND decided_contact_id IS NULL",
        (contact_id, source, sid, email)).rowcount
        for sid in (signal_id, *siblings(conn, source, signal_id)))


def number_decision(conn: sqlite3.Connection, source: str, signal_id: str,
                    decision_id: int) -> None:
    from olo.canonical import siblings
    for sid in (signal_id, *siblings(conn, source, signal_id)):
        conn.execute("UPDATE signal_addresses SET decision_id=? WHERE source=? AND signal_id=?"
                     " AND decided_contact_id IS NOT NULL AND decision_id IS NULL",
                     (decision_id, source, sid))


def outside_parties(conn: sqlite3.Connection, source: str, signal_id: str) -> int:
    """How many outside parties the signal names: its distinct addresses other than the
    business's own and automated senders, settled or not (an unresolved one counts)."""
    from olo.adapters.contacts import is_automated_sender
    return len({r[0] for r in conn.execute(
        "SELECT email FROM signal_addresses WHERE source=? AND signal_id=?"
        " AND disposition != 'own'", (source, signal_id)) if not is_automated_sender(r[0])})


def provider_counterparty(conn: sqlite3.Connection, source: str,
                          signal_id: str) -> tuple[str, bool]:
    """``(counterparty, several)`` of a calendar revision for its provider record (decision A):
    its sole participant when it names at most one outside party; none, *several*, when it names
    several — even when only one of them has a resolved identity."""
    found = participants_of(conn, source, signal_id)
    several = max(outside_parties(conn, source, signal_id), len(found)) > 1
    return (next(iter(found)) if len(found) == 1 and not several else ""), several


def names_outside_party(conn: sqlite3.Connection, source: str, signal_id: str) -> bool:
    """The signal names an address other than the business's own and automated senders."""
    return outside_parties(conn, source, signal_id) > 0


# ── The stored set ───────────────────────────────────────────────────────────

def record_participants(conn: sqlite3.Connection, source: str, signal_id: str,
                        participants: dict[str, str]) -> None:
    """Replace a signal's participant set (contact id → role), inside the caller's transaction,
    and mark its row settled under this rule.  The status itself is the caller's to write."""
    conn.execute("DELETE FROM signal_participants WHERE source=? AND signal_id=?",
                 (source, signal_id))
    conn.executemany(
        "INSERT INTO signal_participants (source, signal_id, contact_id, role) VALUES (?,?,?,?)",
        [(source, signal_id, cid, role) for cid, role in sorted(participants.items())])
    sole = next(iter(participants)) if len(participants) == 1 else None
    conn.execute("UPDATE signal_resolution SET contact_id=?, participants_rule=?"
                 " WHERE source=? AND signal_id=?", (sole, RULE, source, signal_id))


def participants_of(conn: sqlite3.Connection, source: str, signal_id: str) -> dict[str, str]:
    """The resolved participants of a signal (contact id → role): of a message, the union of
    its records' (olo.canonical, R7) — each contact in its most visible role; none unless a
    record's identity is resolved.  A row not yet migrated reads as its single resolved
    contact."""
    from olo.canonical import siblings
    out: dict[str, str] = {}
    for sid in (signal_id, *siblings(conn, source, signal_id)):
        for cid, role in _record_participants(conn, source, sid).items():
            strongest(out, cid, role)
    return out


def _record_participants(conn: sqlite3.Connection, source: str,
                         signal_id: str) -> dict[str, str]:
    row = conn.execute("SELECT identity_status, contact_id, participants_rule FROM"
                       " signal_resolution WHERE source=? AND signal_id=?",
                       (source, signal_id)).fetchone()
    if row is None or row[0] != "resolved":
        return {}
    if row[2] is None:
        return {row[1]: "counterparty"} if row[1] else {}
    return {cid: role for cid, role in conn.execute(
        "SELECT contact_id, role FROM signal_participants WHERE source=? AND signal_id=?",
        (source, signal_id))}


def is_participant(conn: sqlite3.Connection, source: str, signal_id: str,
                   contact_id: str) -> bool:
    return bool(contact_id) and contact_id in participants_of(conn, source, signal_id)


# ── Counterparty memory ──────────────────────────────────────────────────────

def document_id(handle: str, contact_id: str, several: bool) -> str:
    return f"{_COPY}{contact_id}:{handle}" if several else handle


def document_owners(conn: sqlite3.Connection, source: str,
                    signal_id: str) -> list[tuple[str, str, str]]:
    """``(contact id, role, document id)`` for each projected copy of a signal: one unlinked
    ``('', '', handle)`` when it has no participant (see module)."""
    from olo.signals import signal_handle
    handle = signal_handle(source, signal_id)
    found = participants_of(conn, source, signal_id)
    several = len(found) > 1
    return [(cid, role, document_id(handle, cid, several))
            for cid, role in sorted(found.items())] or [("", "", handle)]


def owner_of_document(doc: str) -> tuple[str, str]:
    """``(contact id, signal handle)`` a participant copy's document names; ('', doc) for any
    other document."""
    if not doc.startswith(_COPY):
        return "", doc
    cid, _, handle = doc[len(_COPY):].partition(":")
    return cid, handle


def superseded_document(conn: sqlite3.Connection, doc: str) -> bool:
    """A signal's projected representation that its participant set no longer matches: a
    single-owner document of a signal that now has several participants, or a participant copy
    of one that no longer has that participant among several."""
    from olo.store import signal_by_handle
    cid, handle = owner_of_document(doc)
    if not handle.startswith("sig:"):
        return False
    row = signal_by_handle(conn, handle)
    if row is None:
        return bool(cid)
    found = participants_of(conn, row[1], row[2])
    if cid:
        return len(found) < 2 or cid not in found
    return len(found) > 1


#: A participant's role in an email, in its retain context (see module).  The business is named
#: as such; the participant by its verified canonical contact; nobody else is named.
_CO_RECIPIENT = "Email received · sender: another party · recipients: the business and {who}"
_EMAIL_CONTEXTS: dict[tuple[str, str], str] = {
    ("sent", "bcc"): "Email sent · sender: the business · blind-copy recipient: {who}",
    ("received", "to"): _CO_RECIPIENT,
    ("received", "cc"): _CO_RECIPIENT,
    ("received", "bcc"): _CO_RECIPIENT,
    ("sent", ""): "Email sent · sender: the business · recipient: {who}",
    ("received", ""): "Email received · sender: {who} · recipient: the business",
}


def email_context(direction: str, role: str, who: str) -> str:
    template = _EMAIL_CONTEXTS.get((direction, role)) or _EMAIL_CONTEXTS[(direction, "")]
    return template.format(who=who)


# ── What a participant may open ──────────────────────────────────────────────

def _settled_to(conn: sqlite3.Connection, source: str, signal_id: str,
                contact_id: str) -> set[str]:
    """The addresses this signal's recorded dispositions settle to *contact_id* (never who
    holds them now)."""
    if not contact_id:
        return set()
    return {r[0] for r in conn.execute(
        "SELECT email FROM signal_addresses WHERE source=? AND signal_id=?"
        " AND disposition='participant' AND contact_id=?", (source, signal_id, contact_id))}


def _own_entries(value: object, mine: set[str]) -> list:
    return [a for a in value if isinstance(a, dict)
            and (a.get("email") or "").strip().lower() in mine] if isinstance(value, list) else []


def _without_others_bcc(fields: dict, mine: set[str]) -> dict:
    """*fields* with its Bcc cut to the viewer's own entries (the key gone when none)."""
    out = dict(fields)
    kept = _own_entries(out.pop("bcc", None), mine)
    if kept:
        out["bcc"] = kept
    return out


def _email_view(payload: dict, mine: set[str]) -> dict:
    out = _without_others_bcc(payload, mine)
    if isinstance(out.get("headers"), dict):
        out["headers"] = _without_others_bcc(out["headers"], mine)
    return out


def _attendee_visible(a: object, mine: set[str]) -> bool:
    return isinstance(a, dict) and bool(
        a.get("self") or a.get("organizer")
        or (a.get("email") or "").strip().lower() in mine)


def _calendar_view(payload: dict, mine: set[str]) -> dict:
    out = dict(payload)
    out["attendees"] = [a for a in out.get("attendees") or [] if _attendee_visible(a, mine)]
    return out


def _calendar_content(content: Optional[str], mine: set[str]) -> Optional[str]:
    """The stored event as ``_calendar_view`` cuts it (its creator kept only when it is the
    business, the organiser or the viewer); None when it cannot be read as an event (never
    shown unfiltered)."""
    if content is None:
        return None
    try:
        event = json.loads(content)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    event["attendees"] = [a for a in event.get("attendees") or [] if _attendee_visible(a, mine)]
    creator = event.get("creator")
    organiser = ((event.get("organizer") or {}).get("email") or "").strip().lower()
    if isinstance(creator, dict) and not (
            creator.get("self") or (creator.get("email") or "").strip().lower()
            in mine | {organiser}):
        del event["creator"]
    return json.dumps(event, sort_keys=True)


def rendered_content(conn: sqlite3.Connection, source: str, signal_id: str, kind: str,
                     contact_id: str, content: str) -> Optional[str]:
    """A signal's projected content for *contact_id* ('' for its unlinked document): the same
    rendering as ``participant_view``; None when it cannot be rendered safely."""
    if kind not in CALENDAR_KINDS:
        return content
    return _calendar_content(content, _settled_to(conn, source, signal_id, contact_id))


def participant_view(conn: sqlite3.Connection, contact_id: str, read: dict) -> dict:
    """A signal record as *contact_id* may see it (see module); any other record unchanged."""
    record = read.get("record") or {}
    kind = record.get("kind", "")
    if kind not in PARTICIPANT_KINDS:
        return read
    mine = _settled_to(conn, record.get("source", ""), record.get("external_id", ""),
                       contact_id)
    payload = record.get("payload") or {}
    out = dict(read)
    if kind in EMAIL_KINDS:
        out["record"] = {**record, "payload": _email_view(payload, mine)}
    else:
        out["record"] = {**record, "payload": _calendar_view(payload, mine)}
        out["content"] = _calendar_content(read.get("content"), mine)
    out["scoped_to"] = contact_id
    return out
