"""Olo AI — SQLite store: schema, leases, ingest_batch, reads.

§5.5–5.7: schema v1, per-source ownership (lease), atomic ingest.
§2.1 (M2b): content_blobs table, schema v2, blob handling in ingest_batch.

Rules:
- isolation_level=None (explicit transactions only).
- Every write uses BEGIN IMMEDIATE … COMMIT; ROLLBACK on any exception.
- One connection per runner; never share across threads.
- File permissions: directory 0o700, file 0o600; a shared ledger directory
  (setgid, ``olo.executor.install.share_ledger``) keeps 2750 and its files 0640.

No side effects at import time.
"""
from __future__ import annotations

import os
import socket
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone, UTC
from pathlib import Path
from typing import Optional

import zlib

from olo.paths import (
    SHARED_FILE_MODE,
    db_path,
    is_shared_dir,
    restrict_dir,
    secrets_pending_marker,
)
from olo.signals import (
    NormalizedSignal, ContentBlob,
    MAX_BATCH_BLOB_BYTES,
    canonical_json, format_utc,
)

# ── Schema version ────────────────────────────────────────────────────────────
_SCHEMA_VERSION = 5

# ── Defaults ──────────────────────────────────────────────────────────────────
DEFAULT_LEASE_TTL = 900  # seconds


# ── Exceptions ───────────────────────────────────────────────────────────────

class SourceBusy(Exception):
    """Another runner holds the lease for this source and it has not expired."""


class LeaseLost(Exception):
    """The runner's lease was taken by another process (expired and superseded)."""


class CheckpointMoved(Exception):
    """The committed checkpoint changed between the fetch and the ingest_batch call."""


class CursorStalled(Exception):
    """The adapter returned has_more=True but did not advance the cursor, or returned
    an empty batch with has_more=True."""


class AdapterContractError(Exception):
    """The adapter violated its contract (oversized batch, wrong source, etc.)."""


# ── Clock ─────────────────────────────────────────────────────────────────────

def utc_now() -> datetime:
    return datetime.now(UTC)


# ── Owner string ──────────────────────────────────────────────────────────────

def _make_owner() -> str:
    """Stable per-process identity: ``<hostname>:<pid>:<process start epoch>``."""
    try:
        hostname = socket.gethostname()
    except OSError:
        hostname = "unknown"
    pid = os.getpid()
    # process start time (best-effort; fall back to import time)
    try:
        import psutil  # optional
        start_epoch = int(psutil.Process(pid).create_time())
    except Exception:
        start_epoch = int(time.time())
    return f"{hostname}:{pid}:{start_epoch}"


# ── Connection ────────────────────────────────────────────────────────────────

def connect(path: Optional[Path] = None) -> sqlite3.Connection:
    """Return a new SQLite connection to the Olo database.

    Sets WAL mode, foreign keys, busy timeout, and synchronous=FULL.
    Creates the DB file at mode 0o600 and restricts the parent directory to
    0o700 on POSIX.  Rules for the parent directory (POSIX only):

    - **New directory** (did not exist): Olo creates it at 0o700.
    - **Existing directory owned by this process** (st_uid == geteuid()):
      Olo chmods it to 0o700 to enforce the security invariant, or to 2750
      when it is a shared ledger directory (setgid; group read, never write).
    - **Sticky + world-writable** (e.g. ``/tmp``): refused.  Such directories
      let any process unlink the DB file.
    - **Owned by a different uid**: refused.  Chmoding a foreign directory
      is a privilege escalation.

    Raises:
        ValueError: for the two refusal cases above.
    """
    import stat as _stat

    db = path or db_path()

    if os.name != "nt":
        if db.parent.exists():
            parent_st = db.parent.stat()
            parent_mode = parent_st.st_mode

            # Refuse sticky + world-writable (e.g. /tmp)
            if bool(parent_mode & _stat.S_ISVTX) and bool(parent_mode & _stat.S_IWOTH):
                raise ValueError(
                    f"Refusing to place Olo DB in world-writable sticky directory "
                    f"{str(db.parent)!r}.  Use an application-owned path "
                    f"(e.g. a subdirectory of the application home)."
                )
            # Refuse if owned by a different user — chmoding a foreign directory
            # would be a privilege escalation.
            if parent_st.st_uid != os.geteuid():
                raise ValueError(
                    f"Refusing to place Olo DB in a directory owned by uid "
                    f"{parent_st.st_uid} (current uid={os.geteuid()}): "
                    f"{str(db.parent)!r}.  Use a path owned by this process."
                )
            # Existing directory owned by us: enforce 0700 (2750 when shared)
            db.parent.mkdir(parents=True, exist_ok=True)
            restrict_dir(db.parent)
        else:
            # New directory: Olo creates it secured
            db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(str(db.parent), 0o700)
    else:
        db.parent.mkdir(parents=True, exist_ok=True)

    shared = os.name != "nt" and is_shared_dir(db.parent.stat().st_mode)
    conn = sqlite3.connect(str(db), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    if shared:
        # Readers in the ledger group open it read-only and cannot create the -wal and -shm
        # files; closing the last connection must not delete them (Python 3.12+).
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)

    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=FULL")

    # Set file permissions after creation.  SQLite gives the -wal and -shm files the
    # database's own mode whatever the umask, so they follow (test_ledger_secrets.py).
    # Never reopened to the group while older operator secrets may be in the files.
    if os.name != "nt":
        wanted = (
            SHARED_FILE_MODE
            if shared and not secrets_pending_marker(db).exists()
            else 0o600
        )
        if _stat.S_IMODE(db.stat().st_mode) != wanted:
            os.chmod(str(db), wanted)

    return conn


