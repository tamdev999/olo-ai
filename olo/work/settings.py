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
* **The generative section** must say how the model reasons (``request_options.thinking``) or state
  its own output limit: reasoning spends the same limit as the answer, and one cut off is no
  answer (increment 3's acceptance).
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Optional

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
)
from olo.models.jev import JevAnswer
from olo.promises import PromiseWriter, model_promise_writer

__all__ = ["JEV_VERSION", "Models", "WatchedJev", "configured", "models_from"]

JEV_VERSION = "jev-1.16.0"
GENERATIVE, JEV = "generative", "jev"


class WatchedJev:
    """The Jev client, with how each request to it ended counted for the pass's report."""

    def __init__(self, client: JevClient) -> None:
        self._client = client
        self.ended: Counter[str] = Counter()

    @property
    def model(self) -> str:
        return self._client.model

    def ask(self, purpose: str, state: object, questions: Mapping) -> JevAnswer:
        try:
            answer = self._client.ask(purpose, state, questions)
        except ModelError as exc:
            self.ended["over budget" if isinstance(exc, OverBudget)
                       else type(exc).__name__.lower()] += 1
            raise
        self.ended["answered"] += 1
        return answer


@dataclass(frozen=True)
class Models:
    """What a pass may ask.  With no *judge* every decision that needs one stays owed."""
    judge: Optional[Judge] = None
    promises: Optional[PromiseWriter] = None
    statements: Optional[Writer] = None
    jev: Optional[WatchedJev] = None
    #: Sections that are there and cannot be used, and why.
    refused: tuple[str, ...] = field(default=())


def _generative(conn: sqlite3.Connection, raw: Mapping) -> GenerativeClient:
    options = raw.get("request_options") or {}
    if options.get("thinking") is None and raw.get("max_output_tokens") is None:
        raise ValueError("state request_options.thinking, or a max_output_tokens that covers the"
                         " model's reasoning")
    return GenerativeClient(GenerativeConfig.from_mapping(raw), Ledger(conn))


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
                  ModelWriter(generative), jev, tuple(refused))


def configured(conn: sqlite3.Connection) -> Models:
    """The models the worker's config.yaml allows."""
    from hermes_cli.config import load_config_readonly
    olo = load_config_readonly().get("olo")
    return models_from(conn, olo.get("models") if isinstance(olo, Mapping) else None)
