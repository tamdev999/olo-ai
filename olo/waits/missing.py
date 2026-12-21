"""olo/waits/missing.py — what a signal lacks now, and whom that concerns (A7, A10, A17, A18).

Read from the canonical records whenever it matters; no wait needs to have been recorded.

* **Content.**  A message of a mailbox that provides full content (R3) whose content is not
  stored, or is stored and cannot be read.  Evidence that the source no longer has it lets the
  message be judged on its metadata, as before; what it says is missing all the same.  A stored
  copy the owner purged (``purged``) is known by the purge the audit log records after the copy
  was stored, in the log's own order and never by the wall clock, and never by its absence alone.
* **Audience (K3).**  Whose message it is cannot be said: an address is claimed by several
  contacts or disputed, or some record's addresses are still being settled, or settling them
  failed.  The last two are work code owes, and while it owes it the wait cannot end (A18).
* **Promisee (C15).**  The message's latest writer named someone whose address has no settled
  identity; each such address is missing on its own (``subject``, an opaque reference).

**Whom it concerns (A17).**  Each outside party the addresses already recorded name on the
message, Bcc recipients included; for a promisee, each party a commitment could be made to on
the message, any of whom it could be — those visibly on it, or its sole Bcc recipient.  A
contested address is no claimant's.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from typing import Optional

from olo.waits.records import AUDIENCE, CONTENT, PROMISEE, lost

__all__ = [
    "Missing",
    "content_missing",
    "evidence",
    "facts",
    "involved",
    "missing",
    "purge_follows",
    "purged",
    "reference",
    "stopped",
]


@dataclass(frozen=True, order=True)
class Missing:
    source: str
    canonical: str
    what: str
    subject: str = ""


def reference(m: Missing) -> str:
    """An opaque reference: it names no message, mailbox or address."""
    digest = hashlib.sha256(json.dumps([m.source, m.canonical, m.what, m.subject]).encode())
    return f"gap_{digest.hexdigest()[:16]}"


# ── What is missing ──────────────────────────────────────────────────────────

def content_missing(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    from olo import canonical as c
    found = c.records(conn, source, canonical)
    if c.CONTENT in found:
        return not c.readable(conn, source, found[c.CONTENT])
    return c.METADATA in found and c.provides_content(conn, source)


#: A purge of the source (``content.purged``, by `hermes olo purge-content` or ``purge_content``)
#: recorded after the batch that stored the record (``batch.committed``, written in the same
#: transaction as the record and named by its run and instant).  Positions in the append-only
#: audit log are the order in which those transactions committed; their instants are read from
#: the wall clock, which can step back, and cannot be compared.  Two batches of one run at the
#: same instant cannot be told apart: the earlier is taken, so such a purge is never missed.
_PURGE_FOLLOWS = (
    "SELECT EXISTS (SELECT 1 FROM audit_events p WHERE p.action='content.purged' AND"
    " json_extract(p.detail, '$.source')=:source AND p.id > ("
    "  SELECT MIN(a.id) FROM signals s JOIN audit_events a ON a.action='batch.committed' AND"
    "  a.at=s.ingested_at AND json_extract(a.detail, '$.run_id')=s.run_id"
    "  WHERE s.source=:source AND s.external_id=:record))")


def purge_follows(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """The owner recorded a purge of the source after the message's content record was stored."""
    from olo import canonical as c
    found = c.records(conn, source, canonical).get(c.CONTENT)
    return found is not None and conn.execute(
        _PURGE_FOLLOWS, {"source": source, "record": found[0]}).fetchone()[0] == 1


def purged(conn: sqlite3.Connection, source: str, canonical: str) -> bool:
    """The content arrived, its stored copy is gone, and the owner recorded a purge of its source
    after the copy was stored (``purge_follows``).  It is never fetched back.  A copy gone with no
    such purge is not taken for one: it was lost, and is asked for again."""
    from olo import canonical as c
    from olo.blobs import get_blob_raw
    from olo.signal_content import load_content
    found = c.records(conn, source, canonical).get(c.CONTENT)
    return (found is not None and load_content(json.loads(found[2]), lambda sha: get_blob_raw(
        source, sha, conn)).status == "missing" and purge_follows(conn, source, canonical))