# ── Schema DDL (each statement separate to avoid trigger-body semicolon splits)
_DDL_STATEMENTS = [
    "CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)",
    """CREATE TABLE IF NOT EXISTS ingest_runs (
    id            TEXT PRIMARY KEY,
    source        TEXT NOT NULL,
    owner         TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL CHECK (status IN
                    ('running','succeeded','partial','failed','abandoned')),
    batches       INTEGER NOT NULL DEFAULT 0,
    fetched       INTEGER NOT NULL DEFAULT 0,
    inserted      INTEGER NOT NULL DEFAULT 0,
    duplicates    INTEGER NOT NULL DEFAULT 0,
    conflicts     INTEGER NOT NULL DEFAULT 0,
    error         TEXT
)""",
    "CREATE INDEX IF NOT EXISTS idx_runs_source_status ON ingest_runs(source, status)",
    """CREATE TABLE IF NOT EXISTS source_leases (
    source      TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL REFERENCES ingest_runs(id),
    owner       TEXT NOT NULL,
    acquired_at TEXT NOT NULL,
    expires_at  TEXT NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS signals (
    id              INTEGER PRIMARY KEY,
    source          TEXT NOT NULL,
    external_id     TEXT NOT NULL,
    kind            TEXT NOT NULL,
    occurred_at     TEXT NOT NULL,
    subject         TEXT,
    payload         TEXT NOT NULL,
    content_sha256  TEXT NOT NULL,
    schema_version  INTEGER NOT NULL,
    ingested_at     TEXT NOT NULL,
    run_id          TEXT NOT NULL REFERENCES ingest_runs(id),
    UNIQUE (source, external_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_signals_kind_time ON signals(kind, occurred_at)",
    """CREATE TABLE IF NOT EXISTS sync_checkpoints (
    source      TEXT PRIMARY KEY,
    cursor      TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    run_id      TEXT NOT NULL REFERENCES ingest_runs(id)
)""",
    """CREATE TABLE IF NOT EXISTS audit_events (
    id            INTEGER PRIMARY KEY,
    at            TEXT NOT NULL,
    actor         TEXT NOT NULL,
    action        TEXT NOT NULL,
    subject_type  TEXT,
    subject_id    TEXT,
    detail        TEXT NOT NULL
)""",
    # What the purge rule looks entries up by (olo.purges).
    "CREATE INDEX IF NOT EXISTS idx_audit_action_at ON audit_events(action, at)",
    # An event's revisions, by the provider's identifier (A27).
    "CREATE INDEX IF NOT EXISTS idx_signals_event ON signals"
    " (source, json_extract(payload, '$.event_id'))"
    " WHERE kind IN ('calendar.event.cancelled','calendar.event.changed')",
    # Present once a reconciliation has completed (A25; olo.blobs reads nothing purged before).
    """CREATE TABLE IF NOT EXISTS purge_reconciliation (
    id            INTEGER PRIMARY KEY CHECK (id = 1),
    completed_at  TEXT NOT NULL
)""",
    # Triggers — kept as full multi-statement strings; conn.execute handles them
    "CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_events BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END",
    # M2b §2.1: content blobs (schema v2)
    """CREATE TABLE IF NOT EXISTS content_blobs (
    source      TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    media_type  TEXT NOT NULL,
    size        INTEGER NOT NULL,
    encoding    TEXT NOT NULL CHECK (encoding IN ('identity','zlib')),
    data        BLOB NOT NULL,
    created_at  TEXT NOT NULL,
    run_id      TEXT NOT NULL REFERENCES ingest_runs(id),
    PRIMARY KEY (source, sha256)
)""",
    "CREATE INDEX IF NOT EXISTS idx_blobs_run ON content_blobs(run_id)",
    # M3.0 §C2: projection ledger tracks which Olo signals are confirmed in Hindsight
    """CREATE TABLE IF NOT EXISTS hindsight_projection (
    signal_id      TEXT NOT NULL,
    bank_id        TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    operation_id   TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('pending','confirmed','failed')),
    confirmed_at   TEXT,
    PRIMARY KEY (signal_id, bank_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_proj_bank_status ON hindsight_projection(bank_id, status)",
    # Post-audit batch 4: an operator re-queue of a document out of retain
    # attempts (olo.requeue); failures before it no longer count.
    """CREATE TABLE IF NOT EXISTS hindsight_requeues (
    document_id  TEXT NOT NULL,
    bank_id      TEXT NOT NULL,
    requeued_at  TEXT NOT NULL,
    PRIMARY KEY (document_id, bank_id, requeued_at)
)""",
    # S2: in-flight signal resolution tracking.
    # One row per (signal_id, source). Records identity and commitment processing
    # outcomes without duplicating evidence already in signals/contacts/ledger.
    # Idempotent: INSERT OR IGNORE creates the row once; subsequent stages UPDATE it.
    """CREATE TABLE IF NOT EXISTS signal_resolution (
    signal_id           TEXT NOT NULL,
    source              TEXT NOT NULL,
    -- Identity resolution outcome
    identity_status     TEXT NOT NULL DEFAULT 'pending'
        CHECK (identity_status IN ('pending','resolved','unresolved','ambiguous','skipped','failed')),
    contact_id          TEXT,           -- canonical cid_... when identity_status='resolved'
    identity_reason     TEXT,           -- human-readable explanation when not resolved
    -- Commitment processing outcome (populated by S4 extraction stage)
    commitment_status   TEXT NOT NULL DEFAULT 'pending'
        CHECK (commitment_status IN ('pending','resolved','unresolved','skipped','failed')),
    commitment_id       TEXT,           -- ledger commitment_id when resolved
    commitment_version  INTEGER,        -- ledger version when resolved
    commitment_reason   TEXT,           -- explanation when not resolved
    commitment_outcome  TEXT,           -- S5 detailed outcome (see olo.commitments)
    commitment_attempts INTEGER NOT NULL DEFAULT 0,  -- S5 extraction attempts
    -- Timing
    processed_at        TEXT,           -- when last processing stage ran
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    PRIMARY KEY (signal_id, source)
)""",
    "CREATE INDEX IF NOT EXISTS idx_signal_resolution_status ON signal_resolution (source, identity_status, commitment_status)",
    # X2 decision A: a signal's participants (olo.participants), one row per resolved contact.
    """CREATE TABLE IF NOT EXISTS signal_participants (
    source      TEXT NOT NULL,
    signal_id   TEXT NOT NULL,
    contact_id  TEXT NOT NULL,
    role        TEXT NOT NULL CHECK (role IN
        ('from','to','cc','bcc','organizer','attendee','counterparty')),
    PRIMARY KEY (source, signal_id, contact_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_signal_participants_contact"
    " ON signal_participants (contact_id)",
    # X2: every address a signal names, as each header names it, with its recorded disposition
    # and an operator's decision on a contested one (olo.participants).
    """CREATE TABLE IF NOT EXISTS signal_addresses (
    source       TEXT NOT NULL,
    signal_id    TEXT NOT NULL,
    role         TEXT NOT NULL CHECK (role IN ('from','to','cc','bcc','organizer','attendee')),
    email        TEXT NOT NULL,
    name         TEXT NOT NULL DEFAULT '',
    disposition  TEXT NOT NULL CHECK (disposition IN ('own','participant','contested','unknown')),
    contact_id   TEXT,
    decided_contact_id TEXT,
    decision_id  INTEGER,
    PRIMARY KEY (source, signal_id, role, email)
)""",
    "CREATE INDEX IF NOT EXISTS idx_signal_addresses_email ON signal_addresses (email, disposition)",
    # S5 part 3: Hindsight operation tracking, persisted budget window and
    # business/bank binding (additive; see olo.projection and olo.activation).
    """CREATE TABLE IF NOT EXISTS hindsight_operations (
    operation_id  TEXT NOT NULL PRIMARY KEY,
    bank_id       TEXT NOT NULL,
    source        TEXT NOT NULL,
    submitted_at  TEXT NOT NULL,
    doc_count     INTEGER NOT NULL,
    prose_count   INTEGER NOT NULL,
    status        TEXT NOT NULL
        CHECK (status IN ('submitted','completed','failed','cancelled','lost')),
    settled_at    TEXT,
    detail        TEXT
)""",
    "CREATE INDEX IF NOT EXISTS idx_hs_ops_bank_status ON hindsight_operations (bank_id, status)",
    """CREATE TABLE IF NOT EXISTS hindsight_operation_docs (
    operation_id  TEXT NOT NULL,
    document_id   TEXT NOT NULL,
    PRIMARY KEY (operation_id, document_id)
)""",
    "CREATE INDEX IF NOT EXISTS idx_hs_op_docs_doc ON hindsight_operation_docs (document_id)",
    """CREATE TABLE IF NOT EXISTS hindsight_budget_window (
    bank_id                 TEXT NOT NULL PRIMARY KEY,
    window_start            TEXT NOT NULL,
    baseline_input_tokens   INTEGER NOT NULL,
    baseline_output_tokens  INTEGER NOT NULL
)""",
    # Post-audit batch 1: every hour bucket of the bank's LLM trace Olo has
    # seen, at its largest value.  Hindsight ages trace rows out after a day;
    # these rows keep a rolling budget window from losing spend.
    """CREATE TABLE IF NOT EXISTS hindsight_usage_hours (
    bank_id        TEXT NOT NULL,
    hour           TEXT NOT NULL,
    input_tokens   INTEGER NOT NULL,
    output_tokens  INTEGER NOT NULL,
    seen_at        TEXT NOT NULL,
    PRIMARY KEY (bank_id, hour)
)""",
    # Post-audit batch 2: each Gmail message's current mailbox state
    # (active / trash / spam / deleted) from history signals, ordered by
    # history id.  Evidence is never deleted; see olo.message_state.
    """CREATE TABLE IF NOT EXISTS gmail_message_state (
    source      TEXT NOT NULL,
    message_id  TEXT NOT NULL,
    state       TEXT NOT NULL CHECK (state IN ('active','trash','spam','deleted')),
    label_ids   TEXT NOT NULL DEFAULT '[]',
    history_id  INTEGER,
    changed_at  TEXT NOT NULL,
    PRIMARY KEY (source, message_id)
)""",
    # Post-audit batch 1: last outcome of each pipeline stage per source, so
    # degradation is visible (`hermes olo status`) and survives restarts.
    """CREATE TABLE IF NOT EXISTS pipeline_health (
    source               TEXT NOT NULL,
    stage                TEXT NOT NULL,
    last_attempt_at      TEXT NOT NULL,
    last_success_at      TEXT,
    status               TEXT NOT NULL CHECK (status IN ('ok','degraded','failed','disabled')),
    detail               TEXT NOT NULL DEFAULT '{}',
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    needs_operator       TEXT,
    PRIMARY KEY (source, stage)
)""",
    """CREATE TABLE IF NOT EXISTS olo_bindings (
    name      TEXT NOT NULL PRIMARY KEY
                  CHECK (name IN ('business_id','hindsight_bank_id','hindsight_business_bank_id')),
    value     TEXT NOT NULL,
    bound_at  TEXT NOT NULL
)""",
]


#: S5 additive columns on signal_resolution.  Nullable/defaulted, so they are
#: added in place to v5 databases without a version bump or data migration.
_S5_RESOLUTION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("commitment_outcome", "TEXT"),
    ("commitment_attempts", "INTEGER NOT NULL DEFAULT 0"),
    # X2 decision A: 1 once the row's participants are settled (olo.participants); NULL for a
    # row settled under the one-counterparty rule, read as its contact until migrated.
    ("participants_rule", "INTEGER"),
)
#: Hindsight operations are retains (documents), bank consolidations, mental-model creations
#: and refreshes (X1 remediation, F6), and operations the server ran that olo.db did not record,
#: cancelled at a budget stop (``server``).
_S5_OPERATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("kind", "TEXT NOT NULL DEFAULT 'retain'"
             " CHECK (kind IN ('retain','consolidation','mental_model','server'))"),
)


def _add_missing_columns(
    conn: sqlite3.Connection, table: str, columns: tuple[tuple[str, str], ...],
) -> None:
    present = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for name, decl in columns:
        if name not in present:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def _widen_operation_kinds(conn: sqlite3.Connection) -> None:
    """Admit the operation kinds of ``_S5_OPERATION_COLUMNS`` in a database whose ``kind``
    CHECK predates them: SQLite cannot change a column's CHECK in place, so the table is
    rebuilt once, every row kept in its order (rowid order is insertion order, which the
    consolidation retry bound reads)."""
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table'"
                       " AND name='hindsight_operations'").fetchone()[0]
    if "'mental_model'" in sql:
        return
    columns = [r[1] for r in conn.execute("PRAGMA table_info(hindsight_operations)")]
    before = conn.execute("SELECT COUNT(*) FROM hindsight_operations").fetchone()[0]
    conn.execute("ALTER TABLE hindsight_operations RENAME TO hindsight_operations_pre_x1r")
    conn.execute(next(d for d in _DDL_STATEMENTS
                      if d.startswith("CREATE TABLE IF NOT EXISTS hindsight_operations (")))
    _add_missing_columns(conn, "hindsight_operations", _S5_OPERATION_COLUMNS)
    names = ", ".join(columns)
    conn.execute(f"INSERT INTO hindsight_operations ({names}) SELECT {names}"
                 " FROM hindsight_operations_pre_x1r ORDER BY rowid")
    if conn.execute("SELECT COUNT(*) FROM hindsight_operations").fetchone()[0] != before:
        raise sqlite3.IntegrityError("hindsight_operations rows were not all kept")
    conn.execute("DROP TABLE hindsight_operations_pre_x1r")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_hs_ops_bank_status"
                 " ON hindsight_operations (bank_id, status)")


def _adopt_replacement_contract(conn: sqlite3.Connection) -> None:
    """Olo never replaces a Hindsight document in place (olo.hindsight_replace): the outbox
    records what each server copy can be (``server_basis``).  Added once; a confirmation made
    before it was a retain over an earlier rendering, which Hindsight's delta retain may have
    left holding that rendering's facts, so it is no confirmation: each such document is
    replaced once under the contract (deleted, confirmed absent, retained anew), its rendering
    changed or not.  An operation in flight now cannot confirm its documents either (their
    basis is unknown)."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(hindsight_projection)")}
    if "server_basis" in present:
        return
    conn.execute("ALTER TABLE hindsight_projection ADD COLUMN server_basis TEXT")
    conn.execute("UPDATE hindsight_projection SET status='failed', confirmed_at=NULL"
                 " WHERE status='confirmed'")


