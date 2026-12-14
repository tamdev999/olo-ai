"""olo/participants.py — a signal has participants, not one counterparty (decision A).

Specification §6, Participants: every outside address on a signal is resolved on its own by the
exact-identifier rule (olo.adapters.contacts); the signal appears in each participant's timeline
and counterparty memory; nothing else about one participant reaches another; a Bcc recipient is
never shown to others.  Several participants is not ambiguous identity: ambiguous means only an
address claimed by more than one contact, or in recorded dispute (olo.runner's identity stage).

The participant set
-------------------
``signal_participants`` (olo.store) holds one row per participant of a settled signal: the
contact and its *role* — the most visible header the contact's addresses appear in (``from``,
``to``, ``cc``, ``bcc``; ``organizer``, ``attendee`` for a calendar event; ``counterparty`` for
the single-customer kinds, a call or an invoice).  ``signal_resolution.contact_id`` keeps the
sole participant (None when there are several), so a reader of one counterparty per signal
still reads exactly one or none.  ``signal_resolution.participants_rule`` is 1 once a row is
settled under this rule; a row settled before it (NULL) is read as its single resolved contact
until olo.runner migrates it (``participants_of``), so nothing changes until the set does.

What each participant sees
--------------------------
* Its timeline (olo.memory.timeline) lists the signal; the scoped reader opens it through
  ``participant_view``: the To and Cc recipients every recipient sees, and of the Bcc only the
  viewer's own address.  A calendar event's guest list may be hidden from guests and the signal
  does not record whether it is, so a participant sees the organiser, the business and itself
  only.  The privileged reader (worker, operator) still opens the complete original, which is
  never changed.
* Its counterparty memory: a signal with one participant is projected as ``sig:<source>:<id>``,
  as before; a signal with several is projected once per participant, as
  ``sigfor:<contact id>:sig:<source>:<id>``, each copy tagged and scoped to that participant
  alone and naming only that participant (``email_context``).  A projected representation
  the participant set no longer matches is superseded (``superseded_document``) and retired;
  scoped recall never returns it in the meantime (olo.memory.recall).
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Optional

__all__ = [
    "PARTICIPANT_KINDS",
    "Address",
    "addresses",
    "contested",
    "document_id",
    "document_owners",
    "email_context",
    "is_participant",
    "known_participants",
    "outside_addresses",
    "owner_of_document",
    "participant_view",
    "participants_of",
    "participants_with_decision",
    "record_participants",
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


def _email_headers(kind: str, payload: dict) -> list[tuple[str, object]]:
    hdr = payload.get("headers") or {}

    def field(name: str) -> object:
        return payload.get(name) or hdr.get(name)
    return [(role, field(role)) for role in ("from", "to", "cc", "bcc")]


def _calendar_headers(payload: dict) -> list[tuple[str, object]]:
    organiser = []
    if not payload.get("organizer_self", False):
        organiser = [{"email": payload.get("organizer_email") or "",
                      "name": payload.get("organizer_display_name") or ""}]
    attendees = [a for a in payload.get("attendees") or []
                 if isinstance(a, dict) and not a.get("self")]
    return [("organizer", organiser), ("attendee", attendees)]


def addresses(kind: str, payload: dict) -> tuple[Address, ...]:
    """Every address the signal names, each once, in its most visible role (the business's own
    and automated senders included: olo.adapters.contacts excludes them)."""
    if kind in EMAIL_KINDS:
        fields = _email_headers(kind, payload)
    elif kind in CALENDAR_KINDS:
        fields = _calendar_headers(payload)
    else:
        return ()
    seen: dict[str, Address] = {}
    for role, value in fields:
        for email, name in _parsed(value):
            seen.setdefault(email, Address(role, email, name))
    return tuple(seen.values())


def _role_rank(role: str) -> int:
    return ROLES.index(role) if role in ROLES else len(ROLES)


def _received(kind: str, payload: dict) -> bool:
    return kind == "email.received" or (
        kind == "email.content" and payload.get("direction", "received") != "sent")


def outside_addresses(kind: str, payload: dict,
                      own_identifiers: Iterable[tuple[str, str]] = ()) -> tuple[Address, ...]:
    """The signal's outside addresses: ``addresses`` less the business's own identifiers
    (*own_identifiers* and the From of sent mail) and automated senders.  Each is resolved on
    its own (olo.runner's identity stage).

    The business is always among a received message's recipients, so its other recipients are
    outside addresses only when the business's own address is one of them: otherwise (its own
    identity not yet known, or it received the message through an address it is not known by —
    an alias, a list, a blind copy) no recipient can be told from the business, and only the
    sender is."""
    from olo.adapters.contacts import is_automated_sender, own_identifiers_of
    own = {(t, v.strip().lower()) for t, v in own_identifiers} | set(
        own_identifiers_of(kind, payload))
    found = addresses(kind, payload)
    if _received(kind, payload) and not any(
            ("email", a.email) in own for a in found if a.role != "from"):
        found = tuple(a for a in found if a.role == "from")
    return tuple(a for a in found
                 if ("email", a.email) not in own and not is_automated_sender(a.email))


def strongest(roles: dict[str, str], cid: str, role: str) -> None:
    """Record *cid* in *role* unless it already holds a more visible one."""
    if cid not in roles or _role_rank(role) < _role_rank(roles[cid]):
        roles[cid] = role


def known_participants(found: Iterable[Address],
                       identifier_map: dict[tuple[str, str], str]) -> dict[str, str]:
    """The contacts the rolodex index attributes *found* addresses to (contact id → role);
    an address the index does not hold (unknown, or contested: the index leaves those out)
    attributes nothing."""
    roles: dict[str, str] = {}
    for a in found:
        cid = identifier_map.get(("email", a.email))
        if cid:
            strongest(roles, cid, a.role)
    return roles


def participants_with_decision(conn: sqlite3.Connection, kind: str, payload: dict,
                               identifier_map: dict[tuple[str, str], str],
                               own_identifiers: Iterable[tuple[str, str]], decided: str, *,
                               source: str, now: str) -> dict[str, str]:
    """An operator's identity decision with the signal's other participants, inside the
    caller's write transaction: the decided contact, in the most visible role among the
    addresses it holds ('counterparty' when it holds none, as for a calendar deletion stub);
    each other outside address the index attributes; and each other address no contact holds,
    given one as the identity stage would (olo.adapters.contacts.observed_within).  An address
    still contested stays no one's."""
    from olo.adapters.contacts import observed_within
    found = outside_addresses(kind, payload, own_identifiers)
    mine = _viewer_addresses(conn, decided)
    roles = known_participants(found, identifier_map)
    unknown = [a for a in found
               if ("email", a.email) not in identifier_map and a.email not in mine]
    disputed = set(contested(conn, [a.email for a in unknown]))
    for a in unknown:
        cid = "" if a.email in disputed else observed_within(
            conn, a.name, "email", a.email, source, now)
        if cid:
            strongest(roles, cid, a.role)
    roles[decided] = min((a.role for a in found if a.email in mine), key=_role_rank,
                         default="counterparty")
    return roles


