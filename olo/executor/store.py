"""The executor's own state: operator verifiers, draft requests and their append-only history.

``exec.db`` belongs to the executor's OS identity (mode 0600 in a 0700
directory).  The business's OS user, which runs the Hermes agent, ingestion
and the ``hermes olo`` CLI, can neither read nor write it.  That is what
makes an approval unforgeable from the agent's side: the operator verifier,
the approval and the execution record exist only here, never in olo.db.

Request states:

    proposed --approve--> approved --execute--> claimed --(draft written)--> executed
        |                    |                     |   \
        +--- refused <-------+---------------------+    +--> reconciliation_required
        |                    |     (expired, stale basis: only once no draft exists)
        +--- rejected <------+     the operator said no (authenticated, with a reason)
        |
        +--- superseded            a newer proposal for the same commitment replaced it

``refused``, ``rejected``, ``superseded`` and ``executed`` are final: nothing
moves a request out of them, so no approval ever applies to another revision.
``reconciliation_required`` is final for the executor's own processing; only
an operator (authenticated, bound to its OS user) moves it, and never to a new
write.  ``reconcile`` records what the writer then verifies: ``executed`` for
the approved draft, complete; ``refused`` only where absence is proof (the
local outbox).  At a remote provider "not found" is never taken as "not
made", however much time has passed (independent audit G1): the request
stays open until a verified draft is found, or until an operator ``close``s
it as ``closed_unresolved``.  That ends the workflow without asserting the
remote outcome (a draft may exist), and a later ``reconcile`` that finds the
approved draft still records it ``executed``, with the history kept.

The remote outcome is kept apart from the state, in the append-only events:
``dispatched`` (a create was sent and may have made a draft), ``not_created``
(that create definitely did not: the provider said so, or the local outbox, read
directly, holds no draft under the request), ``draft_created`` (the provider answered
with the draft's id), ``looked_up`` (what a lookup found, and when).

``claimed`` is entered by one conditional UPDATE inside ``BEGIN IMMEDIATE``
and committed before the draft is written, so it means "a draft may exist".
A ``claimed`` request is reconciled before anything else (independent audit
V4): the outbox is read for that exact draft first.  The approved draft,
complete, is recorded ``executed`` (recovered) whatever the approval's expiry
or the ledger say now: the effect happened.  Something there that is not that
draft, or an outbox that cannot be read, is ``reconciliation_required``: an
operator looks; nothing is written or refused.  Only a draft that definitely
does not exist is subject to the approval's expiry and the ledger, again,
before a write.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

ITERATIONS = 600_000
MIN_PASSPHRASE = 12
LOCKOUT_FAILURES = 5
LOCKOUT_WINDOW = timedelta(minutes=15)

#: The actions outside this host an operator may be enrolled to authorise, each by name.  A
#: grant covers its one action and nothing else: ``gmail.draft`` creates a draft in the
#: business's mailbox, and never sends one; ``calendar.move`` moves one Calendar event the
#: business organises to the slot its customer asked for, telling no one (``sendUpdates=none``);
#: ``gmail.send`` sends the reply confirming such a move, approved with it, once the ledger
#: shows the move made (ACTION_BOUNDARY §11).
GRANTS = frozenset({"gmail.draft", "calendar.move", "gmail.send"})

_DDL = """\
CREATE TABLE IF NOT EXISTS operators (
    business_id TEXT NOT NULL,
    actor       TEXT NOT NULL,
    salt        BLOB NOT NULL,
    key_hash    BLOB NOT NULL,
    iterations  INTEGER NOT NULL,
    enrolled_at TEXT NOT NULL,
    revoked_at  TEXT,
    uid         INTEGER,   -- the one OS user who may decide as this operator (NULL: re-enrol)
    os_auth     INTEGER NOT NULL DEFAULT 0,  -- 1: the OS user is the credential, no passphrase
    reach       TEXT NOT NULL DEFAULT '',    -- the GRANTS it may authorise outside this host
    delegated   INTEGER NOT NULL DEFAULT 0,  -- 1: acts for the owner, on a test executor only
    PRIMARY KEY (business_id, actor)
);
CREATE TABLE IF NOT EXISTS requests (
    request_id   TEXT PRIMARY KEY,
    business_id  TEXT NOT NULL,
    action_json  TEXT NOT NULL,
    action_hash  TEXT NOT NULL,
    basis        TEXT NOT NULL,
    state        TEXT NOT NULL CHECK (state IN ('proposed','approved','claimed','executed',
                                               'refused','rejected','superseded',
                                               'reconciliation_required',
                                               'closed_unresolved')),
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
CREATE INDEX IF NOT EXISTS events_by_name ON events (event, at);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
    BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
"""


#: What a request is about, in SQL: its commitment, or for a clarification asking which
#: appointment (``olo.clarify_action``) the email it answers (``ledger_view.subject``).
SUBJECT = ("coalesce(json_extract(action_json, '$.commitment_id'),"
           " json_extract(action_json, '$.email'))")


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
    _migrate_states(conn)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(operators)")}
    if "uid" not in columns:
        # Enrolled before operators were bound to an OS user: refused until re-enrolled.
        conn.execute("ALTER TABLE operators ADD COLUMN uid INTEGER")
    if "os_auth" not in columns:
        conn.execute(
            "ALTER TABLE operators ADD COLUMN os_auth INTEGER NOT NULL DEFAULT 0"
        )
    if "reach" not in columns or "external" in columns:
        _migrate_reach(conn, had_external="external" in columns)
    if "delegated" not in columns:
        conn.execute(
            "ALTER TABLE operators ADD COLUMN delegated INTEGER NOT NULL DEFAULT 0"
        )
    return conn


def _migrate_reach(conn: sqlite3.Connection, *, had_external: bool) -> None:
    """Operators enrolled before reach was recorded keep local drafts only until enrolled
    again (fail closed).  An operator enrolled with the earlier ``external`` flag could
    authorise one action outside this host, a Gmail draft: that is now its grant, recorded
    as an event, in one transaction with dropping the flag."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(operators)")}
        if "reach" not in columns:
            conn.execute(
                "ALTER TABLE operators ADD COLUMN reach TEXT NOT NULL DEFAULT ''"
            )
        if had_external:
            moved = conn.execute(
                "SELECT business_id, actor FROM operators WHERE external=1"
            ).fetchall()
            conn.execute("UPDATE operators SET reach='gmail.draft' WHERE external=1")
            for biz, actor in moved:
                event(
                    conn,
                    "operator_reach",
                    actor=actor,
                    detail=f"{biz}; enrolled with --external: may authorise gmail.draft",
                )
            conn.execute("ALTER TABLE operators DROP COLUMN external")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _migrate_states(conn: sqlite3.Connection) -> None:
    """A store created before ``reconciliation_required`` or ``closed_unresolved`` existed:
    rebuild ``requests`` with the new CHECK (SQLite cannot alter one), rows unchanged, in one
    transaction."""
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='requests'"
    ).fetchone()[0]
    if all(
        f"'{state}'" in sql
        for state in ("reconciliation_required", "closed_unresolved")
    ):
        return
    create = _DDL.split("CREATE TABLE IF NOT EXISTS requests", 1)[1].split(";", 1)[0]
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("CREATE TABLE requests_v2" + create)
        conn.execute("INSERT INTO requests_v2 SELECT * FROM requests")
        conn.execute("DROP TABLE requests")
        conn.execute("ALTER TABLE requests_v2 RENAME TO requests")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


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
    conn: sqlite3.Connection,
    business_id: str,
    actor: str,
    passphrase: str,
    *,
    uid: int,
    os_auth: bool = False,
    reach: frozenset[str] = frozenset(),
    delegated: bool = False,
) -> None:
    """Enrol (or re-key) operator *actor*, who decides from OS user *uid* only.  Only the
    executor's identity or root can open this store, so enrolment is an OS-level act, never
    something the business user can do.

    *os_auth*: the operator is authenticated by the kernel's word for the operator socket's
    peer (``SO_PEERCRED``) alone, with no passphrase: for a host whose operator login is used
    for nothing but deciding.  Code running as that login can then decide too (the
    passphrase was the defence against that); ``olo-operator`` still asks for a typed
    confirmation on a terminal.

    *reach*: the ``GRANTS`` the operator may also approve and execute outside this host
    (``gmail.draft``: a draft in the business's Gmail; ``calendar.move``: a move of a
    Calendar event).  With none, its decisions reach the local outbox only, whatever the
    executor is configured to write.

    *delegated*: the operator decides for the business's owner (a development operator, or
    an approving process for a demonstration), so its reach counts only on an executor
    configured as a test executor; on any other it is local only."""
    unknown = set(reach) - GRANTS
    if unknown:
        raise ValueError(f"no such grant: {', '.join(sorted(unknown))}")
    if os_auth:
        if passphrase:
            raise ValueError(
                "an operator authenticated by its OS user has no passphrase"
            )
        salt, key_hash, iterations = b"", b"", 0
    elif len(passphrase) < MIN_PASSPHRASE:
        raise ValueError(f"passphrase must be at least {MIN_PASSPHRASE} characters")
    else:
        salt = secrets.token_bytes(16)
        key_hash, iterations = _derive(passphrase, salt, ITERATIONS), ITERATIONS
    conn.execute(
        "INSERT OR REPLACE INTO operators (business_id, actor, salt, key_hash, iterations,"
        " enrolled_at, revoked_at, uid, os_auth, reach, delegated)"
        " VALUES (?,?,?,?,?,?,NULL,?,?,?,?)",
        (
            business_id,
            actor,
            salt,
            key_hash,
            iterations,
            _iso(now_utc()),
            uid,
            int(os_auth),
            " ".join(sorted(reach)),
            int(delegated),
        ),
    )
    how = "; authenticated by its OS user" if os_auth else ""
    may = f"; may authorise {', '.join(sorted(reach))}" if reach else ""
    role = "; delegated: its reach counts on a test executor only" if delegated else ""
    event(
        conn,
        "operator_enrolled",
        actor=actor,
        detail=f"{business_id}; uid {uid}{how}{may or '; local drafts only'}{role}",
    )


