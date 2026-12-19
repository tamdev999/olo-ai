"""The X1 memory tables in olo.db: the business vault, business commitments, outcome records and
the projection's bookkeeping for the business bank (documents it retired, documents waiting to be
deleted, facts it holds back, mental-model refreshes still owed).

Every table is append-only in effect: a correction is a new version, nothing is overwritten.
The worker is the only writer (I4); these modules are the only code that writes them.
"""
from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

_DDL = """
-- The owner: one verified identity at a time.  Retiring it and binding another is a deliberate
-- act; two active identities cannot exist (uk_owner_identity_active).
CREATE TABLE IF NOT EXISTS owner_identities (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    identity      TEXT NOT NULL,
    verified_via  TEXT NOT NULL,
    bound_at      TEXT NOT NULL,
    retired_at    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS uk_owner_identity_active
    ON owner_identities (retired_at IS NULL) WHERE retired_at IS NULL;

-- Owner-stated facts, verbatim, versioned.  A version with a scope belongs to that
-- counterparty only.
CREATE TABLE IF NOT EXISTS owner_facts (
    id          TEXT NOT NULL PRIMARY KEY,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS owner_fact_versions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    fact_id           TEXT NOT NULL REFERENCES owner_facts (id),
    version           INTEGER NOT NULL,
    statement         TEXT NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('stated', 'retracted')),
    scope_contact_id  TEXT,
    author            TEXT NOT NULL,
    approver          TEXT NOT NULL,
    approval          TEXT NOT NULL,
    source_handle     TEXT NOT NULL,
    stated_at         TEXT NOT NULL,
    recorded_at       TEXT NOT NULL,
    UNIQUE (fact_id, version)
);

-- The business profile: what the business is called and its time zone, as the owner stated.
CREATE TABLE IF NOT EXISTS business_profile_versions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    version        INTEGER NOT NULL UNIQUE,
    name           TEXT NOT NULL,
    time_zone      TEXT NOT NULL,
    author         TEXT NOT NULL,
    approver       TEXT NOT NULL,
    approval       TEXT NOT NULL,
    source_handle  TEXT NOT NULL,
    stated_at      TEXT NOT NULL,
    recorded_at    TEXT NOT NULL
);

-- What the business promised a counterparty (derived; never provider state).  ``outcome_id``:
-- the writer outcome that wrote the version (olo.promises; NULL: written directly);
-- ``restores``: the earlier version whose state this one brings back.
CREATE TABLE IF NOT EXISTS business_commitments (
    id          TEXT NOT NULL PRIMARY KEY,
    contact_id  TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS business_commitment_versions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    commitment_id  TEXT NOT NULL REFERENCES business_commitments (id),
    version        INTEGER NOT NULL,
    promise        TEXT NOT NULL,
    due_at         TEXT,
    status         TEXT NOT NULL CHECK (status IN ('open', 'fulfilled', 'withdrawn', 'retracted')),
    source_handle  TEXT NOT NULL,
    provenance     TEXT NOT NULL CHECK (provenance = 'derived'),
    derived_by     TEXT NOT NULL,
    recorded_at    TEXT NOT NULL,
    outcome_id     INTEGER,
    restores       INTEGER,
    UNIQUE (commitment_id, version)
);

-- A document the projection deleted from a bank because olo.db no longer wants it
-- (olo.projection._retire): a retracted or rescoped fact, a version moved to legacy storage.
CREATE TABLE IF NOT EXISTS hindsight_retirements (
    document_id  TEXT NOT NULL,
    bank_id      TEXT NOT NULL,
    retired_at   TEXT NOT NULL,
    PRIMARY KEY (document_id, bank_id, retired_at)
);

-- A document the business bank must lose that the outbox does not track (reconciliation found
-- it on the server, unwanted: an orphan outcome document, for one); olo.projection._retire
-- deletes it and removes the row.
CREATE TABLE IF NOT EXISTS hindsight_pending_retirements (
    bank_id      TEXT NOT NULL,
    document_id  TEXT NOT NULL,
    reason       TEXT NOT NULL,
    noted_at     TEXT NOT NULL,
    PRIMARY KEY (bank_id, document_id)
);

-- A bank whose mental models must be regenerated because a document they may draw on was
-- deleted (``since``: the latest such deletion).  Cleared only when a refresh Olo requested
-- after that deletion has completed for every model (``operations``: each model's refresh
-- operation) and each model reports content refreshed since the request: deleting the source
-- document is not the same as refreshing what was derived from it.
CREATE TABLE IF NOT EXISTS hindsight_refresh_due (
    bank_id       TEXT NOT NULL PRIMARY KEY,
    since         TEXT NOT NULL,
    reason        TEXT NOT NULL,
    requested_at  TEXT,
    operations    TEXT,
    requests      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT
);

-- Each mental-model refresh Olo requested for an owed refresh (bounds requests per window).
CREATE TABLE IF NOT EXISTS hindsight_refresh_requests (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    bank_id       TEXT NOT NULL,
    requested_at  TEXT NOT NULL,
    result        TEXT NOT NULL
);

-- Owner facts the business bank's gate holds back, as of the last business run (replaced by
-- each run): the fact, the version held and why.  A held fact is not projected and its earlier
-- version is retired; correcting, scoping or retracting it releases the hold.
CREATE TABLE IF NOT EXISTS business_bank_holds (
    document_id  TEXT NOT NULL PRIMARY KEY,
    version      TEXT NOT NULL,
    reason       TEXT NOT NULL,
    held_at      TEXT NOT NULL
);

-- What the scheduled projection uses, recorded by it under the projection lease so the manual
-- commands use the same (``enforced_config``: the executor's configuration file the business
-- bank renders, '' for none; olo.projection.run_business_projection).
CREATE TABLE IF NOT EXISTS projection_settings (
    name    TEXT NOT NULL PRIMARY KEY CHECK (name IN ('enforced_config')),
    value   TEXT NOT NULL,
    set_at  TEXT NOT NULL
);

-- An action's outcome and the owner's decision on it.  ``business_ref`` is the outcome's
-- business-bank identifier: random (``secrets``), generated with the record, and the only
-- link from the business bank's de-identified statement back to the record.
CREATE TABLE IF NOT EXISTS outcome_records (
    id                          TEXT NOT NULL PRIMARY KEY,
    contact_id                  TEXT NOT NULL,
    action_type                 TEXT NOT NULL,
    facets                      TEXT NOT NULL,
    proposal                    TEXT NOT NULL,
    decision                    TEXT NOT NULL
        CHECK (decision IN ('approved', 'approved_after_edit', 'rejected', 'expired')),
    owner_reason                TEXT NOT NULL DEFAULT '',
    result                      TEXT NOT NULL
        CHECK (result IN ('verified', 'executed', 'not_executed', 'failed')),
    amended_after_counterparty  INTEGER NOT NULL DEFAULT 0
        CHECK (amended_after_counterparty IN (0, 1)),
    source_handle               TEXT NOT NULL,
    decided_at                  TEXT NOT NULL,
    recorded_at                 TEXT NOT NULL,
    business_ref                TEXT NOT NULL UNIQUE CHECK (length(business_ref) = 32)
);
"""

