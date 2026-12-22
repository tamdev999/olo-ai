"""olo/waits/retrieval.py — asking a source again for a message's content (A14, A15).

A retry is made by code and asks the source, never a model.  The answer is one of three:

* ``Found`` — the content, as the adapter builds it;
* ``Absent`` — the source answered, and the content is not there.  Only this counts;
* ``Unanswered`` — the source could not answer: unreachable, refused, rate-limited, timed out or
  its authorisation lost.  This says nothing about the message, and counts for nothing.

``store`` writes what was found as any batch of the source: under its lease, without moving its
cursor, and without the content of a message the owner purged, even meanwhile (A23, A24).  The
worker's next run settles its identities and records the switch to the content.
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from olo.signals import NormalizedSignal

__all__ = ["Absent", "Answer", "Found", "GmailContent", "Retriever", "Unanswered", "ask",
           "store"]


@dataclass(frozen=True)
class Found:
    signals: tuple[NormalizedSignal, ...]


@dataclass(frozen=True)
class Absent:
    reason: str


@dataclass(frozen=True)
class Unanswered:
    reason: str


Answer = Found | Absent | Unanswered


class Retriever(Protocol):
    """One source's content, asked for by message id."""

    def content(self, message_id: str) -> Answer: ...


class _Mailbox(Protocol):
    def get_json(self, base: str, path: str, params: list) -> Mapping: ...


class GmailContent:
    """A Gmail mailbox's content, through its client (olo.google.http.GoogleClient): nothing on
    a 404, an exception when Gmail could not answer (``ask`` reads it as that)."""

    def __init__(self, source: str, client: _Mailbox) -> None:
        self.source, self.client = source, client

    def content(self, message_id: str) -> Answer:
        from olo.adapters.gmail_full import build_email_content_signal
        raw = self.client.get_json("gmail", f"/users/me/messages/{message_id}",
                                   [("format", "full")])
        if not raw:
            return Absent("not found when its content was fetched")
        if not raw.get("id"):
            return Unanswered("a reply that is no message")
        return Found((build_email_content_signal(self.source, raw, "retry"),))


def ask(retriever: Retriever, message_id: str) -> Answer:
    """One attempt.  A source that fails in any way has not answered: only a definite "not
    there" is an absence (A15).  The failure is named by its kind, never its detail."""
    try:
        return retriever.content(message_id)
    except Exception as exc:  # health: allow BLE001 -- any failure is "could not answer"
        return Unanswered(type(exc).__name__)


def _repair(conn: sqlite3.Connection, source: str, signals: tuple[NormalizedSignal, ...]) -> None:
    """Put back the bytes of a stored copy that no longer verifies.  Copies are kept by the hash of
    their bytes, so this changes no evidence: it is the same copy, readable again.  A purged
    message's is left as it is (A23)."""
    import hashlib

    from olo.blobs import get_blob_raw
    from olo.purges import message_of, purged
    for blob in (b for s in signals if not purged(conn, source, message_of(s.kind, s.external_id))
                 for b in s.blobs or ()):
        raw = get_blob_raw(source, blob.sha256, conn)
        if raw is None or hashlib.sha256(raw).hexdigest() != blob.sha256:
            conn.execute("UPDATE content_blobs SET data=?, encoding='identity' WHERE source=? AND"
                         " sha256=?", (blob.data, source, blob.sha256))


def store(conn: sqlite3.Connection, source: str, signals: tuple[NormalizedSignal, ...],
          clock: Callable[[], datetime]) -> None:
    """Store *signals* as a run of their own, the source's cursor unchanged.  Raises
    ``SourceBusy`` while another run holds the source: the wait is then tried again."""
    from olo.signals import format_utc
    from olo.store import (
        acquire_run,
        ensure_signal_resolution,
        finish_run,
        get_checkpoint,
        ingest_batch,
    )
    run_id = acquire_run(source, "waits", conn, clock=clock)
    status = "failed"
    try:
        ingest_batch(source, run_id, signals, None, get_checkpoint(source, conn), conn, clock)
        conn.execute("BEGIN IMMEDIATE")
        _repair(conn, source, signals)
        ensure_signal_resolution(conn, list(signals), source, format_utc(clock()))
        conn.execute("COMMIT")
        status = "succeeded"
    finally:
        finish_run(source, run_id, status, conn, clock=clock)