@dataclass(frozen=True)
class Reach:
    """What one unrevoked operator may authorise outside this host."""

    grants: frozenset[str]
    delegated: bool

    def allows(self, grant: str, *, test_executor: bool) -> bool:
        return grant in self.grants and (test_executor or not self.delegated)


def _reach(row: sqlite3.Row) -> Reach:
    return Reach(frozenset(row["reach"].split()), bool(row["delegated"]))


def operator_reach(
    conn: sqlite3.Connection, business_id: str, actor: str
) -> Optional[Reach]:
    """Unrevoked operator *actor*'s reach, or None when there is no such operator."""
    row = conn.execute(
        "SELECT reach, delegated FROM operators"
        " WHERE business_id=? AND actor=? AND revoked_at IS NULL",
        (business_id, actor),
    ).fetchone()
    return _reach(row) if row else None


def undelegated(conn: sqlite3.Connection, cfg: Any, actor: str) -> str:
    """Why operator *actor* may not decide on this executor at all, or "": a delegated
    operator decides nothing (approve, reject, reconcile, close) outside a test executor
    (M4 review F4)."""
    reach = operator_reach(conn, cfg.business_id, actor)
    if reach is None or not reach.delegated or cfg.test_executor:
        return ""
    return (f"{actor} is a delegated operator: it decides on a test executor only,"
            " and this executor is not one")