@contextmanager
def write_transaction(conn: sqlite3.Connection, name: str) -> Iterator[None]:
    """One atomic write: the reads that choose a version and the write itself (D1).

    Outside a transaction it is ``BEGIN IMMEDIATE``, so a concurrent worker process cannot pick
    the same version number between the read and the write; inside the caller's transaction it
    is a savepoint of it.  Rolled back on any error."""
    if conn.in_transaction:
        conn.execute(f"SAVEPOINT {name}")
        try:
            yield
        except BaseException:
            conn.execute(f"ROLLBACK TO {name}")
            conn.execute(f"RELEASE {name}")
            raise
        conn.execute(f"RELEASE {name}")
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def checked_instant(value: str) -> bool:
    """*value* is an ISO-8601 instant with its offset (an authoritative record's timestamp)."""
    from datetime import datetime
    try:
        return datetime.fromisoformat(value).utcoffset() is not None
    except (TypeError, ValueError):
        return False


#: Bytes of randomness in an outcome's business-bank identifier (32 hex characters).
BUSINESS_REF_BYTES = 16


def new_business_ref() -> str:
    """A fresh business-bank outcome identifier: random, so nothing about the outcome or its
    counterparty derives it."""
    return secrets.token_hex(BUSINESS_REF_BYTES)

#: The olo_bindings names, with the business bank's (X1).
BINDING_NAMES = ("business_id", "hindsight_bank_id", "hindsight_business_bank_id")


def migrate(conn: sqlite3.Connection) -> None:
    """Create the memory tables and allow the business bank's binding.  Idempotent; one
    transaction."""
    conn.execute("SAVEPOINT memory_migrate")
    try:
        code = "\n".join(line for line in _DDL.splitlines() if not line.lstrip().startswith("--"))
        for statement in code.split(";"):
            if statement.strip():
                conn.execute(statement)
        _widen_bindings(conn)
        _business_refs(conn)
        _retractable_commitments(conn)
        from olo.memory.signal_migration import migrate_signal_references
        migrate_signal_references(conn)
    except BaseException:
        conn.execute("ROLLBACK TO memory_migrate")
        conn.execute("RELEASE memory_migrate")
        raise
    conn.execute("RELEASE memory_migrate")
    conn.commit()


