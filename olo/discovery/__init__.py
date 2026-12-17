"""olo.discovery — work items and candidate gathering (X2; specification §6, Candidate
gathering and Work items; Fable's work-item identity and multi-participant isolation rulings
W1–W8, M1–M8, and their follow-ups S1–S3, E1–E7, K1–K5).

Modules:

* ``audience``   — a signal's audience kind and members from its combined dispositions (K1,
  M1), and what a signal may do to an item: answer, inform or stop it (M3, S3, K3–K5).
* ``items``      — work items: permanent identity, one opening per canonical signal, one
  answering item per signal, versions that keep their audience, merge, safe stop, audience
  expansion that fails closed, and the read rule for versions (W1–W7, M4, M5, E1–E5).
* ``candidates`` — retrieval by hard keys into separate shared and participant-private
  contexts, with blocked candidates kept in view of scheduling (§6, M2, M7, M8, E3, K2).
* ``effects``    — a decision and its whole effect on work in one transaction, refused when
  the signal's basis, the candidate set or a candidate's version changed (W5).
* ``passes``     — the typed judging passes, selection and tie-break, reconsideration and
  restatement (M2, M7, S1–S3, W6, E4).

Jev, generative triage, the commitment writer, the clock and preparation are not here; the
judge and writer are typed protocols (``Judge``, ``Writer``).
"""
from __future__ import annotations

from olo.discovery.audience import Kind, Reach, SignalAudience, signal_audience
from olo.discovery.candidates import Gathering, GatherConfig, gather
from olo.discovery.effects import Effect, apply
from olo.discovery.items import ItemVersion, current, readable, usable
from olo.discovery.passes import Judge, Outcome, Writer, discover, restate

__all__ = [
    "Effect",
    "GatherConfig",
    "Gathering",
    "ItemVersion",
    "Judge",
    "Kind",
    "Outcome",
    "Reach",
    "SignalAudience",
    "Writer",
    "apply",
    "current",
    "discover",
    "gather",
    "readable",
    "restate",
    "signal_audience",
    "usable",
]