def peer_reach(
    conn: sqlite3.Connection, business_id: str, peer_uid: int
) -> list[Reach]:
    """The reach of each unrevoked operator bound to OS user *peer_uid*."""
    return [
        _reach(r)
        for r in conn.execute(
            "SELECT reach, delegated FROM operators"
            " WHERE business_id=? AND uid=? AND revoked_at IS NULL",
            (business_id, peer_uid),
        )
    ]


def verify_operator(
    conn: sqlite3.Connection,
    business_id: str,
    actor: str,
    passphrase: str,
    *,
    peer_uid: int,
) -> bool:
    """True for an enrolled, unrevoked operator of *business_id*, deciding from the OS user it
    is bound to, with the right passphrase (none for one authenticated by its OS user), and
    fewer than LOCKOUT_FAILURES failures in LOCKOUT_WINDOW from that user (audit P3: the name
    an operator types is checked against the uid the kernel reports, and another operator's
    failures cannot lock it out)."""
    since = _iso(now_utc() - LOCKOUT_WINDOW)
    failures = conn.execute(
        "SELECT COUNT(*) FROM events WHERE event='approval_denied' AND actor=?"
        " AND peer_uid=? AND at>=?",
        (actor, peer_uid, since),
    ).fetchone()[0]
    row = conn.execute(
        "SELECT salt, key_hash, iterations, uid, os_auth FROM operators"
        " WHERE business_id=? AND actor=? AND revoked_at IS NULL",
        (business_id, actor),
    ).fetchone()
    if failures >= LOCKOUT_FAILURES or row is None or row["uid"] != peer_uid:
        return False
    if row["os_auth"]:
        return passphrase == ""
    return hmac.compare_digest(
        _derive(passphrase, row["salt"], row["iterations"]), row["key_hash"]
    )


