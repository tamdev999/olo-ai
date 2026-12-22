"""The exact retrieval path (§5, "Two retrieval paths"): a counterparty's complete timeline, read
from olo.db, and any original by its handle.

``timeline(conn, contact_id)`` lists, oldest first, everything olo.db holds for one counterparty
(a signal is on the timeline of each of its participants, decision A: olo.participants):

  ==============================  ===============================================  ==============
  handle                          entry                                            provenance
  ==============================  ===============================================  ==============
  ``sig:<source>:<external id>``  a stored signal verified as theirs               as stored
                                                                                   (provenance.signal_provenance)
  ``ledger:<id>:v<n>``            a provider-record version recorded for them      provider_state
                                  (its own counterparty), and the change of
                                  counterparty that made them the holder
  ``ledger:<id>:v<n>:ended``      the change of counterparty that ended their      provider_state
                                  association with the record
  ``bc:<id>:v<n>``                a version of a business commitment to them       derived
  ``outcome:<id>``                an outcome of an action for them                 derived
  ``fact:<id>:v<n>``              a version of an owner fact scoped to them        owner_stated
  ``gap_<ref>``                   a message involving them that Olo could not      derived
                                  read in full, while that stands (A12)
  ==============================  ===============================================  ==============

A provider-record version belongs to the counterparty recorded on it, never to the one whose span
it sorts into (Fable, F2/F5); within one counterparty's versions, entries are in provider time.

Every entry names its ``original``: the handle of the source it came from, which ``read_handle``
opens (a signal for a provider-record version, a commitment and an outcome; the vault record for a
fact stated to Olo directly).  An ended marker is its own original: it opens to the record, the
provider time and the fact that the association ended — no successor, no source signal, no later
state.  ``read_handle`` returns the complete stored record; a signal's stored hash and its content
blob's hash are recomputed and must match (``verified``), and a mismatch is reported, never
repaired.  Nothing here is semantic: the same database gives the same timeline every time.

``read_handle`` is the privileged reader (the worker and the operator's tooling): it opens any
stored record by handle.  ``read_scoped`` is the counterparty-scoped reader: it opens only the
handles and originals of that counterparty's own timeline, so no chain of handles from it reaches
another counterparty's identity, signal or content; a signal shared with other participants
opens as this participant may see it — never another's Bcc, never the raw stored original.

A business-bank outcome handle (``bizoutcome:<ref>``) is not a counterparty's entry and opens to
its de-identified statement only: no record, counterparty or source.  The worker and the
operator's tooling resolve it with olo.memory.outcomes.resolve_business_outcome.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass

from olo.memory.provenance import DERIVED, OWNER_STATED, PROVIDER_STATE, signal_provenance
from olo.signals import signal_handle

__all__ = ["Entry", "UnknownHandle", "gap_entries", "read_handle", "read_scoped", "timeline"]

_HANDLE = re.compile(  # technical: Olo's own handle grammar
    r"(?P<sig>sig:[a-z0-9_]{1,32}:.+)"
    r"|(?P<ledger>ledger:(?P<rid>[^:]+):v(?P<rv>\d+)(?P<ended>:ended)?)"
    r"|(?P<bc>bc:(?P<cid>[^:]+):v(?P<cv>\d+))"
    r"|(?P<outcome>outcome:(?P<oid>[^:]+))"
    r"|(?P<fact>fact:(?P<fid>[^:]+):v(?P<fv>\d+))"
    r"|(?P<biz>bizoutcome:(?P<bref>[0-9a-f]{32}))"
    r"|(?P<gap>gap_[0-9a-f]{16})")


class UnknownHandle(LookupError):
    """No stored record has this handle (or the scoped reader may not open it)."""


@dataclass(frozen=True)
class Entry:
    handle: str
    kind: str
    occurred_at: str
    provenance: str
    summary: str
    original: str


def _version_original(conn: sqlite3.Connection, rid: str, v: dict) -> str:
    """The stored signal a provider-record version came from — its own link (``notes``), else
    the signal recorded on that version — and only when that signal is not only other
    counterparties': the version's own counterparty is among its participants, or it has
    none (decision A)."""
    from olo.participants import participants_of
    from olo.store import signal_by_handle
    owner = v["contact_id"] or ""
    candidates = []
    row = signal_by_handle(conn, v["notes"] or "")
    if row is not None:
        candidates.append((row[1], row[2]))
    candidates += [tuple(r) for r in conn.execute(
        "SELECT source, signal_id FROM signal_resolution WHERE commitment_id=?"
        " AND commitment_version=? ORDER BY source, signal_id", (rid, v["version"]))]
    for source, external_id in candidates:
        found = participants_of(conn, source, external_id)
        if not found or owner in found:
            return signal_handle(source, external_id)
    return ""


def _commitment_original(conn: sqlite3.Connection, contact_id: str, cid: str, v) -> str:
    """The message a commitment version came from, while this counterparty is on it; a version
    from a message they are no longer on (C9) is its own original."""
    from olo.participants import is_participant
    from olo.store import signal_by_handle
    row = signal_by_handle(conn, v.source_handle)
    on_it = row is not None and is_participant(conn, row[1], row[2], contact_id)
    return v.source_handle if on_it else f"bc:{cid}:v{v.version}"


def timeline(conn: sqlite3.Connection, contact_id: str) -> list[Entry]:
    """Everything olo.db holds for *contact_id*, oldest first (see module)."""
    from olo.canonical import canonical_id, provenance, representation
    from olo.clock import KIND
    from olo.purges import as_read, commitment_as_read
    entries: list[Entry] = []
    messages: dict[tuple[str, str], None] = {}
    for source, ext, kind in conn.execute(
            "SELECT s.source, s.external_id, s.kind"
            " FROM signals s JOIN signal_resolution sr"
            "   ON sr.signal_id = s.external_id AND sr.source = s.source"
            " WHERE sr.identity_status='resolved' AND s.kind<>? AND ("
            "   (sr.participants_rule IS NULL AND sr.contact_id=?)"
            "   OR EXISTS (SELECT 1 FROM signal_participants p WHERE p.source=sr.source"
            "              AND p.signal_id=sr.signal_id AND p.contact_id=?))"
            " ORDER BY s.id", (KIND, contact_id, contact_id)):
        messages.setdefault((source, canonical_id(kind, ext)), None)
    # One entry per canonical signal (olo.canonical, R15), under its representation's handle.
    for source, canonical in messages:
        rep_ = representation(conn, source, canonical)
        if rep_ is None:
            continue
        ext, kind, occurred, subject, payload = conn.execute(
            "SELECT external_id, kind, occurred_at, subject, payload FROM signals"
            " WHERE source=? AND external_id=?", (source, rep_[1])).fetchone()
        data = json.loads(payload) if isinstance(payload, str) else dict(payload)
        subject, _ = as_read(conn, source, ext, kind, subject, data)
        handle = signal_handle(source, ext)
        entries.append(Entry(handle, kind, occurred, provenance(conn, source, ext, kind, data),
                             subject or kind, handle))
    entries += _provider_entries(conn, contact_id)
    for (cid,) in conn.execute("SELECT id FROM business_commitments WHERE contact_id=?",
                               (contact_id,)):
        from olo.memory.business_commitments import commitment_history
        for v in commitment_history(conn, cid):
            entries.append(Entry(f"bc:{cid}:v{v.version}", "business_commitment", v.recorded_at,
                                 DERIVED, f"{v.status}: {commitment_as_read(conn, v).promise}",
                                 _commitment_original(conn, contact_id, cid, v)))
    from olo.memory.outcomes import outcomes_of
    for o in outcomes_of(conn, contact_id):
        entries.append(Entry(f"outcome:{o.id}", "outcome", o.decided_at, DERIVED,
                             f"{o.action_type}: {o.decision}", o.source_handle))
    for fid, n, status, stated, source in conn.execute(
            "SELECT fact_id, version, status, stated_at, source_handle FROM owner_fact_versions"
            " WHERE scope_contact_id=?", (contact_id,)):
        handle = f"fact:{fid}:v{n}"
        entries.append(Entry(handle, "owner_fact", stated, OWNER_STATED, status,
                             source if _HANDLE.fullmatch(source or "") and source.startswith(
                                 "sig:") else handle))
    entries += gap_entries(conn, contact_id)
    return sorted(entries, key=lambda e: (_utc(e.occurred_at), e.handle))


def gap_entries(conn: sqlite3.Connection, contact_id: str) -> list[Entry]:
    """The gaps in the counterparty's record, each at its message's position (A12): what kind of
    information is missing, and nothing else.  Each is its own original."""
    from olo.participants import _has_table
    from olo.waits.gaps import gaps_of
    if not _has_table(conn, "information_waits"):
        return []                                      # read before the upgrade
    return [Entry(g.ref, "information_gap", g.at, DERIVED, f"not known: {g.words}", g.ref)
            for g in gaps_of(conn, f"contact:{contact_id}")]


def _provider_entries(conn: sqlite3.Connection, contact_id: str) -> list[Entry]:
    """Each provider-record version recorded for this counterparty, the change of counterparty
    that made them a record's holder, and the marker of each that ended it."""
    from olo.ledger import COUNTERPARTY_CHANGED, get_all_versions, version_view
    out = []
    for (rid,) in conn.execute(
            "SELECT DISTINCT record_id FROM provider_record_versions WHERE contact_id=?"
            " ORDER BY record_id", (contact_id,)):
        for v in version_view(get_all_versions(conn, rid)):
            handle = f"ledger:{rid}:v{v['version']}"
            if (v["contact_id"] or "") == contact_id:
                summary = (f"{v['change']} {v['slot_date'] or ''}".strip()
                           + (" (late revision: history, never current)" if v["late"] else ""))
                if v["change"] == COUNTERPARTY_CHANGED:
                    summary = "counterparty_changed: this counterparty became the holder"
                out.append(Entry(handle, "provider_record", v["occurred_at"], PROVIDER_STATE,
                                 summary, _version_original(conn, rid, v)))
            elif v["change"] == COUNTERPARTY_CHANGED and v["holder_before"] == contact_id:
                ended = f"{handle}:ended"
                out.append(Entry(ended, "provider_record", v["occurred_at"], PROVIDER_STATE,
                                 "association ended", ended))
    return out


