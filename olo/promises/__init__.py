"""olo.promises — the commitment writer (X2; specification §5, Commitments, and §6, The commitment
writer; Fable's rulings C1–C20.7, and A4, A8, A10, A12, A13 and A16).

A business-side message's promises become commitments: one commitment for each person a promise
was made to, each with a life of its own.  The store is olo.memory.business_commitments.

* ``records``    — the durable record: one outcome per signal, decision and cause, what each
  asserts of the commitments it touches, the replays owed and settled, and failed runs (C12,
  C19, C19.6).
* ``chronology`` — message-time order, and a commitment's state, now or as of a message,
  derived from what its messages assert and still support (C19.1, C19.6, C20.6).
* ``order``      — when a signal's writer is owed, what it waits for, and which later signals a
  late change replays (C6, C9–C11, C14, C17–C19); and what code alone settles at once (C20.3,
  C20.4).
* ``requests``   — the typed requests and answers, their prompts and shapes, and the writer over
  the generative-model seam (C2, C4).
* ``passes``     — the shared extraction and the matching pass per counterparty, checked and
  turned into a plan (C2, C4, C7, C15, C16, C19.6).
* ``effects``    — the plan written in one transaction, refused when anything it was judged on
  moved (C12, C13, C16, C19).
* ``stage``      — one signal's writer, every owed one in message-time order, and what code alone
  settles, with no writer (C20.4).
* ``health``     — outcomes owed and failed, support lost, replays outstanding, promisees not
  recorded.

Whether a message supports what it asserted is read from the canonical records wherever it
matters, and never waits for an outcome (C20.1, olo.memory.business_commitments.supports).

Every scheduled pass runs it, after discovery's decisions (olo.work).
"""
from __future__ import annotations

from olo.promises.order import Due, due
from olo.promises.requests import ModelPromiseWriter, PromiseWriter, model_promise_writer
from olo.promises.stage import (
    Outcome,
    owed_signals,
    settle_by_rule,
    settle_owed,
    write_commitments,
)

__all__ = [
    "Due",
    "ModelPromiseWriter",
    "Outcome",
    "PromiseWriter",
    "due",
    "model_promise_writer",
    "owed_signals",
    "settle_by_rule",
    "settle_owed",
    "write_commitments",
]