def _track_unknown_submissions(conn: sqlite3.Connection) -> None:
    """A retain whose submission raised was recorded failed before X2's asynchronous-operation
    contract, whatever the error: the server may have accepted it (a lost reply).  Each is
    tracked as submitted again, so polling settles it by evidence — terminal, cancelled on
    timeout, or not found (lost) — and it never writes untracked (olo.hindsight_unsettled).
    Idempotent: Olo no longer records a submission so."""
    conn.execute("UPDATE hindsight_operations SET status='submitted', settled_at=NULL,"
                 " detail='outcome unknown (recorded failed before X2): polled'"
                 " WHERE kind='retain' AND status='failed' AND detail LIKE 'submit failed:%'")


def migrate(conn: Optional[sqlite3.Connection] = None,
            path: Optional[Path] = None) -> None:
    """Create or upgrade schema; idempotent.

    v1 → v2: adds content_blobs table (M2b §2.1).
    v2 → v3: adds hindsight_projection table (M3.0 §C2).
    v3 → v4: added the benchmark feeder's entity_metadata table (M3.0 P3); since X1 that
             table is the benchmark extractor's own (olo.m3.entity_extractor) and is not
             created here (an existing one is left as it is, unread).
    v4 → v5: adds signal_resolution table (S2 in-flight tracking).
    Runs in one transaction. Opens a new connection if *conn* is None.

    Then removes any copy of purged content an earlier build stored again (A25, olo.purges): every
    process that writes this database, and every worker run, calls this before anything else.
    """
    close_after = conn is None
    if conn is None:
        conn = connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for stmt in _DDL_STATEMENTS:
            conn.execute(stmt)
        _add_missing_columns(conn, "signal_resolution", _S5_RESOLUTION_COLUMNS)
        _add_missing_columns(conn, "hindsight_operations", _S5_OPERATION_COLUMNS)
        _widen_operation_kinds(conn)
        _adopt_replacement_contract(conn)
        _track_unknown_submissions(conn)
        from olo.hindsight_derived import adopt as adopt_scope_invalidation
        adopt_scope_invalidation(conn)
        from olo.hindsight.refresh import adopt as adopt_refresh_order
        adopt_refresh_order(conn)
        from olo.hindsight.lifecycle import adopt as adopt_lifecycle_order
        adopt_lifecycle_order(conn)
        from olo.canonical import adopt as adopt_canonical
        adopt_canonical(conn)
        from olo.discovery.items import adopt as adopt_work_items
        adopt_work_items(conn)
        from olo.discovery.evidence import adopt as adopt_decision_evidence
        adopt_decision_evidence(conn)
        from olo.discovery.thresholds import adopt as adopt_thresholds
        adopt_thresholds(conn)
        from olo.promises.records import adopt as adopt_promises
        adopt_promises(conn)
        from olo.models.usage import adopt as adopt_model_usage
        adopt_model_usage(conn)
        from olo.models.answers import adopt as adopt_model_answers
        adopt_model_answers(conn)
        from olo.boundary import adopt as adopt_activations
        adopt_activations(conn)
        from olo.waits.records import adopt as adopt_waits
        adopt_waits(conn)
        from olo.purges.derived import adopt as adopt_derived_texts
        adopt_derived_texts(conn)
        from olo.attempts import adopt as adopt_attempts
        from olo.clock import adopt as adopt_clock
        adopt_clock(conn)
        adopt_attempts(conn)
        # Ensure exactly one schema_version row; upgrade v1 → v2 in-place
        row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO schema_version(version) VALUES (?)",
                (_SCHEMA_VERSION,),
            )
        elif row["version"] < _SCHEMA_VERSION:
            # In-place upgrade: DDL above is already idempotent (CREATE IF NOT EXISTS)
            conn.execute(
                "UPDATE schema_version SET version = ?",
                (_SCHEMA_VERSION,),
            )
        conn.execute("COMMIT")
        from olo.purges import reconcile
        reconcile(conn)
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        if close_after:
            conn.close()