def _utc(value: str) -> str:
    from datetime import UTC, datetime
    try:
        return datetime.fromisoformat(value).astimezone(UTC).isoformat()
    except ValueError:
        return value


# ── Read by handle ───────────────────────────────────────────────────────────

def read_scoped(conn: sqlite3.Connection, contact_id: str, handle: str) -> dict:
    """The record *handle* names, for *contact_id*'s scope: only a handle or an original of that
    counterparty's own timeline opens (anything else raises UnknownHandle), and a signal opens
    as that participant may see it (olo.participants.participant_view: no other participant's
    Bcc, no hidden guest list)."""
    from olo.canonical import siblings
    from olo.participants import participant_view
    from olo.store import signal_by_handle
    allowed = set()
    for e in timeline(conn, contact_id):
        allowed.update((e.handle, e.original))
    for h in [h for h in allowed if h.startswith("sig:")]:
        row = signal_by_handle(conn, h)      # both handles of a message open (R1)
        if row is not None:
            allowed.update(signal_handle(row[1], sid) for sid in siblings(conn, row[1], row[2]))
    if handle not in allowed:
        raise UnknownHandle(handle)
    return participant_view(conn, contact_id, read_handle(conn, handle))


def read_handle(conn: sqlite3.Connection, handle: str) -> dict:
    """The complete stored record a handle names (privileged: worker and operator tooling);
    raises UnknownHandle."""
    m = _HANDLE.fullmatch(handle or "")
    if m is None:
        raise UnknownHandle(handle)
    if m["sig"]:
        return _read_signal(conn, handle)
    if m["ledger"]:
        if m["ended"]:
            return _read_ended(conn, m["rid"], int(m["rv"]))
        return _read_version(conn, m["rid"], int(m["rv"]))
    if m["bc"]:
        from olo.memory.business_commitments import commitment_history
        from olo.purges import commitment_as_read
        found = [commitment_as_read(conn, v) for v in commitment_history(conn, m["cid"])
                 if v.version == int(m["cv"])]
        if not found:
            raise UnknownHandle(handle)
        return {"handle": handle, "kind": "business_commitment", "provenance": DERIVED,
                "verified": True, "record": found[0].__dict__, "original": found[0].source_handle}
    if m["biz"]:
        from olo.memory.outcomes import business_outcome
        statement = business_outcome(conn, m["bref"])
        if statement is None:
            raise UnknownHandle(handle)
        return {"handle": handle, "kind": "business_outcome", "provenance": DERIVED,
                "verified": True, "statement": statement}
    if m["gap"]:
        return _read_gap(conn, handle)
    if m["outcome"]:
        from olo.memory.outcomes import outcomes_of
        from olo.purges import outcome_as_read
        found = [outcome_as_read(conn, o) for o in outcomes_of(conn, outcome_id=m["oid"])]
        if not found:
            raise UnknownHandle(handle)
        return {"handle": handle, "kind": "outcome", "provenance": DERIVED, "verified": True,
                "record": found[0].__dict__, "original": found[0].source_handle}
    from olo.memory.vault import fact_history
    found = [v for v in fact_history(conn, m["fid"]) if v.version == int(m["fv"])]
    if not found:
        raise UnknownHandle(handle)
    return {"handle": handle, "kind": "owner_fact", "provenance": OWNER_STATED,
            "verified": True, "record": found[0].__dict__, "original": found[0].source_handle}


