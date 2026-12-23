"""olo/work/settings.py — the models a scheduled pass may use.

Read from the worker's own ``config.yaml``, under ``olo.models``::

    olo:
      models:
        generative: {endpoint: …, model: …, key_file: …, allowed_hosts: […], …}
        jev: {model: jev-1.16.0, key_file: …, calls_per_day: …, …}

The fields are ``GenerativeConfig``'s and ``JevConfig``'s, and every one is checked where they are.
Nothing is assumed: with no ``generative`` section no model is asked anything, and with no ``jev``
section triage decides alone.  A key is named by its file, which is read only when its section is
there and valid.

* **Jev's version** is the one this build is pinned to; any other is refused.  With no approved
  threshold set in force for it — and nothing puts one in force — Jev dismisses nothing (U3).
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Optional, TypeVar

from olo.discovery.deciders import ModelWriter, model_judge
from olo.discovery.passes import Judge, Writer
from olo.models import (
    GenerativeClient,
    GenerativeConfig,
    JevClient,
    JevConfig,
    Ledger,
    ModelError,
    OverBudget,
    Unavailable,
)
from olo.models.generative import Completion
from olo.models.jev import JevAnswer
from olo.models.shapes import Shape
from olo.models.transport import Denied
from olo.promises import PromiseWriter, model_promise_writer

__all__ = ["BUDGET", "CONSECUTIVE", "JEV_VERSION", "OWN", "REPEAT_BUDGET", "SERVICE", "Models",
           "Watched", "WatchedGenerative", "WatchedJev", "configured", "models_from"]

JEV_VERSION = "jev-1.16.0"
GENERATIVE, JEV = "generative", "jev"


#: Why a request got no usable answer: the service, the day's budget, or the request itself.
SERVICE, BUDGET, OWN = "service", "budget", "own"
#: Failures in a row after which a pass stops asking Jev, or the generative service for a kind of
#: work (A57.4, A57.6.6).
CONSECUTIVE = 3
#: The most of the day's generative budget that work which failed before may take (A57.7).
REPEAT_BUDGET = 0.25
T = TypeVar("T")


def _fault(exc: ModelError) -> str:
    if isinstance(exc, (Unavailable, Denied)):
        return SERVICE
    return BUDGET if isinstance(exc, OverBudget) and exc.ever else OWN


class Watched:
    """How a service's requests ended, for the pass that makes them."""

    def __init__(self, client: GenerativeClient | JevClient) -> None:
        self._client = client
        #: Why the last request got no usable answer ("": it got one, or none was made), and what
        #: came back.
        self.fault = self.said = ""
        #: Requests the service answered.
        self.answered = 0
        self.ended: Counter[str] = Counter()

    @property
    def model(self) -> str:
        return self._client.model

    def _watch(self, ask: Callable[[], T]) -> T:
        try:
            answer = ask()
        except ModelError as exc:
            self.fault, self.said = _fault(exc), str(exc)
            self.ended["over budget" if isinstance(exc, OverBudget)
                       else type(exc).__name__.lower()] += 1
            raise
        self.fault = self.said = ""
        self.answered += 1
        self.ended["answered"] += 1
        return answer


class WatchedGenerative(Watched):
    @property
    def repeats_covered(self) -> bool:
        """Whether work that failed before is still within its part of today's budget (A57.7)."""
        client = self._client
        return (client.ledger.on_repeats(GENERATIVE)
                < REPEAT_BUDGET * client.cfg.budget_usd_per_day)

    def asking(self, again: bool) -> None:
        """A piece begins; *again*: it has failed before on the same basis."""
        self.fault = self.said = ""
        self._client.ledger.again = again

    def complete(self, purpose: str, system: str, user: str, shape: Shape) -> Completion:
        return self._watch(lambda: self._client.complete(purpose, system, user, shape))


class WatchedJev(Watched):
    """Not asked again in the pass after ``CONSECUTIVE`` failures in a row: triage decides."""

    def __init__(self, client: JevClient) -> None:
        super().__init__(client)
        self._failures = 0

    @property
    def silent(self) -> bool:
        """The last request got no answer, for a cause that is not its own."""
        return self.fault in (SERVICE, BUDGET)

    def ask(self, purpose: str, state: object, questions: Mapping) -> JevAnswer:
        if self._failures >= CONSECUTIVE:
            raise Unavailable("Jev is not asked again in this pass")
        try:
            return self._watch(lambda: self._client.ask(purpose, state, questions))
        finally:
            self._failures = self._failures + 1 if self.fault == SERVICE else 0


@dataclass(frozen=True)
class Models:
    """What a pass may ask.  With no *judge* every decision that needs one stays owed."""
    judge: Optional[Judge] = None
    promises: Optional[PromiseWriter] = None
    statements: Optional[Writer] = None
    jev: Optional[WatchedJev] = None
    #: The generative service behind the three above.
    generative: Optional[WatchedGenerative] = None
    #: Sections that are there and cannot be used, and why.
    refused: tuple[str, ...] = field(default=())


def _generative(conn: sqlite3.Connection, raw: Mapping) -> WatchedGenerative:
    return WatchedGenerative(GenerativeClient(GenerativeConfig.from_mapping(raw), Ledger(conn)))


def _jev(conn: sqlite3.Connection, raw: Mapping) -> WatchedJev:
    cfg = JevConfig.from_mapping(raw)
    if cfg.model != JEV_VERSION:
        raise ValueError(f"the Jev model must be {JEV_VERSION}")
    return WatchedJev(JevClient(cfg, Ledger(conn)))


def _section(raw: Mapping, name: str, build, refused: list[str]):
    """The client of one section: None when it is absent, or refused (recorded, by its cause)."""
    section = raw.get(name)
    if section is None:
        return None
    try:
        if not isinstance(section, Mapping):
            raise ValueError("not a mapping")
        return build(section)
    except (ValueError, TypeError, OSError, ModelError) as exc:
        refused.append(f"olo.models.{name}: {exc}")
        return None


def models_from(conn: sqlite3.Connection, raw: object) -> Models:
    """The models the ``olo.models`` section *raw* allows, their usage recorded on *conn*."""
    refused: list[str] = []
    if raw is not None and not isinstance(raw, Mapping):
        return Models(refused=("olo.models: not a mapping",))
    raw = raw or {}
    refused += [f"olo.models.{name}: no such section"
                for name in sorted(set(raw) - {GENERATIVE, JEV})]
    generative = _section(raw, GENERATIVE, lambda s: _generative(conn, s), refused)
    if generative is None:                              # Jev alone can conclude nothing
        return Models(refused=tuple(refused))
    jev = _section(raw, JEV, lambda s: _jev(conn, s), refused)
    return Models(model_judge(conn, generative, jev), model_promise_writer(conn, generative),
                  ModelWriter(generative), jev, generative, tuple(refused))


def configured(conn: sqlite3.Connection) -> Models:
    """The models the worker's config.yaml allows."""
    from hermes_cli.config import load_config_readonly
    olo = load_config_readonly().get("olo")
    return models_from(conn, olo.get("models") if isinstance(olo, Mapping) else None)