# ── Audit helper ─────────────────────────────────────────────────────────────

def _audit(conn: sqlite3.Connection, actor: str, action: str,
           detail: dict, *, subject_type: str | None = None,
           subject_id: str | None = None, now: datetime | None = None) -> None:
    """Append one audit event (within an open transaction)."""
    ts = format_utc(now or utc_now())
    conn.execute(
        "INSERT INTO audit_events(at, actor, action, subject_type, subject_id, detail)"
        " VALUES (?,?,?,?,?,?)",
        (ts, actor, action, subject_type, subject_id, canonical_json(detail)),
    )


# ── Lease operations ──────────────────────────────────────────────────────────

def acquire_run(
    source: str,
    owner: str,
    conn: sqlite3.Connection,
    clock: Callable[[], datetime] = utc_now,
    ttl: int = DEFAULT_LEASE_TTL,
) -> str:
    """Acquire the source lease and create an ingest_run row.

    Returns the new run_id.
    Raises SourceBusy if the source is already leased by a live run.
    """
    now = clock()
    run_id = str(uuid.uuid4())
    now_str = format_utc(now)
    expires_str = format_utc(
        datetime.fromtimestamp(now.timestamp() + ttl, tz=UTC)
    )

    conn.execute("BEGIN IMMEDIATE")
    try:
        lease = conn.execute(
            "SELECT run_id, owner, expires_at FROM source_leases WHERE source = ?",
            (source,),
        ).fetchone()

        if lease is not None:
            # Is the existing lease still live?
            lease_expires = datetime.fromisoformat(
                lease["expires_at"]
            )
            if lease_expires > now:
                # Lease is live — this source is busy
                _audit(conn, f"runner:{source}", "run.skipped_busy", {
                    "holder_run_id": lease["run_id"],
                    "holder_owner": lease["owner"],
                    "expires_at": lease["expires_at"],
                }, subject_type="run", subject_id=lease["run_id"], now=now)
                conn.execute("COMMIT")
                raise SourceBusy(
                    f"source {source!r} is held by run {lease['run_id']} "
                    f"(owner={lease['owner']}, expires={lease['expires_at']})"
                )

            # Lease expired — abandon all running rows for this source
            running_rows = conn.execute(
                "SELECT id FROM ingest_runs WHERE source = ? AND status = 'running'",
                (source,),
            ).fetchall()
            for row in running_rows:
                conn.execute(
                    "UPDATE ingest_runs SET status='abandoned', finished_at=?, "
                    "error='lease expired' WHERE id = ? AND status='running'",
                    (now_str, row["id"]),
                )
                _audit(conn, f"runner:{source}", "run.abandoned", {
                    "abandoned_run_id": row["id"],
                    "reason": "lease expired",
                }, subject_type="run", subject_id=row["id"], now=now)

        # Insert the new run row
        conn.execute(
            "INSERT INTO ingest_runs(id, source, owner, started_at, status)"
            " VALUES (?,?,?,?,?)",
            (run_id, source, owner, now_str, "running"),
        )
        # Upsert the lease
        conn.execute(
            "INSERT INTO source_leases(source, run_id, owner, acquired_at, expires_at)"
            " VALUES (?,?,?,?,?)"
            " ON CONFLICT(source) DO UPDATE SET"
            "   run_id=excluded.run_id,"
            "   owner=excluded.owner,"
            "   acquired_at=excluded.acquired_at,"
            "   expires_at=excluded.expires_at",
            (source, run_id, owner, now_str, expires_str),
        )
        _audit(conn, f"runner:{source}", "run.started", {
            "run_id": run_id,
            "owner": owner,
        }, subject_type="run", subject_id=run_id, now=now)
        conn.execute("COMMIT")
        return run_id
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


