"""olo/agent_scope.py — a triggered turn answers one customer's one request (M4 review F3).

The agent trigger (olo.agent_trigger) starts the business agent on one customer's new request.
Before the turn it writes the turn's scope, ``turn_scope.json`` in the profile's Olo home; until
the scope's ``until`` passes, the agent's tools answer only that customer
(``olo_customer_context``) and propose only for that commitment (the three proposal tools).  An
email that tells the agent to read another customer's brief, or to propose for another
commitment, is refused by the tool, not left to the prompt.  The agent cannot change the scope:
its tools are Olo's four and none writes a file.

The gateway runs the turn, and killing its client does not end it (``agent.run_budget_seconds``
does).  So the scope stays in force for the whole turn: it is removed early only when the
client saw the gateway finish the turn (``Held.ended``); otherwise it lasts as long as the
trigger holds it for, past the gateway's own bound on the turn.  One triggered turn holds the scope at a
time: ``held`` locks it for the turn, and first waits out a scope an earlier turn left in force.

A scope that cannot be read refuses everything until the trigger rewrites it.

No side effects at import time.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Optional

__all__ = ["Held", "active", "held", "refusal", "run_id", "scope_path"]

#: A scope file that cannot be read: in force, and matching nothing.
_UNREADABLE: dict = {}


def scope_path() -> Path:
    from olo.paths import olo_home

    return olo_home() / "turn_scope.json"


class Held:
    """The scope of the turn in progress; ``ended()`` once its client saw the turn finish."""

    def __init__(self) -> None:
        self.finished = False

    def ended(self) -> None:
        self.finished = True


def _utcnow() -> datetime:
    return datetime.now(UTC)


@contextmanager
def held(contact_id: str, commitment_id: str, lasts: timedelta, *, run: str = "",
         clock: Callable[[], datetime] = _utcnow,
         sleep: Callable[[float], None] = time.sleep) -> Iterator[Held]:
    """The turn's scope, written (0600) for the body of the ``with`` and in force for *lasts*
    from when it is written, unless the body calls ``ended()`` first.  *run* names the
    context-first run the turn is (``olo.context_first.runs``), "" for none."""
    import fcntl

    path = scope_path()
    with open(path.with_suffix(".lock"), "a", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)   # one triggered turn at a time
        _wait_out(clock, sleep)
        until = clock() + lasts
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"contact_id": contact_id, "commitment_id": commitment_id,
                       "until": until.astimezone(UTC).isoformat()}
                      | ({"run_id": run} if run else {}), fh)
        os.replace(tmp, path)
        turn = Held()
        try:
            yield turn
        finally:
            if turn.finished:
                path.unlink(missing_ok=True)


def _wait_out(clock: Callable[[], datetime], sleep: Callable[[float], None]) -> None:
    """Wait until no earlier turn's scope is in force (its gateway may still be running it); an
    unreadable one is no turn's and is replaced."""
    while True:
        now = clock()
        scope = _current(now)
        if scope is None or scope is _UNREADABLE:
            return
        sleep(max(0.0, min(5.0, (datetime.fromisoformat(scope["until"]) - now).total_seconds())))


def _current(now: datetime) -> Optional[dict]:
    try:
        raw = scope_path().read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return _UNREADABLE
    try:
        scope = json.loads(raw)
        until = datetime.fromisoformat(scope["until"])
        if until.tzinfo is None or not all(isinstance(scope[k], str) and scope[k]
                                           for k in ("contact_id", "commitment_id")):
            return _UNREADABLE
    except (ValueError, KeyError, TypeError):
        return _UNREADABLE
    return scope if until > now else None


def run_id(now: Optional[datetime] = None) -> str:
    """The context-first run the triggered turn in progress is, or "" (no turn, an unreadable
    scope, or a turn that is not one)."""
    scope = _current(now or datetime.now(UTC))
    if scope is None or scope is _UNREADABLE:
        return ""
    run = scope.get("run_id")
    return run if isinstance(run, str) else ""


def active(now: Optional[datetime] = None) -> bool:
    """A triggered turn's scope is in force."""
    return _current(now or datetime.now(UTC)) is not None


def refusal(*, contact_id: Optional[str] = None, commitment_id: Optional[str] = None,
            now: Optional[datetime] = None) -> str:
    """Why a tool call falls outside the triggered turn in progress, or ""."""
    scope = _current(now or datetime.now(UTC))
    if scope is None:
        return ""
    if scope is _UNREADABLE:
        return ("this turn's scope cannot be read: nothing is read or proposed until the"
                " trigger rewrites it")
    if contact_id is not None and contact_id != scope["contact_id"]:
        return (f"this turn answers the request of customer {scope['contact_id']} only;"
                " nothing about another customer is read or proposed")
    if commitment_id is not None and commitment_id != scope["commitment_id"]:
        return (f"this turn proposes for commitment {scope['commitment_id']} only, the"
                " one its customer's request is about")
    return ""
