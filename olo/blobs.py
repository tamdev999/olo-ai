"""olo/blobs.py — reading a stored content blob (``content_blobs``, written by ``olo.store``).

Kept apart from ``olo.store`` because it needs nothing but sqlite3: the executor, which runs
``python -I -S`` from a copy of the ``olo`` package alone (``olo.executor.install``), reads an
event's full resource and a request's email through it, and ``olo.store`` imports Hermes.
"""

from __future__ import annotations

import sqlite3
import zlib
from typing import Optional


def get_blob_raw(source: str, sha256: str, conn: sqlite3.Connection) -> Optional[bytes]:
    """Return the uncompressed bytes of a stored blob, or None.

    *source* is required; there is no cross-source read.
    """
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