def renew_lease(
    source: str,
    run_id: str,
    conn: sqlite3.Connection,
    clock: Callable[[], datetime] = utc_now,
    ttl: int = DEFAULT_LEASE_TTL,
) -> None:
    """Extend the lease for *run_id*; raises LeaseLost if superseded or expired."""
    now = clock()
    new_expires = format_utc(
        datetime.fromtimestamp(now.timestamp() + ttl, tz=UTC)
    )
    conn.execute("BEGIN IMMEDIATE")
    try:
        lease = conn.execute(
            "SELECT run_id, expires_at FROM source_leases WHERE source = ?",
            (source,),
        ).fetchone()
        if lease is None or lease["run_id"] != run_id:
            conn.execute("ROLLBACK")
            raise LeaseLost(
                f"lease for source {source!r} no longer belongs to run {run_id!r}"
            )
        lease_expires = datetime.fromisoformat(
            lease["expires_at"]
        )
        if lease_expires <= now:
            conn.execute("ROLLBACK")
            raise LeaseLost(
                f"lease for source {source!r} run {run_id!r} has expired"
            )
        conn.execute(
            "UPDATE source_leases SET expires_at = ? WHERE source = ?",
            (new_expires, source),
        )
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


def finish_run(
    source: str,
    run_id: str,
    status: str,
    conn: sqlite3.Connection,
    clock: Callable[[], datetime] = utc_now,
    error: Optional[str] = None,
) -> bool:
    """Mark the run as terminal and release the lease.

    Returns True if the row was updated (run was still 'running' when called).
    Returns False if the run was already abandoned by a successor — in that
    case the caller must NOT report success to its own caller.
    """
    now_str = format_utc(clock())
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = conn.execute(
            "UPDATE ingest_runs SET status=?, finished_at=?, error=?"
            " WHERE id=? AND status='running'",
            (status, now_str, error, run_id),
        )
        updated = result.rowcount > 0
        if updated:
            conn.execute(
                "DELETE FROM source_leases WHERE source=? AND run_id=?",
                (source, run_id),
            )
            action_map = {
                "succeeded": "run.succeeded",
                "partial": "run.partial",
                "failed": "run.failed",
            }
            action = action_map.get(status, f"run.{status}")
            detail: dict = {"run_id": run_id}
            if error:
                detail["error"] = error
            _audit(conn, f"runner:{source}", action, detail,
                   subject_type="run", subject_id=run_id,
                   now=datetime.fromisoformat(now_str))
        conn.execute("COMMIT")
        return updated
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise


# ── Blob helpers (§2.1) ───────────────────────────────────────────────────────

_ZLIB_MIN_SAVING = 0.10  # compress only when it saves ≥ 10 %


def _compress_blob(data: bytes) -> tuple[bytes, str]:
    """Return (stored_bytes, encoding).  Uses zlib when it saves ≥ 10 %."""
    compressed = zlib.compress(data, level=6)
    if len(compressed) < len(data) * (1 - _ZLIB_MIN_SAVING):
        return compressed, "zlib"
    return data, "identity"


def _insert_blob(
    conn: sqlite3.Connection,
    source: str,
    blob: ContentBlob,
    run_id: str,
    now_str: str,
) -> None:
    """INSERT OR IGNORE one blob row keyed (source, sha256)."""
    stored_data, encoding = _compress_blob(blob.data)
    conn.execute(
        "INSERT OR IGNORE INTO content_blobs"
        "(source, sha256, media_type, size, encoding, data, created_at, run_id)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (
            source,
            blob.sha256,
            blob.media_type,
            len(blob.data),          # always store uncompressed size
            encoding,
            stored_data,
            now_str,
            run_id,
        ),
    )


def _withheld(
    conn: sqlite3.Connection, source: str, signals: tuple[NormalizedSignal, ...],
) -> frozenset[str]:
    """The records among *signals* whose content the owner purged (olo.purges): each is stored as
    it came, without that content."""
    from olo.purges import Copy, covered
    copies = [Copy(s.external_id, s.kind, s.payload, lambda s=s: s.blobs[0].data)
              for s in signals if s.blobs]
    return frozenset(covered(conn, source, copies) if copies else ())


# ── Atomic ingest ──────────────────────────────────────────────────────────────

