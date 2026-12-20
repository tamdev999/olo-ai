"""olo/waits/policy.py — the retry policy, as a versioned record the owner approved (A19).

The values live in the record, not in code.  With no approved policy in force no attempt is
scheduled and no wait ends: each stays waiting, and health says why.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

__all__ = ["PolicyRefused", "RetryPolicy", "approve_policy", "policy_in_force"]


class PolicyRefused(ValueError):
    """A retry policy was refused; nothing was written."""


def _seconds(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


@dataclass(frozen=True)
class RetryPolicy:
    #: The least seconds after each definite absence before the next counted attempt.  One more
    #: absence than there are steps is the ceiling.
    steps: tuple[int, ...]
    #: The least seconds between the first definite absence and the end of the wait.
    minimum_elapsed: int
    #: The seconds without a relevant change after which an event-driven wait ends (A18).
    quiet_period: int
    version: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "steps", tuple(self.steps))
        if not self.steps or not all(_seconds(s) for s in (
                *self.steps, self.minimum_elapsed, self.quiet_period)):
            raise PolicyRefused("a retry policy is whole, positive seconds")
        if list(self.steps) != sorted(self.steps):
            raise PolicyRefused("a retry schedule lengthens (A7)")

    @property
    def ceiling(self) -> int:
        """The definite absences that end a wait, once ``minimum_elapsed`` has passed."""
        return len(self.steps) + 1

    @property
    def least(self) -> timedelta:
        return timedelta(seconds=self.minimum_elapsed)

    @property
    def quiet(self) -> timedelta:
        return timedelta(seconds=self.quiet_period)


def approve_policy(conn: sqlite3.Connection, p: RetryPolicy, *, approved_by: str, approval: str,
                   now: str) -> RetryPolicy:
    """Put *p* in force as the owner approved it, as a new version, at the instant *now*."""
    from olo.memory.schema import checked_instant, write_transaction
    from olo.memory.vault import VaultRefused, owner_approval
    if not checked_instant(now):
        raise PolicyRefused("an approval is recorded at an instant with its offset")
    with write_transaction(conn, "wait_policy"):
        try:
            owner = owner_approval(conn, approved_by, approval, "a retry policy")
        except VaultRefused as exc:
            raise PolicyRefused(str(exc)) from None
        conn.execute("INSERT INTO wait_policies (steps, minimum_elapsed, quiet_period,"
                     " approved_by, approval, approved_at) VALUES (?,?,?,?,?,?)",
                     (json.dumps(list(p.steps)), p.minimum_elapsed, p.quiet_period, owner,
                      approval.strip(), now))
    return policy_in_force(conn)


def policy_in_force(conn: sqlite3.Connection) -> Optional[RetryPolicy]:
    row = conn.execute("SELECT steps, minimum_elapsed, quiet_period, version FROM wait_policies"
                       " ORDER BY version DESC LIMIT 1").fetchone()
    return RetryPolicy(tuple(json.loads(row[0])), row[1], row[2], row[3]) if row else None