def _read_gap(conn: sqlite3.Connection, handle: str) -> dict:
    """A gap's marker: when the message was sent, what is missing and whether Olo still waits for
    it.  It names no message."""
    from olo.waits.gaps import find
    g = find(conn, handle)
    if g is None:
        raise UnknownHandle(handle)
    return {"handle": handle, "kind": "information_gap", "provenance": DERIVED, "verified": True,
            "record": {"occurred_at": g.at, "missing": g.words, "state": g.state},
            "original": handle}


def _read_signal(conn: sqlite3.Connection, handle: str) -> dict:
    from olo.blobs import get_blob_raw
    from olo.signal_content import load_content
    from olo.signals import canonical_json
    from olo.store import signal_by_handle
    row = signal_by_handle(conn, handle)
    if row is None:
        raise UnknownHandle(handle)
    _, source, ext, kind, occurred, subject, payload, stored_sha, schema = tuple(row)
    data = json.loads(payload) if isinstance(payload, str) else dict(payload)
    recomputed = hashlib.sha256(canonical_json({
        "schema_version": schema, "source": source, "external_id": ext, "kind": kind,
        "occurred_at": occurred, "subject": subject, "payload": data}).encode()).hexdigest()
    loaded = load_content(data, lambda sha: get_blob_raw(source, sha, conn))
    content_ok = loaded.status in ("ok", "no_ref")
    from olo.canonical import provenance
    from olo.purges import as_read
    said = provenance(conn, source, ext, kind, data)
    # Verified as stored, and then read without what a purge withholds (A26).
    subject, data = as_read(conn, source, ext, kind, subject, data)
    return {"handle": handle, "kind": kind, "provenance": said,
            "verified": recomputed == stored_sha and content_ok,
            "signal_sha256_ok": recomputed == stored_sha, "content_status": loaded.status,
            "record": {"source": source, "external_id": ext, "kind": kind,
                       "occurred_at": occurred, "subject": subject, "payload": data},
            "content": loaded.rendered if loaded.status == "ok" else None,
            "original": handle}