def ingest_batch(
    source: str,
    run_id: str,
    batch_signals: tuple[NormalizedSignal, ...],
    next_cursor: Optional[str],
    expected_cursor: Optional[str],
    conn: sqlite3.Connection,
    clock: Callable[[], datetime] = utc_now,
    _fault: Optional[Callable[[str], None]] = None,
    pending_audit_events: tuple[dict, ...] = (),
) -> tuple[int, int, int]:
    """Atomically commit one batch: blobs + signals + checkpoint + counter update.

    pending_audit_events: adapter-generated audit events (e.g. backfill.completed,
    gmail.history_gap) to be written atomically with the checkpoint.  Each dict
    must have 'actor', 'action', and 'detail' keys; optional 'subject_type' and
    'subject_id' keys are forwarded to _audit.  Written inside the same
    BEGIN IMMEDIATE … COMMIT block as signals and the checkpoint so they are
    committed exactly once — rolled back on any failure, written on retry.

    The content of a message the owner purged is not stored; its records are (A23).  The
    purge is read inside the transaction, so none can commit between that and the storing
    (A24).

    Returns (inserted, duplicates, conflicts).
    Raises LeaseLost, CheckpointMoved, AdapterContractError, or any exception
    from _fault injection.

    _fault is called at named checkpoints for failure injection tests only.
    Production callers never pass _fault.
    """
    now = clock()
    now_str = format_utc(now)
    inserted = duplicates = conflicts = 0

    # Pre-flight: batch blob byte cap (§2.2)
    total_blob_bytes = sum(
        len(b.data) for sig in batch_signals for b in (sig.blobs or ())
    )
    if total_blob_bytes > MAX_BATCH_BLOB_BYTES:
        raise AdapterContractError(
            f"batch blob bytes {total_blob_bytes} exceed MAX_BATCH_BLOB_BYTES "
            f"({MAX_BATCH_BLOB_BYTES})"
        )

    conn.execute("BEGIN IMMEDIATE")
    try:
        # 0. Verify lease is still ours
        lease = conn.execute(
            "SELECT run_id, expires_at FROM source_leases WHERE source = ?",
            (source,),
        ).fetchone()
        if lease is None or lease["run_id"] != run_id:
            conn.execute("ROLLBACK")
            raise LeaseLost(
                f"lease for {source!r} no longer belongs to run {run_id!r}"
            )
        lease_expires = datetime.fromisoformat(
            lease["expires_at"]
        )
        if lease_expires <= now:
            conn.execute("ROLLBACK")
            raise LeaseLost(
                f"lease for {source!r} run {run_id!r} expired at {lease['expires_at']}"
            )

        # 1. Verify checkpoint hasn't moved
        cp_row = conn.execute(
            "SELECT cursor FROM sync_checkpoints WHERE source = ?",
            (source,),
        ).fetchone()
        committed_cursor = cp_row["cursor"] if cp_row else None
        if committed_cursor != expected_cursor:
            conn.execute("ROLLBACK")
            raise CheckpointMoved(
                f"expected cursor {expected_cursor!r} but committed is "
                f"{committed_cursor!r} for source {source!r}"
            )

        # 1b. Insert blobs (before signals, same transaction; INSERT OR IGNORE)
        #     Also validate that every content_ref sha256 is satisfiable.
        withheld = _withheld(conn, source, batch_signals)
        for signal in batch_signals:
            if signal.source != source:
                conn.execute("ROLLBACK")
                raise AdapterContractError(
                    f"signal source {signal.source!r} != run source {source!r}"
                )
            # Insert each blob
            for blob in (() if signal.external_id in withheld else signal.blobs or ()):
                _insert_blob(conn, source, blob, run_id, now_str)

            # Validate refs: every content_ref sha256 must exist in this batch
            # or already be stored for this source.
            refs = signal.payload.get("content_refs")
            if refs:
                batch_sha256s = {b.sha256 for b in (signal.blobs or ())}
                for ref in refs:
                    ref_sha256 = ref.get("sha256") if isinstance(ref, dict) else None
                    if not ref_sha256:
                        continue
                    if ref_sha256 in batch_sha256s:
                        continue
                    # Check whether it's already stored for this source
                    stored = conn.execute(
                        "SELECT 1 FROM content_blobs WHERE source=? AND sha256=?",
                        (source, ref_sha256),
                    ).fetchone()
                    if stored is None:
                        conn.execute("ROLLBACK")
                        raise AdapterContractError(
                            f"content_ref sha256 {ref_sha256!r} in signal "
                            f"{signal.external_id!r} is not in this batch and "
                            f"not stored for source {source!r}"
                        )

        if _fault:
            _fault("after_blobs")

        # 2. Insert signals
        for signal in batch_signals:
            sha = signal.content_sha256()
            result = conn.execute(
                "INSERT INTO signals"
                "(source, external_id, kind, occurred_at, subject, payload,"
                " content_sha256, schema_version, ingested_at, run_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(source, external_id) DO NOTHING",
                (
                    signal.source,
                    signal.external_id,
                    signal.kind,
                    format_utc(signal.occurred_at),
                    signal.subject,
                    canonical_json(dict(signal.payload)),
                    sha,
                    signal.schema_version,
                    now_str,
                    run_id,
                ),
            )
            if result.rowcount == 0:
                # Duplicate or conflict
                stored = conn.execute(
                    "SELECT content_sha256 FROM signals"
                    " WHERE source=? AND external_id=?",
                    (signal.source, signal.external_id),
                ).fetchone()
                if stored and stored["content_sha256"] == sha:
                    duplicates += 1
                else:
                    conflicts += 1
                    stored_sha = stored["content_sha256"] if stored else None
                    _audit(conn, f"runner:{source}", "signal.conflict", {
                        "external_id": signal.external_id,
                        "stored_sha256": stored_sha,
                        "new_sha256": sha,
                    }, subject_type="signal",
                           subject_id=signal.external_id, now=now)
            else:
                inserted += 1

        if _fault:
            _fault("after_signals")

        # 3. Update checkpoint
        if next_cursor is not None:
            conn.execute(
                "INSERT INTO sync_checkpoints(source, cursor, updated_at, run_id)"
                " VALUES (?,?,?,?)"
                " ON CONFLICT(source) DO UPDATE SET"
                "   cursor=excluded.cursor,"
                "   updated_at=excluded.updated_at,"
                "   run_id=excluded.run_id",
                (source, next_cursor, now_str, run_id),
            )

        if _fault:
            _fault("after_checkpoint")

        # 4. Update run counters
        conn.execute(
            "UPDATE ingest_runs SET"
            "  batches  = batches  + 1,"
            "  fetched  = fetched  + ?,"
            "  inserted = inserted + ?,"
            "  duplicates = duplicates + ?,"
            "  conflicts  = conflicts  + ?"
            " WHERE id = ?",
            (len(batch_signals), inserted, duplicates, conflicts, run_id),
        )

        # 4b. Commit adapter-generated audit events atomically with the batch.
        # These are events like backfill.completed or gmail.history_gap that the
        # adapter set in FetchBatch.pending_audit_events.  Writing them here
        # (inside BEGIN IMMEDIATE … COMMIT) guarantees atomicity: they are
        # committed exactly once with the checkpoint, and rolled back on failure.
        for evt in pending_audit_events:
            _audit(
                conn,
                evt.get("actor", f"adapter:{source}"),
                evt.get("action", "adapter.event"),
                evt.get("detail", {}),
                subject_type=evt.get("subject_type"),
                subject_id=evt.get("subject_id"),
                now=now,
            )

        # 5. Audit batch commit
        _audit(conn, f"runner:{source}", "batch.committed", {
            "run_id": run_id,
            "cursor_from": expected_cursor,
            "cursor_to": next_cursor,
            "inserted": inserted,
            "duplicates": duplicates,
            "conflicts": conflicts,
        }, now=now)

        if _fault:
            _fault("before_commit")

        conn.execute("COMMIT")

        if _fault:
            _fault("after_commit")

    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise

    return inserted, duplicates, conflicts


