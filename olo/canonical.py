"""olo/canonical.py — a message is one signal from its first record onward (X2 Stage 2,
canonicalization; Fable's rulings R1–R16; specification §6, One event, one signal).

A Gmail message is stored as up to two raw records of one mailbox (source): its metadata
(``email.sent`` / ``email.received``, external id ``<provider message id>``) and its full content
(``email.content``, external id ``c:<provider message id>``).  Both stay immutable and both
handles still open.  Above them:

* **Identity (R1).**  The canonical key is ``(source, provider message id)``, derived by code
  from either record (``canonical_id``): it does not depend on arrival order and no stored link
  can be lost.  Matching never crosses mailboxes and never uses subject, date or RFC Message-ID.
  Every other non-auxiliary record is its own canonical signal (its key is its external id).
  Auxiliary records (``olo.store.AUXILIARY_KINDS``: label changes, deletions, a message's
  calendar parts, a content fetch that found nothing) are mailbox state or evidence, never
  signals.
* **Availability (R3).**  Judged per mailbox: a mailbox provides content once it has stored an
  ``email.content`` record (``provides_content``).  Content is *readable* when its blob loads
  and verifies (``olo.signal_content.load_content``).  The wait for content ends only with it,
  or with recorded evidence that it is unavailable (``unavailable``): the message deleted
  (``olo.message_state``), or not found when its content was fetched (an
  ``email.content_unavailable`` record).  Evidence lets the message be judged on its metadata;
  what it says is missing all the same, and asked for again (olo.waits).  Health shows the wait.
* **Representation (R13).**  Content once readable, otherwise metadata.  The switch is
  one-way and durable (``canonical_representation``, ``record_switches``): if content later
  becomes unreadable, metadata does not return.  ``projected`` says whether a record is its
  signal's representation; the metadata record of a switched signal is retired through the
  superseded path whatever its identity status or outcome (olo.projection).
* **Direction (R12).**  If the records disagree on sent or received, the message is treated as
  counterparty-authored and counted in health.
* **Processed record (R2, R5, R6; C10).**  ``processed_signals`` holds, per canonical key, every
  decision appended in order — the decision, the representation judged (kind, record, hash),
  the participants, identity status and direction used — and never overwrites one.  ``basis`` is what a
  decision would be judged on now, or ``Waiting``; ``owed`` says why reconsideration is owed:
  never decided, a representation upgrade (content first readable after a metadata decision),
  a participant added, ambiguity ended, or the direction changed (C10) — the only triggers.  ``record_decision`` appends a
  decision only if the basis it was judged on is still the current one (else the result is
  discarded and the signal judged again), inside the caller's transaction.  Discovery writes
  decisions; nothing here decides.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Optional

__all__ = [
    "CONTENT",
    "CONTENT_KIND",
    "CONTENT_PREFIX",
    "METADATA",
    "METADATA_KINDS",
    "RECORD",
    "Basis",
    "Waiting",
    "adopt",
    "ambiguous_signals",
    "apply_evidence",
    "basis",
    "canonical_id",
    "canonical_of",
    "canonical_signals",
    "conditions",
    "decidable",
    "direction",
    "direction_of",
    "effective",
    "identity_status",
    "owed",
    "participant_conflicts",
    "projected",
    "provenance",
    "provides_content",
    "readable",
    "record_decision",
    "record_switches",
    "records",
    "representation",
    "siblings",
    "summary",
    "unavailable",
]

METADATA_KINDS = frozenset({"email.sent", "email.received"})
CONTENT_KIND = "email.content"
CONTENT_PREFIX = "c:"
#: Evidence, from the adapter, that a message's full content was not found when fetched.
UNAVAILABLE_KIND = "email.content_unavailable"
CONTENT, METADATA, RECORD = "content", "metadata", "record"

_DDL = (
    """CREATE TABLE IF NOT EXISTS canonical_representation (
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    record_id     TEXT NOT NULL,
    switched_at   TEXT NOT NULL,
    PRIMARY KEY (source, canonical_id)
)""",
    """CREATE TABLE IF NOT EXISTS content_unavailable (
    source      TEXT NOT NULL,
    message_id  TEXT NOT NULL,
    reason      TEXT NOT NULL,
    noted_at    TEXT NOT NULL,
    PRIMARY KEY (source, message_id)
)""",
    """CREATE TABLE IF NOT EXISTS processed_signals (
    source                 TEXT NOT NULL,
    canonical_id           TEXT NOT NULL,
    seq                    INTEGER NOT NULL,
    decided_at             TEXT NOT NULL,
    decision               TEXT NOT NULL,
    reason                 TEXT NOT NULL DEFAULT '',
    representation         TEXT NOT NULL CHECK (representation IN ('metadata','content','record')),
    record_id              TEXT NOT NULL,
    representation_sha256  TEXT NOT NULL,
    participants           TEXT NOT NULL,
    identity_status        TEXT NOT NULL,
    direction              TEXT,
    PRIMARY KEY (source, canonical_id, seq)
)""",
)


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    if "direction" not in {r[1] for r in conn.execute("PRAGMA table_info(processed_signals)")}:
        # NULL: a decision from before the direction was recorded (C10); no trigger.
        conn.execute("ALTER TABLE processed_signals ADD COLUMN direction TEXT")


# ── Identity ─────────────────────────────────────────────────────────────────

def canonical_id(kind: str, external_id: str) -> str:
    """The canonical key's message part of a record (R1): its provider message id for a Gmail
    record of either representation; its own external id for any other record."""
    if kind == CONTENT_KIND and external_id.startswith(CONTENT_PREFIX):
        return external_id[len(CONTENT_PREFIX):]
    return external_id


def _auxiliary(kind: str) -> bool:
    from olo.store import AUXILIARY_KINDS
    return kind in AUXILIARY_KINDS


def records(conn: sqlite3.Connection, source: str, canonical: str) -> dict[str, sqlite3.Row]:
    """The stored records of one canonical signal of *source*, by representation:
    ``metadata`` / ``content`` for a Gmail message, ``record`` for any other."""
    out: dict[str, sqlite3.Row] = {}
    for row in conn.execute(
            "SELECT external_id, kind, payload, content_sha256, occurred_at FROM signals"
            " WHERE source=? AND external_id IN (?, ?)",
            (source, canonical, CONTENT_PREFIX + canonical)):
        ext, kind = row[0], row[1]
        if kind in METADATA_KINDS and ext == canonical:
            out[METADATA] = row
        elif kind == CONTENT_KIND and ext == CONTENT_PREFIX + canonical:
            out[CONTENT] = row
        elif ext == canonical and not _auxiliary(kind):
            out[RECORD] = row
    return out


def canonical_of(conn: sqlite3.Connection, source: str, external_id: str) -> Optional[str]:
    """The canonical key of a stored record (None: no such record, or an auxiliary one)."""
    row = conn.execute("SELECT kind FROM signals WHERE source=? AND external_id=?",
                       (source, external_id)).fetchone()
    if row is None or _auxiliary(row[0]):
        return None
    return canonical_id(row[0], external_id)


def siblings(conn: sqlite3.Connection, source: str, external_id: str) -> list[str]:
    """The other stored records of the same canonical signal (same mailbox only)."""
    canonical = canonical_of(conn, source, external_id)
    if canonical is None:
        return []
    return sorted(r[0] for r in records(conn, source, canonical).values()
                  if r[0] != external_id)


def canonical_signals(conn: sqlite3.Connection, source: Optional[str] = None
                      ) -> list[tuple[str, str]]:
    """Every canonical signal stored, ``(source, canonical id)``, in first-arrival order."""
    from olo.store import AUXILIARY_KINDS
    marks = ",".join("?" * len(AUXILIARY_KINDS))
    seen: dict[tuple[str, str], None] = {}
    rows = conn.execute(
        "SELECT source, external_id, kind FROM signals WHERE kind NOT IN"
        f" ({marks}){' AND source=?' if source else ''} ORDER BY id",
        (*sorted(AUXILIARY_KINDS), *((source,) if source else ())))
    for src, ext, kind in rows:
        seen.setdefault((src, canonical_id(kind, ext)), None)
    return list(seen)


# ── Availability and representation ──────────────────────────────────────────

def provides_content(conn: sqlite3.Connection, source: str) -> bool:
    """This mailbox provides full content (R3: judged per mailbox, never business-wide)."""
    return conn.execute("SELECT 1 FROM signals WHERE source=? AND kind=? LIMIT 1",
                        (source, CONTENT_KIND)).fetchone() is not None


def readable(conn: sqlite3.Connection, source: str, row: sqlite3.Row) -> bool:
    """A content record whose blob loads and verifies."""
    from olo.blobs import get_blob_raw
    from olo.signal_content import load_content
    payload = json.loads(row[2]) if isinstance(row[2], str) else dict(row[2] or {})
    return load_content(payload, lambda sha: get_blob_raw(source, sha, conn)).status == "ok"


def unavailable(conn: sqlite3.Connection, source: str, message_id: str) -> Optional[str]:
    """Recorded evidence that this message's content can no longer arrive (R3), else None."""
    from olo.message_state import DELETED, state_of
    if state_of(conn, source, message_id) == DELETED:
        return "deleted from the mailbox"
    row = conn.execute("SELECT reason FROM content_unavailable WHERE source=? AND message_id=?",
                       (source, message_id)).fetchone()
    if row:
        return row[0]
    from olo.waits.records import lost
    return "its source was declared lost by the owner" if lost(conn, source) else None


