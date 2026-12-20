"""olo/models/answers.py — a validated answer is kept, and not asked for again (A14, A16).

A model question is never asked again on a timer.  Its answer is kept once it has passed every
check its caller makes, and used again only for an identical basis:

* the signal and the question (``Asked``: which pass, and for whom);
* the prompt's version and the configured model's name;
* the evidence judged and everything the request showed — the message and each earlier one in
  its thread as now read, the business's and the counterparty's facts, candidates, records,
  commitments and gap facts, apart from the hour (``Asked.digest``: the caller's stale check
  covers exactly this) — with exactly what was asked of them (``detail``).

A failed, malformed, refused or over-limit reply is no answer, so nothing is kept and the question
stays owed.  An answer whose basis moved before it was applied is discarded with its judgement; the new
basis has no answer, so the question is asked again.  The build the provider reports is known only after the
reply: it is kept with the answer and is no part of the basis, so a new build alone voids nothing.

**Kept only once accepted.**  ``offer`` holds an answer in memory; ``accept`` writes what was
offered for that question, after the caller's last check.  An answer that fails one is dropped.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Optional

from olo.models.usage import utc_now

__all__ = ["AnswerBook", "Asked", "Kept", "adopt", "digest"]

_DDL = """CREATE TABLE IF NOT EXISTS model_answers (
    key           TEXT PRIMARY KEY,
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    question      TEXT NOT NULL,
    prompt        TEXT NOT NULL,
    configured    TEXT NOT NULL,
    answer        TEXT NOT NULL,
    model         TEXT NOT NULL,
    build         TEXT NOT NULL,
    answered_at   TEXT NOT NULL
)"""


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    conn.execute(_DDL)
    for op in ("UPDATE", "DELETE"):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS model_answers_no_{op.lower()} BEFORE {op} ON"
                     " model_answers BEGIN SELECT RAISE(ABORT, 'model_answers is append-only');"
                     " END")


def digest(value: object) -> str:
    """A digest of plain values (sets in sorted order)."""
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=False,
        default=lambda o: sorted(o) if isinstance(o, (set, frozenset)) else str(o)
    ).encode()).hexdigest()


@dataclass(frozen=True)
class Asked:
    """Which question, of which signal, on what.  Olo's own: never sent to a model."""
    source: str
    canonical: str
    question: str
    digest: str


@dataclass(frozen=True)
class Kept:
    value: object
    #: The model and build that answered.
    model: str
    build: str


class AnswerBook:
    """Validated answers in olo.db, on the worker's connection, outside any decision's
    transaction."""

    def __init__(self, conn: sqlite3.Connection, clock: Callable[[], str] = utc_now) -> None:
        self.conn, self.clock = conn, clock
        self._offered: dict[Asked, dict[str, tuple[str, str, Kept]]] = {}

    @staticmethod
    def _key(asked: Asked, prompt: str, configured: str, detail: object) -> str:
        return digest([asked.source, asked.canonical, asked.question, asked.digest, prompt,
                       configured, detail])

    def find(self, asked: Optional[Asked], prompt: str, configured: str,
             detail: object) -> Optional[Kept]:
        if asked is None:
            return None
        row = self.conn.execute("SELECT answer, model, build FROM model_answers WHERE key=?", (
            self._key(asked, prompt, configured, detail),)).fetchone()
        return Kept(json.loads(row[0]), row[1], row[2]) if row else None

    def offer(self, asked: Optional[Asked], prompt: str, configured: str, detail: object,
              answer: Kept) -> None:
        if asked is not None:
            self._offered.setdefault(asked, {})[
                self._key(asked, prompt, configured, detail)] = (prompt, configured, answer)

    def accept(self, asked: Optional[Asked]) -> None:
        """Keep what was offered for *asked*: the caller's checks have all passed."""
        for key, (prompt, configured, a) in self._offered.pop(asked, {}).items():
            self.conn.execute(
                "INSERT OR IGNORE INTO model_answers (key, source, canonical_id, question,"
                " prompt, configured, answer, model, build, answered_at) VALUES"
                " (?,?,?,?,?,?,?,?,?,?)",
                (key, asked.source, asked.canonical, asked.question, prompt, configured,
                 json.dumps(a.value, sort_keys=True, ensure_ascii=False), a.model, a.build,
                 self.clock()))

    def reject(self, asked: Optional[Asked]) -> None:
        """Drop what was offered for *asked*: a check failed."""
        self._offered.pop(asked, None)
