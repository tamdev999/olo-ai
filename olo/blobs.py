"""olo/blobs.py — reading a stored content blob (``content_blobs``, written by ``olo.store``).

Kept apart from ``olo.store`` because it needs nothing but sqlite3: the executor, which runs
``python -I -S`` from a copy of the ``olo`` package alone (``olo.executor.install``), reads an
event's full resource and a request's email through it, and ``olo.store`` imports Hermes.
"""

from __future__ import annotations

import sqlite3
import zlib
from typing import Optional


def _reconciled(conn: sqlite3.Connection) -> bool:
    """No copy of purged content can be stored here (A25): no purge is recorded, or a
    reconciliation (olo.purges) has completed."""
    def recorded(table: str, where: str = "1") -> bool:
        there = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                             (table,)).fetchone()
        return there is not None and conn.execute(
            f"SELECT 1 FROM {table} WHERE {where} LIMIT 1").fetchone() is not None
    return (recorded("purge_reconciliation")
            or not recorded("audit_events", "action='content.purged'"))


def get_blob_raw(source: str, sha256: str, conn: sqlite3.Connection) -> Optional[bytes]:
    """Return the uncompressed bytes of a stored blob, or None.

    *source* is required; there is no cross-source read.  A database that records a purge and has
    never been reconciled with it gives nothing: a reader that cannot reconcile it (the executor
    and the preparation agent open it read-only) may come first.
    """
    raw = read_blob(source, sha256, conn)
    return raw if raw is not None and _reconciled(conn) else None


def read_blob(source: str, sha256: str, conn: sqlite3.Connection) -> Optional[bytes]:
    """The stored bytes themselves, for the reconciliation."""
    row = conn.execute(
        "SELECT encoding, data FROM content_blobs WHERE source=? AND sha256=?",
        (source, sha256),
    ).fetchone()
    if row is None:
        return None
    encoding, data = row[0], row[1]
    if encoding == "zlib":
        return zlib.decompress(data)
    return bytes(data)
