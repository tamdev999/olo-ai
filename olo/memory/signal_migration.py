"""Canonical signal identity in olo.db (Fable, F8): every stored reference to a signal is
``sig:<source>:<external_id>`` (olo.signals.signal_handle), because two sources may share an
external id and a reference naming the external id alone could open the wrong one.

``migrate_signal_references`` rewrites, in one transaction, the references written before the
canonical form:

  ===========================================  ==========================================
  stored reference                             authoritative associated source
  ===========================================  ==========================================
  ``owner_fact_versions.source_handle``        none
  ``business_commitment_versions.source_handle``  none
  ``outcome_records.source_handle``            none
  ``business_profile_versions.source_handle``  none
  ``provider_record_versions.notes``           the source of the signal recorded on that
                                               record version (``signal_resolution``)
  ===========================================  ==========================================

1. A reference whose associated source names a stored signal with its external id takes that
   source.
2. Otherwise its external id is looked up: exactly one stored signal makes it canonical.
3. None, or several (two sources share the id): it becomes ``legacy:sig:<external id>`` — the
   original kept verbatim after the marker.  No reader opens it, it authorises no owner fact
   and establishes no provenance, and health reports it.  Nothing is guessed.

A reference that already names a stored signal canonically is left alone, so a second run
changes nothing.  Signals and authored content are never touched.  Each run that changed
something records its counts in ``signal_reference_migrations``; any error rolls the whole
migration back.  The Hindsight documents under the old identifiers are retired by the
projection's normal retirement (olo.projection._retire), and the canonical ones retained.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Optional

from olo.signals import LEGACY_SIGNAL_PREFIX, SIGNAL_HANDLE_PREFIX, signal_handle

__all__ = ["REFERENCE_COLUMNS", "migrate_signal_references", "resolve_reference",
           "unresolved_references"]

#: Every stored column that may hold a signal reference: (table, key columns, column).
REFERENCE_COLUMNS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("owner_fact_versions", ("id",), "source_handle"),
    ("business_commitment_versions", ("id",), "source_handle"),
    ("outcome_records", ("id",), "source_handle"),
    ("business_profile_versions", ("id",), "source_handle"),
    ("provider_record_versions", ("id", "record_id", "version"), "notes"),
)

_DDL = """CREATE TABLE IF NOT EXISTS signal_reference_migrations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    migrated_at  TEXT NOT NULL,
    rewritten    INTEGER NOT NULL,
    unresolved   INTEGER NOT NULL,
    detail       TEXT NOT NULL
)"""


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _exists(conn: sqlite3.Connection, source: str, external_id: str) -> bool:
    return conn.execute("SELECT 1 FROM signals WHERE source=? AND external_id=?",
                        (source, external_id)).fetchone() is not None


def resolve_reference(conn: sqlite3.Connection, ref: str,
                      associated: tuple[str, ...] = ()) -> Optional[str]:
    """The canonical handle a stored signal reference names, or None when it names no single
    stored signal.  *associated*: the sources an authoritative association gives it.  Used by
    the migrations only — no production reader resolves an external id alone."""
    from olo.store import signal_by_handle
    if not ref.startswith(SIGNAL_HANDLE_PREFIX):
        return None
    if signal_by_handle(conn, ref) is not None:
        return ref                                         # already canonical
    external_id = ref[len(SIGNAL_HANDLE_PREFIX):]
    if not external_id:
        return None
    named = [s for s in associated if _exists(conn, s, external_id)]
    if len(set(named)) == 1:
        return signal_handle(named[0], external_id)
    rows = conn.execute("SELECT source FROM signals WHERE external_id=?",
                        (external_id,)).fetchall()
    return signal_handle(rows[0][0], external_id) if len(rows) == 1 else None


def _associated(conn: sqlite3.Connection, table: str, keys: dict) -> tuple[str, ...]:
    """The sources an authoritative association gives a reference: a provider-record version's
    recorded signal (``signal_resolution`` names the record and version it produced)."""
    if table != "provider_record_versions" or "signal_resolution" not in _tables(conn):
        return ()
    return tuple(r[0] for r in conn.execute(
        "SELECT DISTINCT source FROM signal_resolution WHERE commitment_id=?"
        " AND commitment_version=?", (keys["record_id"], keys["version"])))


def migrate_signal_references(conn: sqlite3.Connection, *, now: Optional[str] = None,
                              _fault: Optional[Callable[[str], None]] = None) -> dict:
    """Rewrite every stored signal reference to its canonical form (see module); returns the
    counts per column (``rewritten``, ``unresolved``).  One transaction; idempotent."""
    present = _tables(conn)
    report: dict = {"rewritten": 0, "unresolved": 0, "columns": {}}
    if "signals" not in present:
        return report
    conn.execute("SAVEPOINT signal_references")
    try:
        conn.execute(_DDL)
        for table, key_columns, column in REFERENCE_COLUMNS:
            if table not in present:
                continue
            counts = {"rewritten": 0, "unresolved": 0}
            rows = conn.execute(
                f"SELECT {', '.join(key_columns)}, {column} FROM {table}"
                f" WHERE {column} LIKE 'sig:%'").fetchall()
            for row in rows:
                keys = dict(zip(key_columns, tuple(row)[:-1]))
                ref = tuple(row)[-1]
                canonical = resolve_reference(conn, ref, _associated(conn, table, keys))
                if canonical == ref:
                    continue
                new = canonical or LEGACY_SIGNAL_PREFIX + ref[len(SIGNAL_HANDLE_PREFIX):]
                conn.execute(f"UPDATE {table} SET {column}=? WHERE {key_columns[0]}=?",
                             (new, keys[key_columns[0]]))
                counts["rewritten" if canonical else "unresolved"] += 1
            if _fault:
                _fault(f"after {table}")
            if any(counts.values()):
                report["columns"][f"{table}.{column}"] = counts
                report["rewritten"] += counts["rewritten"]
                report["unresolved"] += counts["unresolved"]
        if report["rewritten"] or report["unresolved"]:
            conn.execute(
                "INSERT INTO signal_reference_migrations (migrated_at, rewritten, unresolved,"
                " detail) VALUES (?,?,?,?)",
                (now or datetime.now(UTC).isoformat(), report["rewritten"], report["unresolved"],
                 json.dumps(report["columns"], sort_keys=True)))
    except BaseException:
        conn.execute("ROLLBACK TO signal_references")
        conn.execute("RELEASE signal_references")
        raise
    conn.execute("RELEASE signal_references")
    return report


def unresolved_references(conn: sqlite3.Connection) -> dict[str, int]:
    """Stored references kept in the legacy form, per column (health reports them)."""
    present = _tables(conn)
    out: dict[str, int] = {}
    for table, _, column in REFERENCE_COLUMNS:
        if table in present:
            n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} LIKE ?",
                             (LEGACY_SIGNAL_PREFIX + "%",)).fetchone()[0]
            if n:
                out[f"{table}.{column}"] = n
    return out
