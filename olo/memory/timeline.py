"""The exact retrieval path (§5, "Two retrieval paths"): a counterparty's complete timeline, read
from olo.db, and any original by its handle.

``timeline(conn, contact_id)`` lists, oldest first, everything olo.db holds for one counterparty:

  ===========================  ================================================  ================
  handle                       entry                                             provenance
  ===========================  ================================================  ================
  ``sig:<signal id>``          a stored signal verified as theirs                as stored
                                                                                 (provenance.signal_provenance)
  ``ledger:<id>:v<n>``         a provider-record version while they held it,     provider_state
                               and the version that moved the record to or
                               from them
  ``bc:<id>:v<n>``             a version of a business commitment to them        derived
  ``outcome:<id>``             an outcome of an action for them                  derived
  ``fact:<id>:v<n>``           a version of an owner fact scoped to them         owner_stated
  ===========================  ================================================  ================

Every entry names its ``original``: the handle of the source it came from, which
``read_handle`` opens (a signal for a provider-record version, a commitment and an outcome; the
vault record for a fact stated to Olo directly).  ``read_handle`` returns the complete stored
record; a signal's stored hash and its content blob's hash are recomputed and must match
(``verified``), and a mismatch is reported, never repaired.  Nothing here is semantic: the same
database gives the same timeline every time.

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
from typing import Optional

from olo.memory.provenance import DERIVED, OWNER_STATED, PROVIDER_STATE, signal_provenance

__all__ = ["Entry", "UnknownHandle", "read_handle", "timeline"]

_HANDLE = re.compile(  # technical: Olo's own handle grammar
    r"(?P<sig>sig:(?P<sid>.+))"
    r"|(?P<ledger>ledger:(?P<rid>[^:]+):v(?P<rv>\d+))"
    r"|(?P<bc>bc:(?P<cid>[^:]+):v(?P<cv>\d+))"
    r"|(?P<outcome>outcome:(?P<oid>[^:]+))"
    r"|(?P<fact>fact:(?P<fid>[^:]+):v(?P<fv>\d+))"
    r"|(?P<biz>bizoutcome:(?P<bref>[0-9a-f]{32}))")


class UnknownHandle(LookupError):
    """No stored record has this handle."""


@dataclass(frozen=True)
class Entry:
    handle: str
    kind: str
    occurred_at: str
    provenance: str
    summary: str
    original: str


def _version_original(conn: sqlite3.Connection, rid: str, version: int, notes: str) -> str:
    row = conn.execute("SELECT signal_id FROM signal_resolution WHERE commitment_id=?"
                       " AND commitment_version=? ORDER BY signal_id LIMIT 1",
                       (rid, version)).fetchone()
    if row:
        return f"sig:{row[0]}"
    return notes if notes.startswith("sig:") else ""


def timeline(conn: sqlite3.Connection, contact_id: str) -> list[Entry]:
    """Everything olo.db holds for *contact_id*, oldest first (see module)."""
    entries: list[Entry] = []
    for ext, kind, occurred, subject, payload in conn.execute(
            "SELECT s.external_id, s.kind, s.occurred_at, s.subject, s.payload FROM signals s"
            " JOIN signal_resolution sr ON sr.signal_id = s.external_id AND sr.source = s.source"
            " WHERE sr.identity_status='resolved' AND sr.contact_id=?", (contact_id,)):
        data = json.loads(payload) if isinstance(payload, str) else dict(payload)
        entries.append(Entry(f"sig:{ext}", kind, occurred, signal_provenance(kind, data),
                             subject or kind, f"sig:{ext}"))
    entries += _provider_entries(conn, contact_id)
    for (cid,) in conn.execute("SELECT id FROM business_commitments WHERE contact_id=?",
                               (contact_id,)):
        from olo.memory.business_commitments import commitment_history
        for v in commitment_history(conn, cid):
            entries.append(Entry(f"bc:{cid}:v{v.version}", "business_commitment", v.recorded_at,
                                 DERIVED, f"{v.status}: {v.promise}", v.source_handle))
    from olo.memory.outcomes import outcomes_of
    for o in outcomes_of(conn, contact_id):
        entries.append(Entry(f"outcome:{o.id}", "outcome", o.decided_at, DERIVED,
                             f"{o.action_type}: {o.decision}", o.source_handle))
    for fid, n, status, stated, source in conn.execute(
            "SELECT fact_id, version, status, stated_at, source_handle FROM owner_fact_versions"
            " WHERE scope_contact_id=?", (contact_id,)):
        handle = f"fact:{fid}:v{n}"
        entries.append(Entry(handle, "owner_fact", stated, OWNER_STATED, status,
                             source if source.startswith("sig:") else handle))
    return sorted(entries, key=lambda e: (_utc(e.occurred_at), e.handle))


def _provider_entries(conn: sqlite3.Connection, contact_id: str) -> list[Entry]:
    """The versions of each provider record this counterparty held, and the version that moved
    the record away from them (their history ends there)."""
    from olo.ledger import COUNTERPARTY_CHANGED, get_all_versions
    out = []
    for (rid,) in conn.execute(
            "SELECT DISTINCT record_id FROM provider_record_versions WHERE contact_id=?"
            " ORDER BY record_id", (contact_id,)):
        holder: Optional[str] = None
        for v in get_all_versions(conn, rid):
            left_them = v["change"] == COUNTERPARTY_CHANGED and holder == contact_id
            if v["contact_id"] == contact_id or left_them:
                out.append(Entry(
                    f"ledger:{rid}:v{v['version']}", "provider_record", v["occurred_at"],
                    PROVIDER_STATE, f"{v['change']} {v['slot_date'] or ''}".strip(),
                    _version_original(conn, rid, v["version"], v["notes"] or "")))
            holder = v["contact_id"]
    return out


def _utc(value: str) -> str:
    from datetime import UTC, datetime
    try:
        return datetime.fromisoformat(value).astimezone(UTC).isoformat()
    except ValueError:
        return value


# ── Read by handle ───────────────────────────────────────────────────────────

def read_handle(conn: sqlite3.Connection, handle: str) -> dict:
    """The complete stored record a handle names; raises UnknownHandle."""
    m = _HANDLE.fullmatch(handle or "")
    if m is None:
        raise UnknownHandle(handle)
    if m["sig"]:
        return _read_signal(conn, m["sid"])
    if m["ledger"]:
        return _read_version(conn, m["rid"], int(m["rv"]))
    if m["bc"]:
        from olo.memory.business_commitments import commitment_history
        found = [v for v in commitment_history(conn, m["cid"]) if v.version == int(m["cv"])]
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
    if m["outcome"]:
        from olo.memory.outcomes import outcomes_of
        found = outcomes_of(conn, outcome_id=m["oid"])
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


def _read_signal(conn: sqlite3.Connection, external_id: str) -> dict:
    from olo.blobs import get_blob_raw
    from olo.signal_content import load_content
    from olo.signals import canonical_json
    row = conn.execute(
        "SELECT source, external_id, kind, occurred_at, subject, payload, content_sha256,"
        " schema_version FROM signals WHERE external_id=?", (external_id,)).fetchone()
    if row is None:
        raise UnknownHandle(f"sig:{external_id}")
    source, ext, kind, occurred, subject, payload, stored_sha, schema = tuple(row)
    data = json.loads(payload) if isinstance(payload, str) else dict(payload)
    recomputed = hashlib.sha256(canonical_json({
        "schema_version": schema, "source": source, "external_id": ext, "kind": kind,
        "occurred_at": occurred, "subject": subject, "payload": data}).encode()).hexdigest()
    loaded = load_content(data, lambda sha: get_blob_raw(source, sha, conn))
    content_ok = loaded.status in ("ok", "no_ref")
    return {"handle": f"sig:{ext}", "kind": kind, "provenance": signal_provenance(kind, data),
            "verified": recomputed == stored_sha and content_ok,
            "signal_sha256_ok": recomputed == stored_sha, "content_status": loaded.status,
            "record": {"source": source, "external_id": ext, "kind": kind,
                       "occurred_at": occurred, "subject": subject, "payload": data},
            "content": loaded.rendered if loaded.status == "ok" else None,
            "original": f"sig:{ext}"}


def _read_version(conn: sqlite3.Connection, rid: str, version: int) -> dict:
    from olo.ledger import get_all_versions
    found = [v for v in get_all_versions(conn, rid) if v["version"] == version]
    if not found:
        raise UnknownHandle(f"ledger:{rid}:v{version}")
    key = conn.execute("SELECT provider_key FROM provider_records WHERE id=?", (rid,)).fetchone()
    return {"handle": f"ledger:{rid}:v{version}", "kind": "provider_record",
            "provenance": PROVIDER_STATE, "verified": True,
            "record": {**found[0], "record_id": rid, "provider_key": key[0] if key else None},
            "original": _version_original(conn, rid, version, found[0]["notes"] or "")}
