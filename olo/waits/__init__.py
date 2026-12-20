"""olo.waits — information Olo is still missing: waiting for it, giving up on it, and saying so
(X2; specification §6, Missing information; Fable's rulings A7–A19).

A message may lack something only someone else can supply: what it says, whose it is, or who a
promise in it was made to.  Code waits for it, asks its source again on an approved schedule,
and at the end of that schedule records durably what is missing.  Nothing here asks a model.

* ``policy``    — the approved retry policy, a versioned record: the steps between attempts, the
  least time a wait lasts, and the quiet period (A19).
* ``records``   — the waits and everything that happened to each, append-only: definite
  absences, outages, changes, the unresolved record and what closes it (A7, A9, A15); and the
  sources the owner declared lost.
* ``missing``   — what a signal lacks now, and whom that concerns, read from the canonical
  records (A7, A10, A17, A18).
* ``retrieval`` — asking a source again for a message's content, and storing what it gives
  (A14, A15).
* ``tend``      — the one code step that moves waits on: opens, retries, ends and closes them
  (A7–A9, A14, A15, A18, A19).
* ``gaps``      — the gap a counterparty's record has while a message involving them waits or
  is unresolved, as each reader is told of it (A10–A13, A17).
* ``health``    — waits, gaps, unavailable sources, and what is escalated to the operator.

Nothing schedules ``tend`` yet: the scheduled run is a later increment.
"""
from __future__ import annotations

from olo.waits.gaps import Gap, GapFact, gap_facts, gaps_of
from olo.waits.missing import Missing, missing
from olo.waits.policy import RetryPolicy, approve_policy, policy_in_force
from olo.waits.records import declare_lost, declare_restored, unresolved
from olo.waits.retrieval import Absent, Found, GmailContent, Retriever, Unanswered
from olo.waits.tend import tend

__all__ = [
    "Absent",
    "Found",
    "Gap",
    "GapFact",
    "GmailContent",
    "Missing",
    "Retriever",
    "RetryPolicy",
    "Unanswered",
    "approve_policy",
    "declare_lost",
    "declare_restored",
    "gap_facts",
    "gaps_of",
    "missing",
    "policy_in_force",
    "tend",
    "unresolved",
]