# ── Read helpers ──────────────────────────────────────────────────────────────

def get_checkpoint(source: str, conn: sqlite3.Connection) -> Optional[str]:
    """Return the committed cursor for *source*, or None."""
    row = conn.execute(
        "SELECT cursor FROM sync_checkpoints WHERE source = ?", (source,)
    ).fetchone()
    return row["cursor"] if row else None


def count_signals(source: str, conn: sqlite3.Connection) -> int:
    """Return the total number of ingested signals for *source*."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM signals WHERE source = ?", (source,)
    ).fetchone()
    return row["n"]


def get_run(run_id: str, conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
    """Return the ingest_run row for *run_id*, or None."""
    return conn.execute(
        "SELECT * FROM ingest_runs WHERE id = ?", (run_id,)
    ).fetchone()


def get_lease(source: str, conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
    """Return the lease row for *source*, or None."""
    return conn.execute(
        "SELECT * FROM source_leases WHERE source = ?", (source,)
    ).fetchone()


def signal_by_handle(conn: sqlite3.Connection, handle: str) -> Optional[sqlite3.Row]:
    """The stored signal a canonical handle (``sig:<source>:<external_id>``) names, or None.

    The only production lookup of a signal by handle: by source and external id together,
    never by external id alone (F8).  A legacy or malformed reference names nothing."""
    from olo.signals import parse_signal_handle
    parsed = parse_signal_handle(handle)
    if parsed is None:
        return None
    return conn.execute(
        "SELECT id, source, external_id, kind, occurred_at, subject, payload, content_sha256,"
        " schema_version FROM signals WHERE source=? AND external_id=?", parsed).fetchone()


# ── Signal resolution helpers (S2) ───────────────────────────────────────────

#: Signal kinds that require commitment processing (prose/LLM-eligible).
#: All others get commitment_status='skipped' immediately.
_COMMITMENT_SIGNAL_KINDS: frozenset[str] = frozenset({
    "email.received", "email.sent", "email.content", "call.transcript",
    # Calendar events: deterministic meeting commitments (olo.calendar_commitments).
    "calendar.event.changed", "calendar.event.cancelled",
})


#: Records about a message, not communications: a label change, a deletion,
#: the calendar parts read for an invitation (olo.adapters.gmail_calendar).
#: They name no counterparty, so identity resolution would only ever leave
#: them 'unresolved' — customer-identity work that no operator can do.  Their
#: message's own signal carries its identity.
AUXILIARY_KINDS: frozenset[str] = frozenset({
    "email.labels_added", "email.labels_removed", "email.deleted", "email.calendar",
    # X2 Stage 2: a message's full content was not found when fetched (olo.canonical, R3).
    "email.content_unavailable",
})
AUXILIARY_IDENTITY_REASON = "auxiliary record of a message; its message carries the identity"


def ensure_signal_resolution(
    conn: sqlite3.Connection,
    signals: list,            # list[NormalizedSignal]; typed loosely to avoid circular
    source: str,
    now_str: str,
) -> None:
    """Create a signal_resolution row for every signal that lacks one.

    Idempotent: INSERT OR IGNORE is a no-op for signals already tracked.
    Commitment status is 'pending' for prose/LLM-eligible signal kinds and
    calendar events, and 'skipped' for other structured kinds (invoices,
    calendar list changes, label changes) that carry no commitment.  An
    auxiliary record (AUXILIARY_KINDS) skips identity as well.
    """
    for sig in signals:
        commitment_status = (
            "pending" if sig.kind in _COMMITMENT_SIGNAL_KINDS else "skipped"
        )
        aux = sig.kind in AUXILIARY_KINDS
        conn.execute(
            "INSERT OR IGNORE INTO signal_resolution"
            " (signal_id, source, identity_status, identity_reason, commitment_status,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (sig.external_id, source, "skipped" if aux else "pending",
             AUXILIARY_IDENTITY_REASON if aux else None, commitment_status, now_str, now_str),
        )


def settle_auxiliary_identities(conn: sqlite3.Connection, source: str, now_str: str) -> int:
    """Auxiliary records tracked before AUXILIARY_KINDS existed leave the
    identity queue ('skipped'); returns rows changed.  Idempotent; the caller
    commits.  A resolved or ambiguous identity is never touched."""
    marks = ",".join("?" * len(AUXILIARY_KINDS))
    return conn.execute(
        "UPDATE signal_resolution SET identity_status='skipped', identity_reason=?, updated_at=?"
        " WHERE source=? AND identity_status IN ('pending','unresolved','failed')"
        f"   AND signal_id IN (SELECT external_id FROM signals WHERE source=? AND kind IN ({marks}))",
        (AUXILIARY_IDENTITY_REASON, now_str, source, source, *sorted(AUXILIARY_KINDS))).rowcount


def record_identity_resolved(
    conn: sqlite3.Connection,
    signal_id: str,
    source: str,
    contact_id: Optional[str],
    now_str: str,
) -> int:
    """Record a successful identity resolution: *contact_id* is the sole participant, None
    when there are several (olo.participants).  Returns the rows changed (0: not pending)."""
    return conn.execute(
        "UPDATE signal_resolution"
        " SET identity_status='resolved', contact_id=?, processed_at=?, updated_at=?"
        " WHERE signal_id=? AND source=? AND identity_status='pending'",
        (contact_id, now_str, now_str, signal_id, source),
    ).rowcount


def record_identity_unresolved(
    conn: sqlite3.Connection,
    signal_id: str,
    source: str,
    reason: Optional[str],
    now_str: str,
) -> int:
    """Record that no matching contact was found for this signal; returns the rows changed."""
    return conn.execute(
        "UPDATE signal_resolution"
        " SET identity_status='unresolved', identity_reason=?,"
        "     processed_at=?, updated_at=?"
        " WHERE signal_id=? AND source=? AND identity_status='pending'",
        (reason, now_str, now_str, signal_id, source),
    ).rowcount


def record_identity_failed(
    conn: sqlite3.Connection,
    signal_id: str,
    source: str,
    reason: str,
    now_str: str,
) -> None:
    """Record a processing error during identity resolution."""
    conn.execute(
        "UPDATE signal_resolution"
        " SET identity_status='failed', identity_reason=?,"
        "     processed_at=?, updated_at=?"
        " WHERE signal_id=? AND source=? AND identity_status='pending'",
        (reason[:500], now_str, now_str, signal_id, source),
    )


def get_resolution_summary(
    conn: sqlite3.Connection,
    source: Optional[str] = None,
) -> dict:
    """Return a concise summary of signal_resolution counts.

    Returns::

        {
          "total": N,
          "identity": {"pending": n, "resolved": n, "unresolved": n, "failed": n, ...},
          "commitment": {"pending": n, "skipped": n, "resolved": n, ...},
        }
    """
    where = "WHERE source=?" if source else ""
    params: tuple = (source,) if source else ()

    id_rows = conn.execute(
        f"SELECT identity_status, COUNT(*) AS n FROM signal_resolution"
        f" {where} GROUP BY identity_status",
        params,
    ).fetchall()
    cm_rows = conn.execute(
        f"SELECT commitment_status, COUNT(*) AS n FROM signal_resolution"
        f" {where} GROUP BY commitment_status",
        params,
    ).fetchall()

    return {
        "total": sum(r["n"] for r in id_rows),
        "identity": {r["identity_status"]: r["n"] for r in id_rows},
        "commitment": {r["commitment_status"]: r["n"] for r in cm_rows},
    }


def backfill_signal_resolution(
    conn: sqlite3.Connection,
    source: str,
    now_str: str,
) -> int:
    """Create missing signal_resolution rows for already-ingested signals.

    Recovers signals whose ingest committed but whose tracking rows did not
    (a crash between ingest_batch and ensure_signal_resolution): without a
    row they would never be processed, because the checkpoint has already
    moved past them.  Idempotent (INSERT OR IGNORE); scoped to *source*.
    Returns the number of rows created.
    """
    kinds = sorted(_COMMITMENT_SIGNAL_KINDS)
    marks = ",".join("?" * len(kinds))
    cur = conn.execute(
        "INSERT OR IGNORE INTO signal_resolution"
        " (signal_id, source, identity_status, commitment_status, created_at, updated_at)"
        f" SELECT s.external_id, s.source, 'pending',"
        f"        CASE WHEN s.kind IN ({marks}) THEN 'pending' ELSE 'skipped' END, ?, ?"
        " FROM signals s"
        " LEFT JOIN signal_resolution sr"
        "   ON sr.signal_id = s.external_id AND sr.source = s.source"
        " WHERE s.source = ? AND sr.signal_id IS NULL",
        (*kinds, now_str, now_str, source),
    )
    return cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0


def get_pending_identity_signals(
    conn: sqlite3.Connection,
    source: str,
) -> list[sqlite3.Row]:
    """Return signal_resolution rows with identity_status='pending' for *source*.

    Used by the resume path to pick up signals that were ingested but not yet
    resolved (e.g. after a worker crash between ingest and resolution).
    """
    return conn.execute(
        "SELECT signal_id FROM signal_resolution"
        " WHERE source=? AND identity_status='pending'",
        (source,),
    ).fetchall()


# ── Projection ledger (M3.0 §C2) ─────────────────────────────────────────────

def record_projection(
    signal_id: str,
    bank_id: str,
    content_sha256: str,
    operation_id: str,
    conn: sqlite3.Connection,
) -> None:
    """Upsert a pending projection row.  Call before each retain batch."""
    conn.execute(
        "INSERT INTO hindsight_projection"
        "(signal_id, bank_id, content_sha256, operation_id, status)"
        " VALUES (?,?,?,?,'pending')"
        " ON CONFLICT(signal_id, bank_id) DO UPDATE SET"
        "  content_sha256=excluded.content_sha256,"
        "  operation_id=excluded.operation_id,"
        "  status='pending',"
        "  confirmed_at=NULL",
        (signal_id, bank_id, content_sha256, operation_id),
    )


def confirm_projection(
    signal_id: str,
    bank_id: str,
    conn: sqlite3.Connection,
    clock: Callable[[], datetime] = utc_now,
) -> None:
    """Mark a projection row as confirmed."""
    conn.execute(
        "UPDATE hindsight_projection SET status='confirmed', confirmed_at=?"
        " WHERE signal_id=? AND bank_id=?",
        (format_utc(clock()), signal_id, bank_id),
    )


def fail_projection(
    signal_id: str,
    bank_id: str,
    conn: sqlite3.Connection,
) -> None:
    """Mark a projection row as failed."""
    conn.execute(
        "UPDATE hindsight_projection SET status='failed'"
        " WHERE signal_id=? AND bank_id=?",
        (signal_id, bank_id),
    )


def list_unconfirmed_projections(
    bank_id: str,
    conn: sqlite3.Connection,
) -> list[dict]:
    """Return all pending or failed projection rows for *bank_id*."""
    rows = conn.execute(
        "SELECT signal_id, content_sha256, operation_id, status"
        " FROM hindsight_projection"
        " WHERE bank_id=? AND status IN ('pending','failed')"
        " ORDER BY signal_id",
        (bank_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_projection_summary(
    bank_id: str,
    conn: sqlite3.Connection,
) -> dict[str, int]:
    """Return counts by status for *bank_id*."""
    rows = conn.execute(
        "SELECT status, COUNT(*) n FROM hindsight_projection"
        " WHERE bank_id=? GROUP BY status",
        (bank_id,),
    ).fetchall()
    return {r["status"]: r["n"] for r in rows}


def purge_content(source: str, conn: sqlite3.Connection,
                  clock: Callable[[], datetime] = utc_now) -> int:
    """Delete all content blobs for *source*; return the number deleted.

    Writes an audit event, and what the purge withholds of what was written from the content
    (olo.purges.effects), inside the same transaction.
    Signals and checkpoints are NOT touched.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        n = conn.execute(
            "SELECT COUNT(*) n FROM content_blobs WHERE source=?", (source,)
        ).fetchone()["n"]
        conn.execute("DELETE FROM content_blobs WHERE source=?", (source,))
        _audit(conn, "cli:content", "content.purged", {
            "source": source,
            "deleted_count": n,
        }, subject_type="source", subject_id=source, now=clock())
        from olo.purges import record_effects
        record_effects(conn, format_utc(clock()))
        conn.execute("COMMIT")
        return n
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        raise