def _widen_bindings(conn: sqlite3.Connection) -> None:
    """Rebuild ``olo_bindings`` once so its CHECK admits the business bank's binding; rows and
    their values are kept as they are."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='olo_bindings'"
                       ).fetchone()
    if row is None or "hindsight_business_bank_id" in row[0]:
        return
    names = ", ".join(f"'{n}'" for n in BINDING_NAMES)
    conn.execute("ALTER TABLE olo_bindings RENAME TO olo_bindings_pre_x1")
    conn.execute(f"""CREATE TABLE olo_bindings (
    name      TEXT NOT NULL PRIMARY KEY CHECK (name IN ({names})),
    value     TEXT NOT NULL,
    bound_at  TEXT NOT NULL
)""")
    conn.execute("INSERT INTO olo_bindings (name, value, bound_at)"
                 " SELECT name, value, bound_at FROM olo_bindings_pre_x1")
    conn.execute("DROP TABLE olo_bindings_pre_x1")


def _business_refs(conn: sqlite3.Connection) -> None:
    """Give outcome records written before the column existed their random identifier, in this
    transaction, and enforce what a fresh database enforces: ``business_ref`` NOT NULL, UNIQUE,
    32 characters (D5).  A table whose column was added by ALTER TABLE (nullable) is rebuilt
    once with the fresh definition, every row kept as it is; refuse (raise) if any record is
    left without an identifier."""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(outcome_records)")}
    if "business_ref" not in columns:
        conn.execute("ALTER TABLE outcome_records ADD COLUMN business_ref TEXT"
                     " CHECK (business_ref IS NULL OR length(business_ref) = 32)")
    for (oid,) in conn.execute("SELECT id FROM outcome_records WHERE business_ref IS NULL"
                               ).fetchall():
        conn.execute("UPDATE outcome_records SET business_ref=? WHERE id=?",
                     (new_business_ref(), oid))
    if conn.execute("SELECT COUNT(*) FROM outcome_records WHERE business_ref IS NULL"
                    ).fetchone()[0]:
        raise sqlite3.IntegrityError("an outcome record has no business-bank identifier")
    notnull = {r[1]: r[3] for r in conn.execute("PRAGMA table_info(outcome_records)")}
    if not notnull.get("business_ref"):
        _rebuild_outcome_records(conn)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uk_outcome_business_ref"
                 " ON outcome_records (business_ref)")


def _retractable_commitments(conn: sqlite3.Connection) -> None:
    """Rebuild ``business_commitment_versions`` once so its CHECK admits ``retracted`` and it has
    the outcome and restored-version columns (the commitment writer, X2); every row is kept as
    it is."""
    (sql,) = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND"
                          " name='business_commitment_versions'").fetchone()
    if "'retracted'" in sql:
        return
    ddl = _DDL[_DDL.index("CREATE TABLE IF NOT EXISTS business_commitment_versions"):].split(
        ";")[0]
    names = ", ".join(r[1] for r in conn.execute(
        "PRAGMA table_info(business_commitment_versions)"))
    before = conn.execute("SELECT COUNT(*) FROM business_commitment_versions").fetchone()[0]
    conn.execute("ALTER TABLE business_commitment_versions RENAME TO"
                 " business_commitment_versions_pre_x2")
    conn.execute(ddl)
    conn.execute(f"INSERT INTO business_commitment_versions ({names}) SELECT {names}"
                 " FROM business_commitment_versions_pre_x2")
    if conn.execute("SELECT COUNT(*) FROM business_commitment_versions").fetchone()[0] != before:
        raise sqlite3.IntegrityError("commitment versions were not all kept by the rebuild")
    conn.execute("DROP TABLE business_commitment_versions_pre_x2")


def _rebuild_outcome_records(conn: sqlite3.Connection) -> None:
    """Recreate ``outcome_records`` with the fresh definition (``_DDL``) and copy every row."""
    ddl = _DDL[_DDL.index("CREATE TABLE IF NOT EXISTS outcome_records"):].split(";")[0]
    columns = [r[1] for r in conn.execute("PRAGMA table_info(outcome_records)")]
    before = conn.execute("SELECT COUNT(*) FROM outcome_records").fetchone()[0]
    conn.execute("DROP INDEX IF EXISTS uk_outcome_business_ref")
    conn.execute("ALTER TABLE outcome_records RENAME TO outcome_records_pre_d5")
    conn.execute(ddl)
    names = ", ".join(columns)
    conn.execute(f"INSERT INTO outcome_records ({names}) SELECT {names}"
                 " FROM outcome_records_pre_d5")
    if conn.execute("SELECT COUNT(*) FROM outcome_records").fetchone()[0] != before:
        raise sqlite3.IntegrityError("outcome records were not all kept by the rebuild")
    conn.execute("DROP TABLE outcome_records_pre_d5")