def evidence(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[tuple[str, str]]:
    """``(when, why)`` the source was first recorded as no longer having this message's content
    (olo.canonical, R3), or None."""
    from olo.message_state import DELETED
    row = conn.execute("SELECT noted_at, reason FROM content_unavailable WHERE source=? AND"
                       " message_id=?", (source, canonical)).fetchone()
    if row is None:
        row = conn.execute("SELECT changed_at, 'deleted from the mailbox' FROM"
                           " gmail_message_state WHERE source=? AND message_id=? AND state=?",
                           (source, canonical, DELETED)).fetchone()
    return (row[0], row[1]) if row else None


def _unsettled_record(conn: sqlite3.Connection, source: str,
                      canonical: str) -> Optional[tuple[str, str]]:
    """``(status, since)`` of a record whose addresses are not settled yet."""
    from olo.canonical import records
    ids = [r[0] for r in records(conn, source, canonical).values()]
    marks = ",".join("?" * len(ids)) or "''"
    row = conn.execute(
        "SELECT identity_status, MIN(updated_at) FROM signal_resolution WHERE source=? AND"
        f" signal_id IN ({marks}) AND identity_status IN ('pending','failed')"
        " GROUP BY identity_status ORDER BY identity_status LIMIT 1", (source, *ids)).fetchone()
    return (row[0], row[1]) if row else None


def _promisees(conn: sqlite3.Connection, source: str, canonical: str) -> list[str]:
    from olo.canonical import direction
    from olo.discovery.audience import Kind, signal_audience
    from olo.promises.records import DECISION, promisee_reference
    row = conn.execute("SELECT unresolved FROM commitment_outcomes WHERE source=? AND"
                       " canonical_id=? AND cause=? ORDER BY seq DESC LIMIT 1",
                       (source, canonical, DECISION)).fetchone()
    named = set(json.loads(row[0])) if row else set()
    audience = signal_audience(conn, source, canonical) if named else None
    if (audience is None or audience.kind != Kind.PARTIES
            or direction(conn, source, canonical)[0] != "sent"):
        return []
    return sorted(named & {promisee_reference(source, canonical, m) for m in audience.members
                           if m.startswith("address:")})


def missing(conn: sqlite3.Connection, source: str, canonical: str) -> tuple[Missing, ...]:
    """Everything the signal lacks now."""
    from olo.canonical import identity_status
    out = []
    if content_missing(conn, source, canonical):
        out.append(Missing(source, canonical, CONTENT))
    if (_unsettled_record(conn, source, canonical) is not None
            or identity_status(conn, source, canonical) == "ambiguous"):
        out.append(Missing(source, canonical, AUDIENCE))
    out += [Missing(source, canonical, PROMISEE, ref)
            for ref in _promisees(conn, source, canonical)]
    return tuple(out)


# ── Whom it concerns ─────────────────────────────────────────────────────────

def involved(conn: sqlite3.Connection, m: Missing) -> frozenset[str]:
    """The parties (``contact:`` or ``address:`` members) whose record has the gap.  A promisee is
    one of those a commitment can be made to (``addressees``): each party visibly on the
    message, or its sole Bcc recipient when no one is visibly on it (K1, C3)."""
    from olo.discovery.audience import named_parties
    visible, blind = named_parties(conn, m.source, m.canonical)
    if m.what != PROMISEE:
        return visible | blind
    return visible or (blind if len(blind) == 1 else frozenset())


# ── What an event-driven wait depends on (A18) ───────────────────────────────

def facts(conn: sqlite3.Connection, m: Missing) -> str:
    """A digest of the records that could settle the message's unsettled addresses: how each is
    recorded, who claims it, and whether it is disputed.  A record of anyone else changes
    nothing here.  '' for content, which its source supplies."""
    if m.what == CONTENT:
        return ""
    from olo.canonical import records
    from olo.participants import claims
    ids = [r[0] for r in records(conn, m.source, m.canonical).values()]
    marks = ",".join("?" * len(ids)) or "''"
    rows = [tuple(r) for r in conn.execute(
        "SELECT DISTINCT email, disposition, COALESCE(contact_id,''),"
        " COALESCE(decided_contact_id,'') FROM signal_addresses WHERE source=? AND signal_id IN"
        f" ({marks}) AND disposition IN ('unknown','contested') ORDER BY 1, 2, 3, 4",
        (m.source, *ids))]
    emails = sorted({r[0] for r in rows})
    state = [rows, [[e, *(sorted(who) for who in claims(conn, e))] for e in emails]]
    return hashlib.sha256(json.dumps(state).encode()).hexdigest()


#: Steps of a run that settle addresses, with the recorded states that leave work undone
#: (olo.health).  The identity stage is ``degraded`` by an ambiguous message, which is no failure.
_UNDONE = (("identity", "failed"), ("participants", "failed"), ("participants", "degraded"),
           ("resettlement", "failed"), ("resettlement", "degraded"))


def stopped(conn: sqlite3.Connection, m: Missing) -> Optional[tuple[str, str]]:
    """``(why, since)`` the quiet period does not run (A18), or None: the message's own identity
    work has failed or not run, a step that settles addresses failed, or a source that could
    supply a relevant record is unavailable.  A source declared lost supplies nothing."""
    own = _unsettled_record(conn, m.source, m.canonical)
    if own is not None:
        return f"identity {own[0]}", own[1]
    for stage, status, at in conn.execute(
            "SELECT stage, status, COALESCE(last_success_at, last_attempt_at) FROM"
            " pipeline_health WHERE source=? ORDER BY stage", (m.source,)):
        if (stage, status) in _UNDONE:
            return f"{stage} {status}", at
    for source, at in conn.execute(
            "SELECT source, COALESCE(last_success_at, last_attempt_at) FROM pipeline_health"
            " WHERE stage='ingest' AND status='failed' ORDER BY source"):
        if not lost(conn, source):
            return f"source {source} unavailable", at
    return None
