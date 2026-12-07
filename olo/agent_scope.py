"""olo/agent_scope.py — a triggered turn answers one customer's one request (M4 review F3).

The agent trigger (olo.agent_trigger) starts the business agent on one customer's new request.
Before the turn it writes the turn's scope, ``turn_scope.json`` in the profile's Olo home,
and removes it after; until the scope's ``until`` passes, the agent's tools answer only that
customer (``olo_customer_context``) and propose only for that commitment (the three proposal
tools).  An email that tells the agent to read another customer's brief, or to propose for
another commitment, is refused by the tool, not left to the prompt.  The agent cannot change
the scope: its tools are Olo's four and none writes a file.

A scope that cannot be read refuses everything until it expires or the trigger rewrites it.

No side effects at import time.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Optional

__all__ = ["active", "held", "refusal", "scope_path"]

_UNREADABLE = {"contact_id": "", "commitment_id": "", "until": ""}


def scope_path() -> Path:
    from olo.paths import olo_home

    return olo_home() / "turn_scope.json"


@contextmanager
def held(contact_id: str, commitment_id: str, until: datetime) -> Iterator[None]:
    """The turn's scope, written (0600) for the body of the ``with`` and removed after."""
    path = scope_path()
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"contact_id": contact_id, "commitment_id": commitment_id,
                   "until": until.astimezone(UTC).isoformat()}, fh)
    os.replace(tmp, path)
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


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
    except (ValueError, KeyError, TypeError):
        return _UNREADABLE
    return scope if until > now else None


def active(now: Optional[datetime] = None) -> bool:
    """A triggered turn's scope is in force."""
    return _current(now or datetime.now(UTC)) is not None


def refusal(*, contact_id: Optional[str] = None, commitment_id: Optional[str] = None,
            now: Optional[datetime] = None) -> str:
    """Why a tool call falls outside the triggered turn in progress, or ""."""
    scope = _current(now or datetime.now(UTC))
    if scope is None:
        return ""
    if contact_id is not None and contact_id != scope.get("contact_id"):
        return (f"this turn answers the request of customer {scope.get('contact_id')} only;"
                " nothing about another customer is read or proposed")
    if commitment_id is not None and commitment_id != scope.get("commitment_id"):
        return (f"this turn proposes for commitment {scope.get('commitment_id')} only, the"
                " one its customer's request is about")
    return ""
