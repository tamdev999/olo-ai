"""olo/requeue.py — give permanently failed work another chance, on purpose.

A Hindsight document whose retains failed ``max_attempts_per_doc`` times stops retrying on its
own (olo.health counts it as needing an operator).  After fixing the cause (a server
misconfiguration, a model outage), an operator re-queues it with ``hermes olo retry
--projection``.  Nothing is deleted: the earlier failures stay in olo.db, and every re-queue is
recorded (``hindsight_requeues``, olo.store).
"""
from __future__ import annotations

import sqlite3

__all__ = ["requeue_projection"]


def requeue_projection(conn: sqlite3.Connection, bank_id: str, now: str, *,
                       max_attempts: int = 3, lease=None) -> int:
    """Documents out of retain attempts get a fresh attempt budget.  *lease*: the projection
    lease the caller holds; the write renews it inside its own transaction, and a lost lease
    writes nothing (LeaseLost)."""
    from olo.hindsight.lease import begin_held
    from olo.projection import exhausted_documents
    docs = exhausted_documents(conn, bank_id, max_attempts)
    begin_held(conn, lease)
    conn.executemany("INSERT OR IGNORE INTO hindsight_requeues VALUES (?,?,?)",
                     [(d, bank_id, now) for d in docs])
    conn.execute("COMMIT")
    return len(docs)