def apply_evidence(conn: sqlite3.Connection, source: str, signals, now: str) -> int:
    """Record the content-unavailability evidence among *signals* (caller's transaction;
    idempotent: the first record stands)."""
    n = 0
    for sig in signals:
        if sig.kind != UNAVAILABLE_KIND:
            continue
        message_id = str((sig.payload or {}).get("message_id") or "").strip()
        if message_id:
            n += conn.execute(
                "INSERT OR IGNORE INTO content_unavailable (source, message_id, reason, noted_at)"
                " VALUES (?,?,?,?)", (source, message_id,
                                      str((sig.payload or {}).get("reason") or "not found")[:200],
                                      now)).rowcount
    return n


def _switched(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """Whether the switch to content is durably recorded.  A database not yet migrated (a read
    before the upgrade) has recorded none."""
    from olo.participants import _has_table
    return _has_table(conn, "canonical_representation") and conn.execute(
        "SELECT 1 FROM canonical_representation WHERE source=? AND canonical_id=?",
        (source, canonical)).fetchone() is not None


def representation(conn: sqlite3.Connection, source: str, canonical: str
                   ) -> Optional[tuple[str, str]]:
    """``(representation, record id)`` projected for a canonical signal (R13): its content once
    the switch to it is durably recorded (``record_switches``: content found readable) — and
    from then on, whatever happens to it — otherwise its metadata; its record for any other
    signal; None when nothing is stored.  Nothing acts on a switch not recorded."""
    found = records(conn, source, canonical)
    if RECORD in found:
        return RECORD, found[RECORD][0]
    content = found.get(CONTENT)
    if content is not None and _switched(conn, source, canonical):
        return CONTENT, content[0]
    if METADATA in found:
        return METADATA, found[METADATA][0]
    return (CONTENT, content[0]) if content is not None else None


def projected(conn: sqlite3.Connection, source: str, external_id: str, kind: str) -> bool:
    """Whether this record is its canonical signal's representation (R13): a message's metadata
    until the switch to its content is recorded, its content from then on (or when it has no
    metadata); any other record always."""
    if kind not in METADATA_KINDS and kind != CONTENT_KIND:
        return True
    rep = representation(conn, source, canonical_id(kind, external_id))
    return rep is None or rep[1] == external_id


def record_switches(conn: sqlite3.Connection, source: str, now: str) -> int:
    """Record, durably, each canonical signal of *source* whose content is now readable (R13:
    the switch is one-way).  Its own write transaction; returns the switches recorded."""
    found = [row for row in conn.execute(
        "SELECT s.external_id, s.kind, s.payload FROM signals s WHERE s.source=? AND s.kind=?"
        " AND NOT EXISTS (SELECT 1 FROM canonical_representation r WHERE r.source=s.source"
        "   AND r.canonical_id = substr(s.external_id, ?))", (source, CONTENT_KIND,
                                                              len(CONTENT_PREFIX) + 1))]
    ready = [row for row in found if readable(conn, source, row)]
    if not ready:
        return 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        n = sum(conn.execute(
            "INSERT OR IGNORE INTO canonical_representation (source, canonical_id, record_id,"
            " switched_at) VALUES (?,?,?,?)",
            (source, canonical_id(CONTENT_KIND, row[0]), row[0], now)).rowcount for row in ready)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return n


def direction(conn: sqlite3.Connection, source: str, canonical: str
              ) -> tuple[Optional[str], bool]:
    """``(direction, disagree)`` of a canonical message (R12): when its records disagree on sent
    or received it is counterparty-authored ('received') and the disagreement counted."""
    found = records(conn, source, canonical)
    said = []
    if METADATA in found:
        said.append("sent" if found[METADATA][1] == "email.sent" else "received")
    if CONTENT in found:
        payload = found[CONTENT][2]
        data = json.loads(payload) if isinstance(payload, str) else dict(payload or {})
        said.append("sent" if data.get("direction") == "sent" else "received")
    if not said:
        return None, False
    if len(set(said)) > 1:
        return "received", True
    return said[0], False


def effective(conn: sqlite3.Connection, source: str, external_id: str, kind: str,
              payload: dict) -> tuple[str, dict]:
    """A record as its canonical message reads it (R12): when its records disagree on sent or
    received, a sent record reads as received — counterparty-authored, never owner-side
    authority.  Any other record unchanged."""
    if kind not in METADATA_KINDS and kind != CONTENT_KIND:
        return kind, payload
    _, disagree = direction(conn, source, canonical_id(kind, external_id))
    if not disagree:
        return kind, payload
    if kind == "email.sent":
        return "email.received", payload
    if kind == CONTENT_KIND and payload.get("direction") == "sent":
        return kind, {**payload, "direction": "received"}
    return kind, payload


def provenance(conn: sqlite3.Connection, source: str, external_id: str, kind: str,
               payload: dict) -> str:
    """A stored record's provenance (olo.memory.provenance.signal_provenance) as its canonical
    message reads it (``effective``)."""
    from olo.memory.provenance import signal_provenance
    return signal_provenance(*effective(conn, source, external_id, kind, payload))


def direction_of(conn: sqlite3.Connection, source: str, external_id: str, kind: str,
                 payload: dict) -> Optional[str]:
    """A record's direction, as its canonical message's (R12); from the record alone when it
    has no canonical message."""
    if kind in METADATA_KINDS or kind == CONTENT_KIND:
        found, _ = direction(conn, source, canonical_id(kind, external_id))
        if found:
            return found
    if kind == CONTENT_KIND:
        return "sent" if payload.get("direction") == "sent" else "received"
    return {"email.sent": "sent", "email.received": "received"}.get(kind)


# ── Participants of the canonical signal ─────────────────────────────────────

def identity_status(conn: sqlite3.Connection, source: str, canonical: str) -> str:
    """The canonical signal's identity: settled (resolved, else unresolved) if either record
    is; ambiguous only while no record is settled (R10)."""
    statuses = {r[0] for r in conn.execute(
        "SELECT identity_status FROM signal_resolution WHERE source=? AND signal_id IN (?, ?)",
        (source, canonical, CONTENT_PREFIX + canonical))}
    for status in ("resolved", "unresolved", "ambiguous", "pending", "failed", "skipped"):
        if status in statuses:
            return status
    return "pending"


def participant_conflicts(conn: sqlite3.Connection, source: Optional[str] = None
                          ) -> dict[str, int]:
    """Addresses the two records of one message settled differently, settled before
    canonicalization (R9; never created since): one participant against another, and the
    business's own against a participant.  Both entries stand; counted for health."""
    out = {"participant_vs_participant": 0, "own_vs_participant": 0}
    rows = conn.execute(
        "SELECT m.disposition, m.contact_id, c.disposition, c.contact_id, m.source,"
        " m.signal_id, m.email FROM signal_addresses m"
        " JOIN signal_addresses c ON c.source = m.source AND c.signal_id = 'c:' || m.signal_id"
        "  AND c.email = m.email"
        " JOIN signals s ON s.source = m.source AND s.external_id = m.signal_id"
        "  AND s.kind IN ('email.sent','email.received')"
        f"{' WHERE m.source=?' if source else ''}", (source,) if source else ())
    seen = set()
    for md, mc, cd, cc, src, sid, email in rows:
        pair = {md, cd}
        if md == cd == "participant" and mc != cc:
            key = "participant_vs_participant"
        elif pair == {"own", "participant"}:
            key = "own_vs_participant"
        else:
            continue
        if (key, src, sid, email) not in seen:          # each address of each message once
            seen.add((key, src, sid, email))
            out[key] += 1
    return out


# ── The processed record and its basis ───────────────────────────────────────

@dataclass(frozen=True)
class Basis:
    """What a decision on a canonical signal is judged on (R2)."""
    representation: str
    record_id: str
    sha256: str
    participants: tuple[str, ...]
    identity_status: str
    #: ``sent``, ``received`` (a disagreement reads as received, R12) or '' for no message.
    direction: str = ""


@dataclass(frozen=True)
class Waiting:
    """No decision may be made yet (R3): the mailbox provides content and it has not arrived
    or is unreadable, with no evidence that it never will."""
    reason: str


def basis(conn: sqlite3.Connection, source: str, canonical: str) -> Basis | Waiting | None:
    """The basis a decision would be judged on now (R3), ``Waiting``, or None (not stored).
    Withheld (``Waiting``) while any record's identity is still being settled, while content
    is readable but its switch not yet recorded, and while switched content is unreadable —
    the metadata never returns after a switch (R13)."""
    from olo.clock import stands_for
    from olo.participants import participants_of
    found = records(conn, source, canonical)
    if not found:
        return None
    if conn.execute(
            "SELECT 1 FROM signal_resolution WHERE source=? AND signal_id IN (?, ?)"
            " AND identity_status='pending'", (source, canonical,
                                               CONTENT_PREFIX + canonical)).fetchone():
        return Waiting("identity settlement pending")
    status = identity_status(conn, source, canonical)
    of = stands_for(conn, source, canonical)               # a due signal's are its message's (A48)
    whose = records(conn, *of) if of else found
    people = tuple(sorted(participants_of(conn, source, next(iter(whose.values()))[0])))

    said = direction(conn, source, canonical)[0] or ""

    def judged(rep: str, row: sqlite3.Row) -> Basis:
        return Basis(rep, row[0], row[3] or "", people, status, said)
    if RECORD in found:
        return judged(RECORD, found[RECORD])
    content = found.get(CONTENT)
    if content is not None and _switched(conn, source, canonical):
        if not readable(conn, source, content):
            return Waiting("content switched but unreadable")
        return judged(CONTENT, content)
    if content is not None and readable(conn, source, content):
        return Waiting("content readable; its switch is not yet recorded")
    if METADATA in found:
        if content is None and provides_content(conn, source) and unavailable(
                conn, source, canonical) is None:
            return Waiting("the mailbox provides content; it has not arrived")
        return judged(METADATA, found[METADATA])
    return Waiting("content stored but unreadable, and no metadata")


def _last(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT representation, participants, identity_status, direction FROM processed_signals"
        " WHERE source=? AND canonical_id=? ORDER BY seq DESC LIMIT 1",
        (source, canonical)).fetchone()


def decidable(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[Basis]:
    """The basis a decision may be judged on now, or None: nothing is decided while the signal
    waits (``Waiting``) or its identity is not settled (pending, failed or skipped)."""
    now = basis(conn, source, canonical)
    if not isinstance(now, Basis) or now.identity_status in ("pending", "failed", "skipped"):
        return None
    return now


def owed(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[str]:
    """Why a decision on this canonical signal is owed now (R5, R6, C10), or None: never decided;
    content first readable after a metadata decision; a participant added; ambiguity ended; its
    direction changed since it was judged.
    Nothing is owed while it is not ``decidable``."""
    now = decidable(conn, source, canonical)
    if now is None:
        return None
    last = _last(conn, source, canonical)
    if last is None:
        return "undecided"
    if last[0] == METADATA and now.representation == CONTENT:
        return "representation upgrade"
    if set(now.participants) - set(json.loads(last[1])):
        return "participant added"
    if last[2] == "ambiguous" and now.identity_status != "ambiguous":
        return "ambiguity ended"
    if last[3] is not None and last[3] != now.direction:
        return "direction changed"
    return None


def record_decision(conn: sqlite3.Connection, source: str, canonical: str, decision: str,
                    judged: Basis, now: str, reason: str = "") -> bool:
    """Append a decision judged on *judged* (inside the caller's transaction, with the
    decision's effect on work).  False — nothing written; judge it again — when the basis
    changed while it was judged (R6)."""
    if basis(conn, source, canonical) != judged:
        return False
    (seq,) = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM processed_signals WHERE"
                          " source=? AND canonical_id=?", (source, canonical)).fetchone()
    conn.execute(
        "INSERT INTO processed_signals (source, canonical_id, seq, decided_at, decision, reason,"
        " representation, record_id, representation_sha256, participants, identity_status,"
        " direction) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (source, canonical, seq, now, decision, reason[:500], judged.representation,
         judged.record_id, judged.sha256, json.dumps(list(judged.participants)),
         judged.identity_status, judged.direction))
    return True


# ── Review and health ────────────────────────────────────────────────────────

def ambiguous_signals(conn: sqlite3.Connection) -> list[dict]:
    """Each ambiguous canonical signal once (R15), with each contested address once across its
    records (R10: one question per contested address per message): ``source``, ``signal``
    (canonical id), ``records``, ``reason`` and ``addresses`` (email → deciding contact or
    None)."""
    out: dict[tuple[str, str], dict] = {}
    for source, sid, kind, reason in conn.execute(
            "SELECT sr.source, sr.signal_id, s.kind, sr.identity_reason FROM signal_resolution sr"
            " JOIN signals s ON s.source=sr.source AND s.external_id=sr.signal_id"
            " WHERE sr.identity_status='ambiguous' ORDER BY sr.source, s.id"):
        entry = out.setdefault((source, canonical_id(kind, sid)), {
            "source": source, "signal": canonical_id(kind, sid), "records": [],
            "reason": reason or "", "addresses": {}})
        entry["records"].append(sid)
        for email, decided in conn.execute(
                "SELECT email, decided_contact_id FROM signal_addresses WHERE source=? AND"
                " signal_id=? AND disposition='contested' ORDER BY email", (source, sid)):
            if decided or email not in entry["addresses"]:
                entry["addresses"][email] = decided
    return list(out.values())


# ── Health ───────────────────────────────────────────────────────────────────

def summary(conn: sqlite3.Connection) -> dict[str, int]:
    """Counts per canonical signal (R15): stored, waiting for content, content stored but
    unreadable (metadata the basis), records disagreeing on direction, settled before
    canonicalization with conflicting participants, and decisions owed."""
    out = {"canonical_signals": 0, "waiting_for_content": 0, "unreadable_content": 0,
           "direction_disagreements": 0, "decisions_owed": 0}
    try:
        signals = canonical_signals(conn)
    except sqlite3.OperationalError:
        return out
    for source, canonical in signals:
        out["canonical_signals"] += 1
        now = basis(conn, source, canonical)
        if isinstance(now, Waiting):
            out["waiting_for_content"] += 1
        found = records(conn, source, canonical)
        if CONTENT in found and not readable(conn, source, found[CONTENT]):
            out["unreadable_content"] += 1
        if direction(conn, source, canonical)[1]:
            out["direction_disagreements"] += 1
        if owed(conn, source, canonical):
            out["decisions_owed"] += 1
    out.update(participant_conflicts(conn))
    return out


def conditions(conn: sqlite3.Connection) -> list[str]:
    """For health: what an operator should see about canonical signals."""
    try:
        s = summary(conn)
    except sqlite3.OperationalError:
        return []
    out = []
    if s["waiting_for_content"]:
        out.append(f"{s['waiting_for_content']} message(s) wait for full content from a mailbox"
                   " that provides it (its arrival, a deletion or a failed fetch lets them be"
                   " judged)")
    if s["unreadable_content"]:
        out.append(f"{s['unreadable_content']} message(s) have full content stored but"
                   " unreadable: before the switch their metadata is the basis; after it no"
                   " decision is made on them and their learned memory is withheld")
    if s["direction_disagreements"]:
        out.append(f"{s['direction_disagreements']} message(s) whose records disagree on sent or"
                   " received are treated as counterparty-authored")
    conflicts = s["participant_vs_participant"] + s["own_vs_participant"]
    if conflicts:
        out.append(f"{conflicts} address(es) settled differently on a message's two records"
                   " before canonicalization; both entries stand")
    return out
