"""The executor's own state: operator verifiers, draft requests and their append-only history.

``exec.db`` belongs to the executor's OS identity (mode 0600 in a 0700
directory).  The business's OS user, which runs the Hermes agent, ingestion
and the ``hermes olo`` CLI, can neither read nor write it.  That is what
makes an approval unforgeable from the agent's side: the operator verifier,
the approval and the execution record exist only here, never in olo.db.

Request states:

    proposed --approve--> approved --execute--> claimed --(draft written)--> executed
        |                    |                     |
        +--- refused <-------+---------------------+   (expired, stale basis)
        |                    |
        +--- rejected <------+     the operator said no (authenticated, with a reason)
        |
        +--- superseded            a newer proposal for the same commitment replaced it

``refused``, ``rejected``, ``superseded`` and ``executed`` are final: nothing
moves a request out of them, so no approval ever applies to another revision.

``claimed`` is entered by one conditional UPDATE inside ``BEGIN IMMEDIATE``,
so two concurrent executes cannot both proceed.  A request left ``claimed``
by an interrupted executor is recovered by the next execute: the outbox is
searched for the request's idempotency key first, and a draft found there is
adopted, not written again.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

ITERATIONS = 600_000
MIN_PASSPHRASE = 12
LOCKOUT_FAILURES = 5
LOCKOUT_WINDOW = timedelta(minutes=15)

_DDL = """\
CREATE TABLE IF NOT EXISTS operators (
    business_id TEXT NOT NULL,
    actor       TEXT NOT NULL,
    salt        BLOB NOT NULL,
    key_hash    BLOB NOT NULL,
    iterations  INTEGER NOT NULL,
    enrolled_at TEXT NOT NULL,
    revoked_at  TEXT,
    PRIMARY KEY (business_id, actor)
);
CREATE TABLE IF NOT EXISTS requests (
    request_id   TEXT PRIMARY KEY,
    business_id  TEXT NOT NULL,
    action_json  TEXT NOT NULL,
    action_hash  TEXT NOT NULL,
    basis        TEXT NOT NULL,
    state        TEXT NOT NULL CHECK (state IN ('proposed','approved','claimed','executed',
                                               'refused','rejected','superseded')),
    created_at   TEXT NOT NULL,
    approved_by  TEXT,
    approved_at  TEXT,
    expires_at   TEXT,
    result       TEXT,
    updated_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         TEXT NOT NULL,
    request_id TEXT NOT NULL DEFAULT '',
    event      TEXT NOT NULL,
    actor      TEXT NOT NULL DEFAULT '',
    peer_uid   INTEGER,
    detail     TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
    BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
"""


def now_utc() -> datetime:
    return datetime.now(UTC)


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="microseconds")


def connect(path: Path) -> sqlite3.Connection:
    """The executor store (created 0600 by its owner); schema applied."""
    new = not path.exists()
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    if new:
        path.chmod(0o600)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.executescript(_DDL)
    return conn


def event(
    conn: sqlite3.Connection,
    name: str,
    *,
    request_id: str = "",
    actor: str = "",
    peer_uid: Optional[int] = None,
    detail: str = "",
) -> None:
    conn.execute(
        "INSERT INTO events (at, request_id, event, actor, peer_uid, detail) VALUES (?,?,?,?,?,?)",
        (_iso(now_utc()), request_id, name, actor, peer_uid, detail[:500]),
    )


def _derive(passphrase: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations)


def enroll(
    conn: sqlite3.Connection, business_id: str, actor: str, passphrase: str
) -> None:
    """Enrol (or re-key) an operator.  Only the executor's identity or root can open this store,
    so enrolment is an OS-level act, never something the business user can do."""
    if len(passphrase) < MIN_PASSPHRASE:
        raise ValueError(f"passphrase must be at least {MIN_PASSPHRASE} characters")
    salt = secrets.token_bytes(16)
    conn.execute(
        "INSERT OR REPLACE INTO operators VALUES (?,?,?,?,?,?,NULL)",
        (
            business_id,
            actor,
            salt,
            _derive(passphrase, salt, ITERATIONS),
            ITERATIONS,
            _iso(now_utc()),
        ),
    )
    event(conn, "operator_enrolled", actor=actor, detail=business_id)


def verify_operator(
    conn: sqlite3.Connection, business_id: str, actor: str, passphrase: str
) -> bool:
    """True for an enrolled, unrevoked operator of *business_id* with the right passphrase and
    fewer than LOCKOUT_FAILURES failures in LOCKOUT_WINDOW.  Every refusal is recorded."""
    since = _iso(now_utc() - LOCKOUT_WINDOW)
    failures = conn.execute(
        "SELECT COUNT(*) FROM events WHERE event='approval_denied' AND actor=? AND at>=?",
        (actor, since),
    ).fetchone()[0]
    row = conn.execute(
        "SELECT salt, key_hash, iterations FROM operators"
        " WHERE business_id=? AND actor=? AND revoked_at IS NULL",
        (business_id, actor),
    ).fetchone()
    ok = (
        failures < LOCKOUT_FAILURES
        and row is not None
        and hmac.compare_digest(
            _derive(passphrase, row["salt"], row["iterations"]), row["key_hash"]
        )
    )
    return ok


#: Requests still waiting for the operator or for execution.
OPEN_STATES = ("proposed", "approved", "claimed")


def get(conn: sqlite3.Connection, request_id: str) -> Optional[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM requests WHERE request_id=?", (request_id,)
    ).fetchone()


def public(row: sqlite3.Row) -> dict[str, Any]:
    """A request as the client may see it (no operator secrets exist in it)."""
    return {
        k: row[k]
        for k in (
            "request_id",
            "business_id",
            "action_hash",
            "basis",
            "state",
            "created_at",
            "approved_by",
            "approved_at",
            "expires_at",
            "result",
        )
    }


def set_state(
    conn: sqlite3.Connection,
    request_id: str,
    state: str,
    *,
    expect: tuple[str, ...],
    **fields: Any,
) -> bool:
    """Move *request_id* to *state* only from one of *expect*; False when it was not there."""
    cols = "".join(f", {k}=?" for k in fields)
    marks = ",".join("?" * len(expect))
    cur = conn.execute(
        f"UPDATE requests SET state=?, updated_at=?{cols} WHERE request_id=? AND state IN ({marks})",
        (state, _iso(now_utc()), *fields.values(), request_id, *expect),
    )
    return cur.rowcount == 1


def expired(row: sqlite3.Row) -> bool:
    return row["expires_at"] is None or now_utc() >= datetime.fromisoformat(
        row["expires_at"]
    )


def approval_window(ttl: timedelta) -> tuple[str, str]:
    t = now_utc()
    return _iso(t), _iso(t + ttl)
