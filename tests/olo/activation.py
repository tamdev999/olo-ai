"""The owner's approvals a synthetic business needs before discovery decides anything: each source's
activation boundary (Fable's A1) and, for the tests of missing information, the retry policy
(A19)."""
from __future__ import annotations

import sqlite3

from olo.boundary import approve
from olo.memory.vault import bind_owner, owner_identity
from olo.waits import RetryPolicy, approve_policy

OWNER_ID = "owner@shop.example"
#: Before every synthetic message: all of them are work, as they were before boundaries existed.
BEGINNING = "2000-01-01T00:00:00+00:00"
AT = "2024-01-01T00:00:00+00:00"
MINUTE, HOUR, DAY = 60, 3600, 86400
#: A19's approved values.
A19 = RetryPolicy((MINUTE, 6 * MINUTE, 6 * HOUR, 6 * DAY), 6 * DAY, 6 * DAY)


def owner(conn: sqlite3.Connection) -> str:
    found = owner_identity(conn)
    return found or bind_owner(conn, OWNER_ID, verified_via="test", now=AT)


def activate(conn: sqlite3.Connection, *sources: str, at: str = BEGINNING, now: str = AT) -> None:
    for source in sources:
        approve(conn, source, at, approved_by=owner(conn), approval="test", now=now)


def use_policy(conn: sqlite3.Connection, policy: RetryPolicy = A19) -> RetryPolicy:
    return approve_policy(conn, policy, approved_by=owner(conn), approval="test", now=AT)
