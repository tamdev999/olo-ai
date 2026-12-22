"""olo.discovery — work items and candidate gathering (X2; specification §6, Candidate
gathering and Work items; Fable's work-item identity and multi-participant isolation rulings
W1–W8, M1–M8, their follow-ups S1–S3, E1–E7, K1–K5, and the linked-record and K3-matching
rulings P1–P5, T1–T6).

Modules:

* ``audience``   — a signal's audience kind and members from its combined dispositions (K1,
  M1), and what a signal may do to an item: answer, inform or stop it (M3, S3, K3–K5).
* ``items``      — work items: permanent identity, one opening per canonical signal, one
  answering item per signal, versions that keep their audience, merge, safe stop, audience
  expansion that fails closed, the read rule for versions, and merge trees (W1–W7, M4, M5,
  E1–E5, T4).
* ``candidates`` — retrieval by hard keys into separate shared and participant-private
  contexts, with blocked candidates kept in view of scheduling, and linked provider records
  read through the provider-record layer (§6, M2, M7, M8, E3, K2, P1–P5).
* ``effects``    — a decision and its whole effect on work in one transaction, refused when
  the signal's basis, the candidate set, a candidate's version or the answering item's
  changed (W5, T5).
* ``passes``     — the typed judging passes, selection and tie-break, reconsideration and
  restatement, and when a decision is owed (M2, M7, S1–S3, W6, E4, K3, T1–T6).
* ``thresholds`` — Jev's threshold sets as a versioned record, and which is in force (U3, U4).
* ``evidence``   — who may conclude what (U1–U3, U7) and the decision-evidence record (U5, U6).
* ``questions``  — Jev's four generic questions and the state they are asked on.
* ``triage``     — generative triage's requests and the typed answers it must give (U2, U5).
* ``deciders``   — Jev and triage behind the ``Judge`` and ``Writer`` interfaces.

The clients themselves are in ``olo.models``, the commitment writer in ``olo.promises``, the clock
in ``olo.clock``; ``olo.work`` runs them on schedule.  Preparation is not built.
"""
from __future__ import annotations

from olo.discovery.audience import Kind, Reach, SignalAudience, signal_audience
from olo.discovery.candidates import Gathering, GatherConfig, gather
from olo.discovery.effects import Effect, apply
from olo.discovery.items import ItemVersion, current, readable, usable
from olo.discovery.passes import Judge, Outcome, Writer, decision_owed, discover, restate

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
    "decision_owed",
    "discover",
    "gather",
    "readable",
    "restate",
    "signal_audience",
    "usable",
]
