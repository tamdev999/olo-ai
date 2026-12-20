"""olo.models — worker-side model access (decision B; specification §4, §6 Jev and Generative
triage; I11).

Modules:

* ``transport``  — one JSON request to an allowlisted endpoint: key file, HTTPS (loopback
  excepted), no redirects, per-attempt timeouts, bounded retries and bounded replies; each
  attempt admitted before it is sent.
* ``usage``      — the append-only usage ledger (every attempt admitted, then settled) and
  per-day budgets.
* ``shapes``     — the typed shape a structured answer must have; unnamed fields are dropped.
* ``answers``    — validated answers, kept and used again for an identical basis (A16).
* ``generative`` — the model-access seam: the one provider-neutral generative client.
* ``jev``        — the Jev client: pinned version, typed questions, call and token budgets.

No provider of the generative model is named here or anywhere outside configuration.
"""
from __future__ import annotations

from olo.models.generative import Completion, GenerativeClient, GenerativeConfig
from olo.models.jev import JevAnswer, JevClient, JevConfig, Noul, Score
from olo.models.shapes import Shape
from olo.models.transport import ModelError, Refused, Unavailable
from olo.models.usage import Ledger, OverBudget

__all__ = [
    "Completion",
    "GenerativeClient",
    "GenerativeConfig",
    "JevAnswer",
    "JevClient",
    "JevConfig",
    "Ledger",
    "ModelError",
    "Noul",
    "OverBudget",
    "Refused",
    "Score",
    "Shape",
    "Unavailable",
]
