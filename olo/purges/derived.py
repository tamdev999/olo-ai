"""olo/purges/derived.py — free text a pass wrote, what its request was shown, and whether a purge
withholds it (Fable's A29, A34, A35).

* **What is a derived text.**  The words a model wrote: a work item's statement and reason, one
  pass's reason for a decision, the wording a message's extraction gave its promises, a proposal.
  Identifiers, typed answers, due times and states are none.  Neither is a wording of the rules
  (olo.discovery.wording).  A text is named by where it was first written, and a copy carried into
  a later version is that same text.
* **What it was written from** is recorded in the transaction that writes it (``derived_texts``):
  the messages its request showed, and the texts.  A text with no record is judged by the
  conservative rule (olo.purges.provenance).
* **A purge names every text it withholds, once** (``withheld_texts``), in its own transaction
  (olo.purges.effects).  What had been written before it is exactly what that transaction can
  read, and what is written afterwards was shown nothing withheld.  No clock is compared.
* **Until a purge's effects are recorded every derived text is withheld.**  A database upgraded
  from a build that recorded none may be read before it is migrated.

No stored text is changed: ``withheld`` is asked where one is read (olo.purges.reading).
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple, Optional

__all__ = ["COMMITMENT", "DECISION", "ITEM", "OUTCOME", "PROMISES", "STATED", "Shown", "Text",
           "adopt",
           "latest_purge", "reason_of", "record", "statement_of", "withheld", "wording_of"]

#: The kinds of derived text, and what names one of each:
ITEM = "item"                # (item, the version that first states it)
DECISION = "decision"        # (source, canonical id, seq, the pass: "shared" or a party)
PROMISES = "promises"        # (the outcome whose extraction worded them,)
COMMITMENT = "commitment"    # (commitment, version), recorded without the writer
OUTCOME = "outcome"          # (outcome record,): what was proposed

_KINDS = ",".join(f"'{k}'" for k in (ITEM, DECISION, PROMISES, COMMITMENT, OUTCOME))
_DDL = (
    f"""CREATE TABLE IF NOT EXISTS derived_texts (
    kind   TEXT NOT NULL CHECK (kind IN ({_KINDS})),
    key    TEXT NOT NULL,
    shown  TEXT NOT NULL,
    PRIMARY KEY (kind, key)
)""",
    f"""CREATE TABLE IF NOT EXISTS withheld_texts (
    kind   TEXT NOT NULL CHECK (kind IN ({_KINDS})),
    key    TEXT NOT NULL,
    purge  INTEGER NOT NULL REFERENCES audit_events (id),
    PRIMARY KEY (kind, key)
)""",
    # Each purge whose effects on derived texts, work items and replays are recorded.
    """CREATE TABLE IF NOT EXISTS purge_effects (
    purge        INTEGER PRIMARY KEY REFERENCES audit_events (id),
    recorded_at  TEXT NOT NULL
)""",
    # A31: a work item whose statement a purge withholds is owed another (E4).
    """CREATE TABLE IF NOT EXISTS work_restatements_owed (
    item_id  TEXT NOT NULL REFERENCES work_items (id),
    version  INTEGER NOT NULL,
    purge    INTEGER NOT NULL REFERENCES audit_events (id),
    owed_at  TEXT NOT NULL,
    PRIMARY KEY (item_id, version)
)""",
)
_APPEND_ONLY = ("derived_texts", "withheld_texts", "purge_effects", "work_restatements_owed")


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for table in _APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
                f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


class Text(NamedTuple):
    kind: str
    key: tuple

    @property
    def stored_key(self) -> str:
        return json.dumps(list(self.key))


@dataclass(frozen=True)
class Shown:
    """What one request was shown: messages as ``(source, canonical id)``, and derived texts."""
    signals: frozenset[tuple[str, str]] = frozenset()
    texts: frozenset[Text] = frozenset()

    def dumps(self) -> str:
        return json.dumps({"signals": sorted(self.signals),
                           "texts": sorted((t.kind, t.stored_key) for t in self.texts)})

    @classmethod
    def loads(cls, stored: str) -> Shown:
        said = json.loads(stored)
        return cls(frozenset((s, c) for s, c in said["signals"]),
                   frozenset(Text(kind, tuple(json.loads(key))) for kind, key in said["texts"]))


def signals_shown(handles: Iterable[str]) -> frozenset[tuple[str, str]]:
    """The messages a context names by handle (``sig:<source>:<canonical id>``)."""
    return frozenset(tuple(h.split(":", 2)[1:]) for h in handles)


def record(conn: sqlite3.Connection, text: Text, shown: Shown) -> None:
    """Inside the transaction that writes *text*."""
    conn.execute("INSERT INTO derived_texts (kind, key, shown) VALUES (?,?,?)",
                 (text.kind, text.stored_key, shown.dumps()))


# ── Whether a text is withheld ───────────────────────────────────────────────

def latest_purge(conn: sqlite3.Connection) -> int:
    """The latest purge of any source, as the audit log orders them; 0 for none."""
    return conn.execute("SELECT COALESCE(MAX(id), 0) FROM audit_events WHERE"
                        " action='content.purged'").fetchone()[0]


def _effects_recorded(conn: sqlite3.Connection, purge: int) -> bool:
    from olo.participants import _has_table
    return _has_table(conn, "purge_effects") and conn.execute(
        "SELECT 1 FROM purge_effects WHERE purge=?", (purge,)).fetchone() is not None


def withheld(conn: sqlite3.Connection, texts: Iterable[Text]) -> bool:
    """Whether a reader is refused these words: a purge reaches one of the texts they are."""
    texts = list(texts)
    purge = latest_purge(conn) if texts else 0
    if not purge:
        return False
    if not _effects_recorded(conn, purge):
        return True
    return any(conn.execute("SELECT 1 FROM withheld_texts WHERE kind=? AND key=?",
                            (t.kind, t.stored_key)).fetchone() for t in texts)


# ── Which text a stored field is ─────────────────────────────────────────────

#: The causes that give an item a statement: opened with one, restated, or the rule's own.
STATED = ("opened", "statement restated", "neutral wording by rule")
_WRITTEN = "cause IN ({})".format(",".join(f"'{c}'" for c in STATED))


def _origin(conn: sqlite3.Connection, item_id: str, version: int, field: str,
            written: str) -> frozenset[Text]:
    from olo.discovery.wording import FIXED
    (said,) = conn.execute(f"SELECT {field} FROM work_item_versions WHERE item_id=? AND"
                           " version=?", (item_id, version)).fetchone()
    if said is None or said in FIXED:
        return frozenset()
    (first,) = conn.execute(f"SELECT MAX(version) FROM work_item_versions WHERE item_id=? AND"
                            f" version<=? AND ({written})", (item_id, version)).fetchone()
    return frozenset({Text(ITEM, (item_id, first or 1))})


def statement_of(conn: sqlite3.Connection, item_id: str, version: int) -> frozenset[Text]:
    """The text a version's statement is; none when it has no statement or the rules' own."""
    return _origin(conn, item_id, version, "statement", _WRITTEN)


def reason_of(conn: sqlite3.Connection, item_id: str, version: int) -> frozenset[Text]:
    """The text a version's reason is: also written by a change of status."""
    return _origin(conn, item_id, version, "reason", f"{_WRITTEN} OR cause LIKE 'status %'")