def contested(conn: sqlite3.Connection, emails: Iterable[str]) -> list[str]:
    """The *emails* in recorded dispute or claimed by more than one active contact (read only;
    olo.adapters.contacts.observed_contact checks again inside its write transaction)."""
    out = []
    for email in emails:
        disputed = conn.execute(
            "SELECT 1 FROM identifier_conflicts WHERE identifier_type='email'"
            " AND identifier_value=? AND resolved_contact_id IS NULL LIMIT 1",
            (email,)).fetchone() if _has_table(conn, "identifier_conflicts") else None
        claimants = conn.execute(
            "SELECT COUNT(DISTINCT contact_id) FROM contact_identifiers"
            " WHERE identifier_type='email' AND identifier_value=? AND revoked_at IS NULL",
            (email,)).fetchone()[0] if _has_table(conn, "contact_identifiers") else 0
        if disputed or claimants > 1:
            out.append(email)
    return sorted(out)


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (name,)).fetchone() is not None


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
    """The resolved participants of a signal (contact id → role); none unless its identity is
    resolved.  A row not yet migrated reads as its single resolved contact."""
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

def _viewer_addresses(conn: sqlite3.Connection, contact_id: str) -> set[str]:
    return {(r[0] or "").strip().lower() for r in conn.execute(
        "SELECT identifier_value FROM contact_identifiers WHERE contact_id=?"
        " AND identifier_type='email'", (contact_id,))}


def _own_entries(value: object, mine: set[str]) -> list:
    return [a for a in value if isinstance(a, dict)
            and (a.get("email") or "").strip().lower() in mine] if isinstance(value, list) else []


def _without_others_bcc(fields: dict, mine: set[str]) -> dict:
    """*fields* with its Bcc cut to the viewer's own addresses (the key gone when none)."""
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
    """The stored event, guest list cut as in ``_calendar_view``; None when it cannot be read
    as an event (never shown unfiltered)."""
    if content is None:
        return None
    try:
        event = json.loads(content)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    event["attendees"] = [a for a in event.get("attendees") or [] if _attendee_visible(a, mine)]
    return json.dumps(event, sort_keys=True)


def participant_view(conn: sqlite3.Connection, contact_id: str, read: dict) -> dict:
    """A signal record as *contact_id* may see it (see module); any other record unchanged."""
    record = read.get("record") or {}
    kind = record.get("kind", "")
    if kind not in PARTICIPANT_KINDS:
        return read
    mine = _viewer_addresses(conn, contact_id)
    payload = record.get("payload") or {}
    out = dict(read)
    if kind in EMAIL_KINDS:
        out["record"] = {**record, "payload": _email_view(payload, mine)}
    else:
        out["record"] = {**record, "payload": _calendar_view(payload, mine)}
        out["content"] = _calendar_content(read.get("content"), mine)
    out["scoped_to"] = contact_id
    return out