def _version(conn: sqlite3.Connection, rid: str, version: int) -> dict:
    from olo.ledger import get_all_versions, version_view
    found = [v for v in version_view(get_all_versions(conn, rid)) if v["version"] == version]
    if not found:
        raise UnknownHandle(f"ledger:{rid}:v{version}")
    return found[0]


def _provider_key(conn: sqlite3.Connection, rid: str):
    key = conn.execute("SELECT provider_key FROM provider_records WHERE id=?", (rid,)).fetchone()
    return key[0] if key else None


def _read_version(conn: sqlite3.Connection, rid: str, version: int) -> dict:
    v = _version(conn, rid, version)
    record = {k: v[k] for k in v if k != "holder_before"}
    return {"handle": f"ledger:{rid}:v{version}", "kind": "provider_record",
            "provenance": PROVIDER_STATE, "verified": True,
            "record": {**record, "record_id": rid, "provider_key": _provider_key(conn, rid)},
            "original": _version_original(conn, rid, v)}


def _read_ended(conn: sqlite3.Connection, rid: str, version: int) -> dict:
    """An ended association: the record, the provider time and that it ended — nothing of the
    counterparty that followed (Fable's ended-marker contract)."""
    from olo.ledger import COUNTERPARTY_CHANGED
    handle = f"ledger:{rid}:v{version}:ended"
    v = _version(conn, rid, version)
    if v["change"] != COUNTERPARTY_CHANGED or not v["holder_before"]:
        raise UnknownHandle(handle)
    return {"handle": handle, "kind": "provider_record.association_ended",
            "provenance": PROVIDER_STATE, "verified": True,
            "record": {"record_id": rid, "provider_key": _provider_key(conn, rid),
                       "version": version, "occurred_at": v["occurred_at"],
                       "association": "ended"},
            "original": handle}