def _first_worded(versions: list[tuple]) -> int:
    """The version that first stated the last one's words: a later one that repeats them, for a
    change of status alone, wrote none."""
    first = versions[-1]
    for earlier in reversed(versions):
        if earlier[1] != first[1]:
            break
        first = earlier
    return first[0]


def wording_of(conn: sqlite3.Connection, commitment_id: str, version: int) -> frozenset[Text]:
    """A35: the text of the standing assertion that last set this version's wording while it was
    the current one (to set the same words again writes no version), or of the version itself when
    it was recorded without the writer.  A retraction repeats the wording it takes back."""
    versions = conn.execute(
        "SELECT version, promise, due_at, status, outcome_id FROM business_commitment_versions"
        " WHERE commitment_id=? ORDER BY version", (commitment_id,)).fetchall()
    at = version - 1
    while at and versions[at][3] == "retracted":
        at -= 1
    _, promise, due, _, outcome = versions[at]
    if outcome is None:
        return frozenset({Text(COMMITMENT, (commitment_id, _first_worded(versions[:at + 1])))})
    from olo.promises.chronology import position
    from olo.promises.records import worded_before
    said = worded_before(conn, commitment_id,
                         versions[at + 1][4] if at + 1 < len(versions) else None)
    setting = [a for a in said if (a.promise, a.due_at) == (promise, due)] or said
    last = max(setting, key=lambda a: (a.supported, position(conn, a.source, a.canonical)))
    return frozenset({Text(PROMISES, (last.worded_by,))})
