"""olo/discovery/thresholds.py — Jev's threshold sets, as a versioned record (Fable's U3, U4).

A threshold set names the Jev version it was set for, the calibration material it rests on
and who approved it.  Each question has a high band (open work, confirm the same matter, a
promise) and a low band (dismiss, not the same matter, no promise).  A **provisional** set
names no calibration material and may hold high thresholds only: its low thresholds are
absent, so under it Jev never concludes "no" alone.  Low thresholds need calibration material.

Which set is in force is itself an append-only record; the newest entry wins, and "none" is
an entry like any other.  A set is in force only for the Jev version it names: a change of
Jev version voids it until a set for the new version is recorded and put in force (U4).
With no set in force, no Jev answer concludes anything and every decision is triage's (U3).

A probability exactly at a threshold is between the bands, and goes to triage.  Code compares
a probability only with a threshold, never with another probability (S2).
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, fields
from typing import Optional

__all__ = [
    "HIGH",
    "LOW",
    "NONE",
    "ThresholdSet",
    "adopt",
    "band",
    "in_force",
    "put_in_force",
    "record",
    "version_in_force",
]

#: The version recorded when no set is in force.
NONE = "none"
#: Question → (high threshold field, low threshold field).
QUESTIONS = {"work": ("work_open", "work_dismiss"),
             "same": ("same_attach", "same_reject"),
             "promise": ("promise_yes", "promise_no")}
HIGH = tuple(h for h, _ in QUESTIONS.values())
LOW = tuple(lo for _, lo in QUESTIONS.values())

_DDL = (
    """CREATE TABLE IF NOT EXISTS jev_threshold_sets (
    version      TEXT PRIMARY KEY,
    jev_model    TEXT NOT NULL,
    calibration  TEXT NOT NULL,
    approved_by  TEXT NOT NULL,
    thresholds   TEXT NOT NULL,
    recorded_at  TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS jev_thresholds_in_force (
    seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    version  TEXT REFERENCES jev_threshold_sets (version),
    set_by   TEXT NOT NULL,
    set_at   TEXT NOT NULL
)""",
)
_APPEND_ONLY = ("jev_threshold_sets", "jev_thresholds_in_force")


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    for table in _APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
                f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


@dataclass(frozen=True)
class ThresholdSet:
    version: str
    jev_model: str
    #: A reference to the calibration material; "" for a provisional set.
    calibration: str
    approved_by: str
    work_open: Optional[float] = None
    work_dismiss: Optional[float] = None
    same_attach: Optional[float] = None
    same_reject: Optional[float] = None
    promise_yes: Optional[float] = None
    promise_no: Optional[float] = None

    def __post_init__(self) -> None:
        from olo.models.jev import pinned
        if not self.version.strip() or self.version == NONE:
            raise ValueError("a threshold set needs a version of its own")
        if not pinned(self.jev_model):
            raise ValueError("a threshold set names a pinned Jev version")
        if not self.approved_by.strip():
            raise ValueError("a threshold set names who approved it")
        for name in HIGH + LOW:
            value = getattr(self, name)
            if value is not None and (not isinstance(value, (int, float))
                                      or isinstance(value, bool) or not math.isfinite(value)
                                      or not 0.0 < value < 1.0):
                raise ValueError(f"{name} must be strictly between 0 and 1")
        if not self.calibration.strip() and any(getattr(self, n) is not None for n in LOW):
            raise ValueError("a provisional set (no calibration material) holds no"
                             " dismissal threshold")
        for high, low in QUESTIONS.values():
            h, lo = getattr(self, high), getattr(self, low)
            if h is not None and lo is not None and not lo < h:
                raise ValueError(f"{low} must be below {high}")

    @property
    def values(self) -> dict[str, float]:
        return {n: getattr(self, n) for n in HIGH + LOW if getattr(self, n) is not None}


def band(probability: float, high: Optional[float], low: Optional[float]) -> str:
    """``high``, ``low`` or ``between``: strictly beyond a threshold, or not."""
    if high is not None and probability > high:
        return "high"
    if low is not None and probability < low:
        return "low"
    return "between"


def record(conn: sqlite3.Connection, s: ThresholdSet, now: str) -> None:
    conn.execute(
        "INSERT INTO jev_threshold_sets (version, jev_model, calibration, approved_by,"
        " thresholds, recorded_at) VALUES (?,?,?,?,?,?)",
        (s.version, s.jev_model, s.calibration, s.approved_by,
         json.dumps(s.values, sort_keys=True), now))


def put_in_force(conn: sqlite3.Connection, version: Optional[str], by: str, now: str) -> None:
    """Put *version* in force, or none (None)."""
    if not by.strip():
        raise ValueError("say who puts a threshold set in force")
    if version is not None and conn.execute(
            "SELECT 1 FROM jev_threshold_sets WHERE version=?", (version,)).fetchone() is None:
        raise ValueError(f"no threshold set {version!r}")
    conn.execute("INSERT INTO jev_thresholds_in_force (version, set_by, set_at) VALUES (?,?,?)",
                 (version, by, now))


def in_force(conn: sqlite3.Connection, jev_model: str) -> Optional[ThresholdSet]:
    """The set in force for *jev_model*, or None: none is, or the one that is was set for
    another Jev version (U4)."""
    row = conn.execute(
        "SELECT s.version, s.jev_model, s.calibration, s.approved_by, s.thresholds"
        " FROM jev_thresholds_in_force f LEFT JOIN jev_threshold_sets s ON s.version=f.version"
        " ORDER BY f.seq DESC LIMIT 1").fetchone()
    if row is None or row[0] is None or row[1] != jev_model:
        return None
    names = {f.name for f in fields(ThresholdSet)}
    values = {k: v for k, v in json.loads(row[4]).items() if k in names}
    return ThresholdSet(row[0], row[1], row[2], row[3], **values)


def version_in_force(conn: sqlite3.Connection, jev_model: str) -> str:
    s = in_force(conn, jev_model)
    return s.version if s else NONE