def operator_auth(
    conn: sqlite3.Connection, business_id: str, peer_uid: int
) -> dict[str, str]:
    """How each unrevoked operator bound to *peer_uid* is authenticated: ``"os"`` or
    ``"passphrase"`` (only that uid's own operators; nothing for any other peer)."""
    return {
        r["actor"]: "os" if r["os_auth"] else "passphrase"
        for r in conn.execute(
            "SELECT actor, os_auth FROM operators"
            " WHERE business_id=? AND uid=? AND revoked_at IS NULL",
            (business_id, peer_uid),
        )
    }


#: Requests still waiting for the operator or for execution, or needing an operator to look.
OPEN_STATES = ("proposed", "approved", "claimed", "reconciliation_required")

#: The agent's proposals awaiting a decision at most, and per rolling hour (audit V2): an agent
#: cannot fill the operator's queue or the executor's store.
MAX_OPEN_PROPOSALS = 50
MAX_PROPOSALS_PER_HOUR = 200
#: A refusal the business side can repeat at will is recorded once per peer and window.
REFUSAL_LOG_WINDOW = timedelta(minutes=1)


def proposal_limit(conn: sqlite3.Connection, *, replaces: bool) -> str:
    """Why another proposal is refused now, or "".  One that *replaces* its commitment's
    proposal awaiting a decision does not add to the queue."""
    open_now = conn.execute(
        "SELECT COUNT(*) FROM requests WHERE state='proposed'"
    ).fetchone()[0]
    if not replaces and open_now >= MAX_OPEN_PROPOSALS:
        return f"{open_now} proposals already await a decision (at most {MAX_OPEN_PROPOSALS})"
    since = _iso(now_utc() - timedelta(hours=1))
    recent = conn.execute(
        "SELECT COUNT(*) FROM requests WHERE created_at>=?", (since,)
    ).fetchone()[0]
    if recent >= MAX_PROPOSALS_PER_HOUR:
        return f"{recent} proposals in the last hour (at most {MAX_PROPOSALS_PER_HOUR})"
    return ""


def refusal_event(
    conn: sqlite3.Connection, name: str, *, peer_uid: int, detail: str = ""
) -> None:
    """``event``, unless the same refusal of the same peer was recorded within the window."""
    since = _iso(now_utc() - REFUSAL_LOG_WINDOW)
    seen = conn.execute(
        "SELECT 1 FROM events WHERE event=? AND peer_uid=? AND at>=? LIMIT 1",
        (name, peer_uid, since),
    ).fetchone()
    if seen is None:
        event(conn, name, peer_uid=peer_uid, detail=detail)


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


def unsettled_as(conn: sqlite3.Connection, request_id: str) -> str:
    """The writer's verdict (``Effect.state``) when the request was last left unsettled."""
    row = conn.execute(
        "SELECT detail FROM events WHERE request_id=?"
        " AND event='reconciliation_required' ORDER BY id DESC LIMIT 1",
        (request_id,),
    ).fetchone()
    return row["detail"].split(":", 1)[0] if row else ""
