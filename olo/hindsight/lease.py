"""olo.hindsight.lease — one projection lease per business, covering both of its banks (Fable F1).

The lease is the existing source lease (``olo.store.acquire_run`` / ``renew_lease`` /
``finish_run``: the same ``source_leases`` row and ``ingest_runs`` run), keyed by the business
instead of a source: ``projection:<business id>``.  One lease and not one per bank, because the
two banks share one budget: two banks projecting at once could each pass the same budget check.

Everything that changes either bank or its bookkeeping in olo.db holds it: the scheduled
projection stage (both banks, olo.projection.run_business_projection), and the manual
``reconcile``, ``retry`` and ``setup`` commands.  A scheduled run that finds it held skips
projection and reports busy, not failed; a manual command reports busy and exits.  Ingestion is
untouched: each source keeps its own lease, so Gmail and Calendar still ingest concurrently.

Fencing.  ``FencedClient`` renews the lease before every Hindsight call it makes.  A renewal that
finds the lease expired or taken by another holder raises ``LeaseLost``, so a former holder stops
before its next call and can never submit, delete, cancel or trigger anything while another holder
works.  Its bookkeeping is fenced the same way: every write to olo.db a holder makes for either
bank opens its transaction with ``begin_held``, which renews the lease inside that transaction, so
a former holder's write raises ``LeaseLost`` and is rolled back before it changes anything.
``LeaseLost`` is never caught as an ordinary failure: it ends the holder's run, which records no
failure of the work it was doing (the successor owns that work now).  A holder whose lease was
taken while it ran does not report success on release either: ``projection_lease`` raises
``LeaseLost`` when the run it finishes was already abandoned to a successor.  A renewal grants a full ``ttl`` from that moment, so the guarantee holds while a single
Hindsight call (with its retries) is shorter than the lease's ``ttl``: a client that declares its
worst-case call time (``request_bound_s``, olo.hindsight.client) must declare one shorter than
the ``ttl``, or it is refused.  The default (30 s timeout) bounds a call at about 64 s against a
900 s lease.  A process that dies
leaves the lease to expire after ``ttl``; the next holder marks that run abandoned and starts
over (the projection is resumable: its outbox and operations table carry the state).
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from olo.store import (
    DEFAULT_LEASE_TTL,
    LeaseLost,
    SourceBusy,
    acquire_run,
    finish_run,
    renew_lease,
    utc_now,
)

__all__ = ["FencedClient", "ProjectionBusy", "ProjectionLease", "begin_held", "lease_key",
           "projection_lease"]

PREFIX = "projection:"


class ProjectionBusy(Exception):
    """Another holder has this business's projection lease."""


def lease_key(conn: sqlite3.Connection) -> str:
    """The business's projection lease key (one olo.db holds one business)."""
    row = conn.execute("SELECT value FROM olo_bindings WHERE name='business_id'").fetchone()
    return PREFIX + (row[0] if row else "unbound")


@dataclass
class ProjectionLease:
    conn: sqlite3.Connection
    key: str
    run_id: str
    clock: Callable[[], datetime]
    ttl: int
    acquired_at: str
    #: The last hindsight_operations row when the lease was acquired: the holder's run caps
    #: count the operations recorded after it.
    ops_mark: int = 0

    def hold(self) -> None:
        """Renew the lease; raises LeaseLost when it expired or another holder has it."""
        if not self.conn.in_transaction:
            renew_lease(self.key, self.run_id, self.conn, clock=self.clock, ttl=self.ttl)
            return
        # Inside the caller's write transaction: the same check and renewal, in it.
        from datetime import UTC
        from olo.signals import format_utc
        now = self.clock()
        row = self.conn.execute("SELECT run_id, expires_at FROM source_leases WHERE source=?",
                                (self.key,)).fetchone()
        if row is None or row[0] != self.run_id or datetime.fromisoformat(row[1]) <= now:
            raise LeaseLost(f"projection lease {self.key!r} no longer belongs to {self.run_id!r}")
        self.conn.execute("UPDATE source_leases SET expires_at=? WHERE source=?", (format_utc(
            datetime.fromtimestamp(now.timestamp() + self.ttl, tz=UTC)), self.key))


def begin_held(conn: sqlite3.Connection, lease: ProjectionLease | None) -> None:
    """Open a write transaction (``BEGIN IMMEDIATE``) and, when a projection *lease* is held,
    renew it inside that transaction: a holder whose lease expired or was taken raises
    ``LeaseLost`` with the transaction rolled back, before it writes anything."""
    conn.execute("BEGIN IMMEDIATE")
    if lease is None:
        return
    try:
        lease.hold()
    except BaseException:
        conn.execute("ROLLBACK")
        raise


@contextmanager
def projection_lease(conn: sqlite3.Connection, owner: str, *,
                     clock: Callable[[], datetime] = utc_now,
                     ttl: int = DEFAULT_LEASE_TTL) -> Iterator[ProjectionLease]:
    """Hold the business's projection lease for the block; raises ProjectionBusy when another
    holder has it.  Released on exit, whatever happens (an expired lease is simply not ours); a
    block that ends normally after a successor took the lease raises LeaseLost instead of
    reporting success."""
    from olo.signals import format_utc
    key = lease_key(conn)
    acquired = format_utc(clock())
    try:
        run_id = acquire_run(key, owner, conn, clock=clock, ttl=ttl)
    except SourceBusy as exc:
        raise ProjectionBusy(str(exc)) from None
    mark = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM hindsight_operations").fetchone()[0]
    lease = ProjectionLease(conn, key, run_id, clock, ttl, acquired, mark)
    try:
        yield lease
    except BaseException as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        finish_run(key, run_id, "failed", conn, clock=clock,
                   error=f"{type(exc).__name__}: {exc}"[:300])
        raise
    if not finish_run(key, run_id, "succeeded", conn, clock=clock):
        raise LeaseLost(f"projection lease {key!r} was taken from {run_id!r} before it finished")


class FencedClient:
    """A Hindsight client whose every call first renews the projection lease (see module)."""

    def __init__(self, client: Any, lease: ProjectionLease) -> None:
        # Test doubles make no network request and declare no bound.
        bound = getattr(client, "request_bound_s", 0.0)
        if bound >= lease.ttl:
            raise ValueError(f"a Hindsight call may take {bound:.0f}s, not shorter than the "
                             f"projection lease's {lease.ttl}s: a holder could outlive its lease "
                             f"mid-call (lower the Hindsight timeout)")
        self._client = client
        self._lease = lease

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def fenced(*args: Any, **kwargs: Any) -> Any:
            self._lease.hold()
            return attr(*args, **kwargs)
        return fenced
