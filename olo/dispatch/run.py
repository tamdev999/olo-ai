"""olo/dispatch/run.py — one run of the dispatcher (Fable's A51.2, A53, A54.1).

Every check that can refuse runs before the claim: the profile and its executor, the gateway's
bound on a turn, the agent's restriction to Olo's tools, then the item — its version, and that it
is still eligible — the attempts and the day's budget.  A refusal leaves no record and uses no
budget.  Then the claim, the launch, and what the launch came to.

**No launcher, no claim.**  X2 has none: a run lists the queue.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime
from typing import Optional, Protocol

from olo.agent_trigger import Settings
from olo.dispatch import claims
from olo.dispatch.claims import Claim, Refused
from olo.dispatch.queue import Queued, ineligible, queue

__all__ = ["Launcher", "NotStarted", "Run", "configured", "dispatch"]


class NotStarted(Exception):
    """The launch failed and no process was created.  A launcher raises it for nothing else: after
    any other failure the turn may be running."""


class Launcher(Protocol):
    def __call__(self, claim: Claim) -> str:
        """Start one turn; returns what identifies its process."""


@dataclass(frozen=True)
class Run:
    queue: tuple[Queued, ...]
    started: tuple[Claim, ...] = ()
    not_started: tuple[Claim, ...] = ()
    #: Item → why nothing was claimed for it; '' → why the run claimed nothing at all.
    refused: Mapping[str, str] = field(default_factory=dict)


def configured() -> Settings:
    """The dispatcher's bounds from this profile's ``olo.dispatch`` in config.yaml."""
    from hermes_cli.config import load_config_readonly
    olo = load_config_readonly().get("olo")
    raw = (olo.get("dispatch") if isinstance(olo, Mapping) else None) or {}
    if not isinstance(raw, Mapping):
        raise ValueError("olo.dispatch is not a mapping")
    unknown = sorted(set(raw) - {f.name for f in fields(Settings)})
    if unknown:
        raise ValueError("unknown olo.dispatch settings: " + ", ".join(map(str, unknown)))
    return Settings(**raw)


def _profile(settings: Settings) -> str:
    """Why this profile may start no turn at all, or ''."""
    from olo import agent_trigger
    why = agent_trigger.refusal() or agent_trigger.budget_refusal(settings)
    if why:
        return why
    beyond = agent_trigger.unrestricted()
    return "the agent is not restricted: " + "; ".join(beyond) if beyond else ""


def _moved(ledger: sqlite3.Connection, item: str, version: int) -> str:
    """Why the item may not be claimed at *version* now, or ''."""
    from olo.discovery.items import current
    now = current(ledger, item)
    if now.merged:
        return f"it is merged into {now.merged_into}"
    if now.version != version:
        return f"version {version} is not its current one, {now.version}"
    return ineligible(ledger, item)


def claim(ledger: sqlite3.Connection, store: sqlite3.Connection, item: str, version: int,
          settings: Settings, now: datetime, attempt: Optional[int] = None) -> Claim:
    """Claim one item at one version, read from the ledger as the claim is written (A51)."""
    return claims.claim(store, item, version, settings, now,
                        lambda: _moved(ledger, item, version), attempt)


def dispatch(ledger: sqlite3.Connection, store: Optional[sqlite3.Connection], settings: Settings,
             clock: Callable[[], datetime], launcher: Optional[Launcher] = None) -> Run:
    """One run.  *ledger* is only read.  With no *launcher* the queue, and nothing else."""
    waiting = tuple(queue(ledger))
    if launcher is None:
        return Run(waiting)
    why = _profile(settings)
    if why:
        return Run(waiting, refused={"": why})
    ran, failed, refused = [], [], {}
    for q in waiting:
        if len(ran) + len(failed) >= settings.runs_per_tick:
            break
        try:
            made = claim(ledger, store, q.item, q.version, settings, clock())
        except Refused as exc:
            refused[q.item] = str(exc)
            if str(exc) == claims.BUDGET:
                break
            continue
        try:
            process = launcher(made)
        except NotStarted as exc:
            claims.not_started(store, made, str(exc), clock())
            failed.append(made)
            continue
        claims.started(store, made, process, clock())
        ran.append(made)
    return Run(waiting, tuple(ran), tuple(failed), refused)
