"""olo/operator.py — authorized operator decisions on what Olo will not guess.

Olo leaves two kinds of identity question for a person: a signal with a
contested address (``identity_status='ambiguous'``; several participants are
not ambiguous, decision A) and an identifier two contacts claim
(``identifier_conflicts``).  Until post-audit batch 3 the only
resolution entry points were DenyAll stubs taking an ``OperatorToken`` anyone
could construct; the one left (olo.adapters.contacts) stays DenyAll.  This
module is the concrete, authorized mechanism.

Authorization.  An operator enrols a passphrase for this business
(``hermes olo operator enroll``); only a salted PBKDF2-SHA256 hash is kept,
in the ledger owner's private store (``olo.paths.operator_secrets_path``,
0600 in a 0700 directory), never in olo.db, which the business agent's group
can read (audit V9; ``attach_secrets`` moves older ones out).  The first
operator of a business may enrol on their own (bootstrap);
every later enrolment and every revocation needs a current operator's grant.
``authorize`` exchanges the passphrase for an ``OperatorGrant``: a random
secret, stored hashed, valid for GRANT_TTL.  Each decision re-verifies the
grant against olo.db, so a directly constructed ``OperatorGrant``, an
expired or revoked grant, or a grant of a revoked operator is refused.  The
model, the Hermes agent and the cron worker hold no passphrase.

Boundary.  This protects against automated and model-driven paths and
against mistakes.  It is not a defence against someone with the business's
OS account, who can edit olo.db directly.

Audit.  Every decision, every refusal and every failed authorization is a
row in ``operator_decisions``, append-only (SQLite triggers reject UPDATE and
DELETE), written in the same transaction as its effect.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import stat
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Optional

from olo.ledger import AuthorizationError, utc_instant
from olo.ledger import migrate as migrate_ledger

__all__ = [
    "GRANT_TTL",
    "OperatorGrant",
    "assign_signal_identity",
    "authorize",
    "enroll",
    "migrate",
    "operators",
    "resolve_identifier",
    "revoke",
]

GRANT_TTL = timedelta(minutes=15)
MIN_PASSPHRASE = 12
_ITERATIONS = 600_000

#: The secrets: passphrase verifiers and grant hashes, in the owner-only store
#: (``olo.paths.operator_secrets_path``), attached to the ledger's connection as ``opsec``.
_SECRET_TABLES = ("operator_credentials", "operator_grants")
_SECRET_DDL = """\
CREATE TABLE IF NOT EXISTS {schema}operator_credentials (
    actor        TEXT PRIMARY KEY,
    salt         BLOB NOT NULL,
    key_hash     BLOB NOT NULL,
    iterations   INTEGER NOT NULL,
    enrolled_at  TEXT NOT NULL,
    enrolled_by  TEXT NOT NULL,
    revoked_at   TEXT
);
CREATE TABLE IF NOT EXISTS {schema}operator_grants (
    grant_id     TEXT PRIMARY KEY,
    actor        TEXT NOT NULL,
    secret_hash  TEXT NOT NULL,
    issued_at    TEXT NOT NULL,
    expires_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS {schema}ledger_scrub (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    completed_at TEXT NOT NULL
);
"""
#: The decisions stay in olo.db, beside the ledger they changed.
_DDL = """\
CREATE TABLE IF NOT EXISTS operator_decisions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    decided_at   TEXT NOT NULL,
    actor        TEXT NOT NULL,
    grant_id     TEXT NOT NULL DEFAULT '',
    subject_kind TEXT NOT NULL,   -- operator | signal_identity | identifier (rows from before
                                  -- X0.5 may hold another kind; they are history)
    subject      TEXT NOT NULL,
    decision     TEXT NOT NULL,
    target       TEXT NOT NULL DEFAULT '',
    reason       TEXT NOT NULL,
    result       TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS operator_decisions_no_update
    BEFORE UPDATE ON operator_decisions
    BEGIN SELECT RAISE(ABORT, 'operator_decisions is append-only'); END;
CREATE TRIGGER IF NOT EXISTS operator_decisions_no_delete
    BEFORE DELETE ON operator_decisions
    BEGIN SELECT RAISE(ABORT, 'operator_decisions is append-only'); END;
"""


def migrate(conn: sqlite3.Connection) -> None:
    """Create the operator tables (and the ledger's), and attach the owner-only store of
    operator secrets to *conn*.  Idempotent."""
    migrate_ledger(conn)
    conn.executescript(_DDL)
    conn.commit()
    attach_secrets(conn)


def attach_secrets(conn: sqlite3.Connection, path=None) -> None:
    """Attach the operator secrets (``olo.paths.operator_secrets_path``) to *conn* as
    ``opsec``; the queries name the tables unqualified, and only ``opsec`` has them.

    A ledger written before the move (independent audit V9: the business agent's group
    can read olo.db) has its verifiers and grants moved out.  The move is resumed by the
    next call wherever a crash or a busy reader stopped it (independent audit N1):

    1. closed: the marker (``olo.paths.secrets_pending_marker``) is created and the
       ledger's files are made the owner's alone; ``olo.store.connect`` does not reopen
       them while the marker is there;
    2. moved: the rows are committed in the owner-only store, and only then dropped from
       olo.db (two transactions: a crash between them leaves a copy in both, never in
       neither);
    3. scrubbed: olo.db rewritten (``secure_delete``, VACUUM) and its write-ahead log
       checkpointed and truncated to nothing.  A reader still holding the log stops the
       move here with RuntimeError, the ledger still closed;
    4. done: the files reopened to the group (a shared ledger), the completion recorded
       in the owner-only store, the marker removed.

    A store that existed before the completion was recorded (Olo of audit task 3, whose
    retry skipped the truncation) has its ledger scrubbed once more."""
    import os

    from olo.paths import operator_secrets_path, secrets_pending_marker

    if any(r[1] == "opsec" for r in conn.execute("PRAGMA database_list")):
        return
    path = path or operator_secrets_path()
    fresh = not path.exists()
    if fresh:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    conn.execute("ATTACH DATABASE ? AS opsec", (str(path),))
    conn.executescript(_SECRET_DDL.format(schema="opsec."))
    old = [r[0] for r in conn.execute(
        "SELECT name FROM main.sqlite_master WHERE type='table' AND name IN (?, ?)",
        _SECRET_TABLES)]
    file = next(r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main")
    db = Path(file) if file else None
    pending = old or (db is not None and secrets_pending_marker(db).exists())
    if not pending and fresh:  # nothing was ever moved out of this ledger
        _record_scrubbed(conn)
    elif pending or not conn.execute("SELECT 1 FROM opsec.ledger_scrub").fetchone():
        _scrub_ledger(conn, old, db)


def _record_scrubbed(conn: sqlite3.Connection) -> None:
    _write(conn, ("INSERT OR REPLACE INTO opsec.ledger_scrub VALUES (1, ?)", (_now(),)))


def _now() -> str:
    from datetime import UTC, datetime

    from olo.signals import format_utc
    return format_utc(datetime.now(UTC))


def _write(conn: sqlite3.Connection, *statements) -> None:
    """Run *statements* (SQL, or (SQL, parameter) pairs) as one transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        for s in statements:
            conn.execute(*((s,) if isinstance(s, str) else s))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _scrub_ledger(conn: sqlite3.Connection, old: list[str], db: Optional[Path]) -> None:
    """Steps 1-4 of ``attach_secrets``; *db* is None for a ledger without files."""
    import os

    from olo.paths import SHARED_FILE_MODE, is_shared_dir, ledger_files, secrets_pending_marker

    conn.execute("DELETE FROM opsec.ledger_scrub")
    posix = os.name != "nt"
    if db is not None:
        fd = os.open(secrets_pending_marker(db), os.O_WRONLY | os.O_CREAT, 0o600)
        os.fsync(fd)
        os.close(fd)
        if posix:
            dfd = os.open(db.parent, os.O_RDONLY)
            os.fsync(dfd)
            os.close(dfd)
            for p in ledger_files(db):
                if p.exists() and p.stat().st_mode & 0o077:
                    os.chmod(p, stat.S_IMODE(p.stat().st_mode) & 0o700)
    conn.execute("PRAGMA main.secure_delete=ON")
    if old:
        _write(conn, *(f"INSERT OR IGNORE INTO opsec.{t} SELECT * FROM main.{t}" for t in old))
        _write(conn, *(f"DROP TABLE main.{t}" for t in old))
    conn.execute("VACUUM main")
    busy = conn.execute("PRAGMA main.wal_checkpoint(TRUNCATE)").fetchone()[0]
    if db is None:
        _record_scrubbed(conn)
        return
    database, wal, shm, journal = ledger_files(db)
    if busy or any(p.exists() and p.stat().st_size for p in (wal, journal)):
        raise RuntimeError(
            "operator secrets an older Olo kept in olo.db are now in the owner-only store,"
            " but olo.db's write-ahead log could not be emptied while another process read"
            " it; olo.db stays closed to the business agent and the executor until it is:"
            " run the command again when they are idle")
    if posix and is_shared_dir(db.parent.stat().st_mode):
        for p in (database, wal, shm):
            if p.exists():
                os.chmod(p, SHARED_FILE_MODE)
    _record_scrubbed(conn)
    secrets_pending_marker(db).unlink()


@dataclass(frozen=True)
class OperatorGrant:
    """Proof of a recent successful ``authorize``; checked on every use."""
    actor: str
    grant_id: str
    secret: str = field(repr=False)


def _hash(passphrase: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _audit(conn: sqlite3.Connection, now: str, actor: str, grant_id: str, subject_kind: str,
           subject: str, decision: str, target: str, reason: str, result: str) -> int:
    return conn.execute(
        "INSERT INTO operator_decisions (decided_at, actor, grant_id, subject_kind, subject,"
        " decision, target, reason, result) VALUES (?,?,?,?,?,?,?,?,?)",
        (now, actor, grant_id, subject_kind, subject, decision, target or "", reason,
         result[:500])).lastrowid


def operators(conn: sqlite3.Connection) -> list[str]:
    """Actors with an active credential."""
    migrate(conn)
    return [r[0] for r in conn.execute(
        "SELECT actor FROM operator_credentials WHERE revoked_at IS NULL ORDER BY actor")]


def _verify(conn: sqlite3.Connection, grant: object, now: str) -> OperatorGrant:
    if not isinstance(grant, OperatorGrant):
        raise AuthorizationError(f"an OperatorGrant from authorize() is required, got {type(grant).__name__}")
    row = conn.execute(
        "SELECT g.secret_hash, g.expires_at, c.revoked_at FROM operator_grants g"
        " JOIN operator_credentials c ON c.actor = g.actor"
        " WHERE g.grant_id=? AND g.actor=?", (grant.grant_id, grant.actor)).fetchone()
    if row is None or not hmac.compare_digest(row[0], _sha(grant.secret)):
        raise AuthorizationError("operator grant not recognised")
    if row[2] is not None:
        raise AuthorizationError(f"operator {grant.actor!r} has been revoked")
    if utc_instant(now) >= utc_instant(row[1]):
        raise AuthorizationError("operator grant expired; authorize again")
    return grant


def _valid_actor(actor: str) -> str:
    actor = actor.strip()
    if not actor or len(actor) > 64 or not all(ch.isalnum() or ch in "._-@" for ch in actor):
        raise ValueError("operator name: 1-64 letters, digits or . _ - @")
    return actor


def enroll(conn: sqlite3.Connection, actor: str, passphrase: str, *, now: str,
           grant: Optional[OperatorGrant] = None) -> None:
    """Register *actor*'s passphrase.  The first operator needs no grant."""
    migrate(conn)
    actor = _valid_actor(actor)
    if len(passphrase) < MIN_PASSPHRASE:
        raise ValueError(f"passphrase must be at least {MIN_PASSPHRASE} characters")
    conn.execute("BEGIN IMMEDIATE")
    try:
        active = conn.execute(
            "SELECT COUNT(*) FROM operator_credentials WHERE revoked_at IS NULL").fetchone()[0]
        if active:
            by = _verify(conn, grant, now).actor
        else:
            by = "bootstrap"
        if conn.execute("SELECT 1 FROM operator_credentials WHERE actor=?", (actor,)).fetchone():
            raise ValueError(f"operator {actor!r} already exists")
        salt = secrets.token_bytes(16)
        conn.execute(
            "INSERT INTO operator_credentials (actor, salt, key_hash, iterations, enrolled_at,"
            " enrolled_by) VALUES (?,?,?,?,?,?)",
            (actor, salt, _hash(passphrase, salt, _ITERATIONS), _ITERATIONS, now, by))
        _audit(conn, now, by, grant.grant_id if grant else "", "operator", actor, "enroll",
               "", "operator enrolled", "applied")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def revoke(conn: sqlite3.Connection, grant: OperatorGrant, actor: str, *, now: str,
           reason: str) -> None:
    """Revoke *actor*'s credential (and so every grant they hold)."""
    migrate(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        by = _verify(conn, grant, now)
        n = conn.execute("UPDATE operator_credentials SET revoked_at=? WHERE actor=?"
                         " AND revoked_at IS NULL", (now, actor)).rowcount
        _audit(conn, now, by.actor, by.grant_id, "operator", actor, "revoke", "", reason,
               "applied" if n else "refused: no active operator")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def authorize(conn: sqlite3.Connection, actor: str, passphrase: str, *, now: str) -> OperatorGrant:
    """Exchange a passphrase for a short-lived grant; failures are audited."""
    migrate(conn)
    row = conn.execute(
        "SELECT salt, key_hash, iterations FROM operator_credentials"
        " WHERE actor=? AND revoked_at IS NULL", (actor,)).fetchone()
    ok = row is not None and hmac.compare_digest(_hash(passphrase, row[0], row[2]), row[1])
    conn.execute("BEGIN IMMEDIATE")
    try:
        if not ok:
            _audit(conn, now, actor, "", "operator", actor, "authorize", "",
                   "authorization attempt", "refused: unknown operator or wrong passphrase")
            conn.execute("COMMIT")
            raise AuthorizationError("unknown operator or wrong passphrase")
        grant = OperatorGrant(actor, secrets.token_hex(8), secrets.token_urlsafe(32))
        expires = utc_instant(now) + GRANT_TTL
        conn.execute(
            "INSERT INTO operator_grants (grant_id, actor, secret_hash, issued_at, expires_at)"
            " VALUES (?,?,?,?,?)",
            (grant.grant_id, actor, _sha(grant.secret), now, expires.isoformat()))
        _audit(conn, now, actor, grant.grant_id, "operator", actor, "authorize", "",
               "authorization", "applied")
        conn.execute("COMMIT")
    except AuthorizationError:
        raise
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return grant


# ── Identity ──────────────────────────────────────────────────────────────────

def _candidate_contacts(conn: sqlite3.Connection, source: str, kind: str,
                        payload: dict) -> set[str]:
    """Contacts an operator may assign this signal to: the owners of its
    outside addresses (and, for a calendar stub, the customers of the event's
    earlier revisions)."""
    from olo.adapters.contacts import load_own_identifiers, plausible_customer_emails
    from olo.calendar_commitments import CALENDAR_EVENT_KINDS
    emails = plausible_customer_emails(kind, payload, load_own_identifiers(conn))
    found = {r[0] for r in conn.execute(
        "SELECT contact_id FROM contact_identifiers WHERE identifier_type='email'"
        f" AND revoked_at IS NULL AND identifier_value IN ({','.join('?' * len(emails))})",
        emails)} if emails else set()
    if kind in CALENDAR_EVENT_KINDS and payload.get("event_id"):
        ids = sorted({payload["event_id"], payload.get("recurring_event_id") or payload["event_id"]})
        found |= {r[0] for r in conn.execute(
            "SELECT sr.contact_id FROM signals s JOIN signal_resolution sr"
            "  ON sr.signal_id=s.external_id AND sr.source=s.source"
            " WHERE s.source=? AND sr.identity_status='resolved'"
            f"  AND json_extract(s.payload,'$.event_id') IN ({','.join('?' * len(ids))})",
            (source, *ids))}
    return found


def _contested_target(conn: sqlite3.Connection, source: str, signal_id: str, contact_id: str,
                      address: Optional[str]) -> tuple[str, str]:
    """``(address, refusal)``: the one contested address of this signal *contact_id* is a
    claimant of (*address* names it when there are several), or why the decision is refused."""
    from olo.participants import contested_addresses, is_claimant
    mine = [e for e in contested_addresses(conn, source, signal_id)
            if is_claimant(conn, contact_id, e)]
    if address is not None:
        address = address.strip().lower()
        return (address, "") if address in mine else (
            "", "the contact is not a claimant of that contested address on the signal")
    if len(mine) == 1:
        return mine[0], ""
    return "", ("the contact is not a claimant of any contested address on the signal"
                if not mine else f"the contact claims {len(mine)} contested addresses on the "
                                 "signal; name the address")


def _settled_by_decision(conn: sqlite3.Connection, source: str, signal_id: str,
                         contact_id: str, now: str) -> tuple[dict, tuple]:
    """Inside the decision's transaction: every record of the signal's canonical message
    settled together under the ordinary rule (olo.participants.settle_message), once no address
    on any of them is contested — ``(participants by record, contested)``.  The decided contact
    joins the decided record as its counterparty when no address on the message is settled to
    that contact.  A message no record of which was settled is checked across all its records
    before any is resolved (N2: an address contested since, on either record, keeps it
    ambiguous); a settled one is never made ambiguous by an address contested since."""
    from olo.adapters.contacts import load_own_identifiers
    from olo.participants import message_records, settle_message
    settled = settle_message(conn, source=source,
                             records=message_records(conn, source, signal_id),
                             own_identifiers=load_own_identifiers(conn), now=now)
    if settled.ambiguous:
        return {}, settled.contested
    found = {sid: dict(people) for sid, people in settled.participants.items()}
    if not any(contact_id in people for people in found.values()):
        found[signal_id][contact_id] = "counterparty"
    return found, ()


def assign_signal_identity(conn: sqlite3.Connection, grant: OperatorGrant, source: str,
                           signal_id: str, contact_id: str, *, reason: str, now: str,
                           address: Optional[str] = None) -> int:
    """Record an operator's identity decision on an ambiguous or unresolved signal; returns
    the decision id.

    Ambiguous (specification §6, Ambiguous identity; Fable, X2): the decision settles, for this
    signal only, the one contested address *contact_id* is a claimant of (*address* names it
    when it claims several).  It is recorded on the address and survives; the signal stays
    ambiguous while another address on it is contested — one found contested only on settling
    included, recorded with the decision (N2) — and each stays listed in review.  Once none is,
    the signal is settled in the same transaction under the ordinary rule
    (olo.participants.settle): its participants recorded and its unknown addresses treated as
    for any signal.  The decision itself creates no contact.

    Unresolved: the contact must be one the signal names (_candidate_contacts); it joins the
    signal's participants, as its counterparty unless the ordinary rule settles an address on
    it to that contact.  The decision attributes no address: an unknown one stays under the
    date rule even if the chosen contact holds it today (Fable, X2).

    The commitment stage then processes a pending signal on the next run as for any verified
    identity.  A calendar signal already recorded on a provider record reaches that record
    only as amendment A3 allows (olo.calendar_commitments.assignment_plan): in the same
    transaction, or the whole decision is refused and recorded as refused.  The decision's
    result says what happened to the record.
    """
    from olo.calendar_commitments import AssignmentRefused, assign_record, assignment_plan
    from olo.participants import (
        contested_addresses,
        decide_address,
        number_decision,
        record_participants,
    )
    migrate(conn)
    if not reason.strip():
        raise ValueError("a reason is required")
    subject = f"{source}/{signal_id}"
    conn.execute("BEGIN IMMEDIATE")
    try:
        g = _verify(conn, grant, now)
        row = conn.execute(
            "SELECT s.kind, s.payload, sr.identity_status FROM signal_resolution sr"
            " JOIN signals s ON s.external_id=sr.signal_id AND s.source=sr.source"
            " WHERE sr.signal_id=? AND sr.source=?", (signal_id, source)).fetchone()
        if row is None:
            raise LookupError(f"no signal {signal_id!r} in {source!r}")
        if row[2] not in ("ambiguous", "unresolved"):
            raise ValueError(f"signal identity is {row[2]!r}; only ambiguous or unresolved "
                             "identities are decided by an operator")
        payload = json.loads(row[1]) if isinstance(row[1], str) else dict(row[1] or {})
        contested = contested_addresses(conn, source, signal_id)
        if contested:
            target, refusal = _contested_target(conn, source, signal_id, contact_id, address)
        else:
            target, refusal = "", ("" if contact_id in _candidate_contacts(
                conn, source, row[0], payload) else "the contact is not a party the signal names")
        if refusal:
            did = _audit(conn, now, g.actor, g.grant_id, "signal_identity", subject, "assign",
                         contact_id, reason, f"refused: {refusal}")
            conn.execute("COMMIT")
            raise AuthorizationError(f"{contact_id!r}: {refusal} (decision {did})")
        if target:
            decide_address(conn, source, signal_id, target, contact_id)
        remaining = [e for e in contested if e != target]
        found: dict = {}
        if not remaining:
            # Settling may find another address contested since (N2), on any record of the
            # message: it is recorded with the decision, the message stays ambiguous and the
            # address is listed for its own.
            found, still = _settled_by_decision(conn, source, signal_id, contact_id, now)
            remaining = list(still)
        if remaining:
            did = _audit(conn, now, g.actor, g.grant_id, "signal_identity", subject, "assign",
                         contact_id, reason, f"applied: {target or contact_id} decided for this "
                         f"signal; {len(remaining)} contested address(es) remain: "
                         f"{', '.join(remaining)}")
            number_decision(conn, source, signal_id, did)
            from olo.participants import message_records
            why = (f"{len(remaining)} contested address(es) remain, claimed by more than one "
                   f"contact or in recorded dispute: {', '.join(remaining)}")[:500]
            for sid, *_rest, status in message_records(conn, source, signal_id):
                if status == "ambiguous" or sid == signal_id:
                    conn.execute("UPDATE signal_resolution SET identity_reason=?, updated_at=?"
                                 " WHERE signal_id=? AND source=?", (why, now, sid, source))
            conn.execute("COMMIT")
            return did
        union: dict = {}
        for people in found.values():
            union.update(people)
        plan = assignment_plan(conn, source, signal_id, several=len(union) > 1)
        did = _audit(conn, now, g.actor, g.grant_id, "signal_identity", subject,
                     "assign", contact_id, reason,
                     "applied" + (f"; {plan.reason}" if plan.reason else ""))
        number_decision(conn, source, signal_id, did)
        # Every record of the message settled in this transaction (olo.canonical, R9, R10).
        for sid, people in found.items():
            conn.execute(
                "UPDATE signal_resolution SET identity_status=?, identity_reason=?,"
                " processed_at=?, updated_at=? WHERE signal_id=? AND source=?",
                ("resolved" if people or sid == signal_id else "unresolved",
                 f"operator {g.actor} (decision {did}): {reason}"[:500], now, now,
                 sid, source))
            record_participants(conn, source, sid, people)
        assign_record(conn, plan, source, signal_id, contact_id, decision_id=did, now=now)
        conn.execute("COMMIT")
    except AssignmentRefused as exc:
        conn.execute("ROLLBACK")
        conn.execute("BEGIN IMMEDIATE")
        did = _audit(conn, now, g.actor, g.grant_id, "signal_identity", subject,
                     "assign", contact_id, reason, f"refused: the ledger refused: {exc}")
        conn.execute("COMMIT")
        raise ValueError(f"the identity is not assigned (decision {did}): the ledger refused "
                         f"the record's assignment: {exc}") from None
    except AuthorizationError:
        if conn.in_transaction:         # the grant was refused before anything was written
            conn.execute("ROLLBACK")
        raise
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return did


def _transfer_conflicted_identifier(
    conn: sqlite3.Connection,
    identifier_type: str,
    identifier_value: str,
    resolved_contact_id: str,
    resolved_by: str,
    now: str,
) -> int:
    """Assign a conflicted identifier to one of its claimants.

    The write half of identifier-conflict resolution, without authorization
    or a transaction of its own: resolve_identifier has verified the grant
    and holds the transaction (contacts.resolve_identifier_conflict, the
    OperatorToken path, stays DenyAll).  ``resolved_contact_id`` must
    be a claimant in an unresolved conflict for the identifier
    (IdentityResolutionError otherwise).  Losers' identifiers are revoked,
    never deleted, and every move is recorded in the ownership history.

    Returns the number of conflict rows resolved (0 when none was open).
    """
    from olo.adapters.contacts import IdentityResolutionError, _record_ownership_event
    # Find all unresolved conflicts for this identifier
    unresolved = conn.execute(
        "SELECT existing_contact_id, new_contact_id"
        " FROM identifier_conflicts"
        " WHERE identifier_type = ? AND identifier_value = ?"
        "   AND resolved_contact_id IS NULL",
        (identifier_type, identifier_value),
    ).fetchall()

    if not unresolved:
        return 0  # Idempotent: nothing to resolve

    # P3 check 2: resolved_contact_id must be a legitimate claimant
    claimants: set[str] = set()
    for row in unresolved:
        claimants.add(row[0])
        claimants.add(row[1])

    if resolved_contact_id not in claimants:
        raise IdentityResolutionError(
            f"resolve_identifier_conflict: resolved_contact_id="
            f"{resolved_contact_id!r} is not a claimant in any unresolved "
            f"dispute for ({identifier_type}, {identifier_value!r}). "
            f"Valid claimants: {sorted(claimants)}."
        )

    # Mark conflicts as resolved
    updated = conn.execute(
        "UPDATE identifier_conflicts"
        "  SET resolved_contact_id = ?,"
        "      resolved_at = ?,"
        "      resolved_by = ?"
        " WHERE identifier_type = ?"
        "   AND identifier_value = ?"
        "   AND resolved_contact_id IS NULL",
        (resolved_contact_id, now, resolved_by, identifier_type, identifier_value),
    ).rowcount

    if updated > 0:
        # Fix 2: revoke losers' identifiers instead of hard-deleting them.
        # Preserves original source and provenance; revocation_source records
        # who authorized the transfer.
        loser_rows = conn.execute(
            "SELECT contact_id, source FROM contact_identifiers"
            " WHERE identifier_type = ? AND identifier_value = ?"
            "   AND contact_id != ? AND revoked_at IS NULL",
            (identifier_type, identifier_value, resolved_contact_id),
        ).fetchall()
        for loser_cid, loser_source in loser_rows:
            conn.execute(
                "UPDATE contact_identifiers"
                "  SET revoked_at = ?, revocation_source = ?"
                " WHERE identifier_type = ? AND identifier_value = ?"
                "   AND contact_id = ? AND revoked_at IS NULL",
                (now, resolved_by, identifier_type, identifier_value, loser_cid),
            )
            # Record 'transferred_out' with original source preserved.
            _record_ownership_event(
                conn, identifier_type, identifier_value, loser_cid,
                "transferred_out", loser_source, resolved_by, now,
            )

        # Assign the identifier to the winner.
        # Fix 2: use the winner's ORIGINAL CRM source, not resolved_by,
        # so the ownership provenance reflects the authentic registration.
        winner_active = conn.execute(
            "SELECT source FROM contact_identifiers"
            " WHERE identifier_type = ? AND identifier_value = ?"
            "   AND contact_id = ? AND revoked_at IS NULL",
            (identifier_type, identifier_value, resolved_contact_id),
        ).fetchone()
        if winner_active:
            # Winner already has an active entry — just refresh timestamp.
            winner_source = winner_active[0]
            conn.execute(
                "UPDATE contact_identifiers SET verified_at = ?"
                " WHERE identifier_type = ? AND identifier_value = ?"
                "   AND contact_id = ? AND revoked_at IS NULL",
                (now, identifier_type, identifier_value, resolved_contact_id),
            )
        else:
            # Winner's entry was revoked or never existed.
            # Find their original source from contact_identifiers (revoked)
            # or from the conflict record.
            revoked_row = conn.execute(
                "SELECT source FROM contact_identifiers"
                " WHERE identifier_type = ? AND identifier_value = ?"
                "   AND contact_id = ? AND revoked_at IS NOT NULL"
                " ORDER BY revoked_at DESC LIMIT 1",
                (identifier_type, identifier_value, resolved_contact_id),
            ).fetchone()
            conflict_row = conn.execute(
                "SELECT source FROM identifier_conflicts"
                " WHERE identifier_type = ? AND identifier_value = ?"
                "   AND new_contact_id = ? LIMIT 1",
                (identifier_type, identifier_value, resolved_contact_id),
            ).fetchone()
            winner_source = (
                (revoked_row[0] if revoked_row else None)
                or (conflict_row[0] if conflict_row else None)
                or resolved_by  # last resort
            )
            conn.execute(
                "INSERT INTO contact_identifiers"
                " (identifier_type, identifier_value, contact_id,"
                "  source, verified_at,"
                "  revoked_at, revocation_source)"
                " VALUES (?, ?, ?, ?, ?, NULL, NULL)"
                " ON CONFLICT(identifier_type, identifier_value, source)"
                " DO UPDATE SET"
                "  contact_id = excluded.contact_id,"
                "  verified_at = excluded.verified_at,"
                "  revoked_at = NULL,"
                "  revocation_source = NULL",
                (identifier_type, identifier_value, resolved_contact_id,
                 winner_source, now),
            )

        # Record 'transferred_in' for the winner.
        # No idempotency check here: each resolution is a distinct event.
        # The old "already_in" guard incorrectly suppressed events on
        # repeated A→B→A→B transfers; replay safety is provided by the
        # "if not unresolved: return 0" guard earlier in this function.
        _record_ownership_event(
            conn, identifier_type, identifier_value, resolved_contact_id,
            "transferred_in", winner_source, resolved_by, now,
        )

    return updated


def resolve_identifier(conn: sqlite3.Connection, grant: OperatorGrant, identifier_type: str,
                       identifier_value: str, contact_id: str, *, reason: str, now: str) -> int:
    """Assign a conflicted identifier to one claimant; returns the decision id.

    Signals left ambiguous return to 'pending' so the next run re-resolves
    them with the settled identifier (still fail-closed).
    """
    from olo.adapters.contacts import IdentityResolutionError
    migrate(conn)
    if not reason.strip():
        raise ValueError("a reason is required")
    subject = f"{identifier_type}:{identifier_value}"
    conn.execute("BEGIN IMMEDIATE")
    try:
        g = _verify(conn, grant, now)
        try:
            n = _transfer_conflicted_identifier(
                conn, identifier_type, identifier_value, contact_id, f"operator:{g.actor}", now)
        except IdentityResolutionError as exc:
            conn.execute("ROLLBACK")
            conn.execute("BEGIN IMMEDIATE")
            _audit(conn, now, g.actor, g.grant_id, "identifier", subject, "assign", contact_id,
                   reason, f"refused: {exc}")
            conn.execute("COMMIT")
            raise
        did = _audit(conn, now, g.actor, g.grant_id, "identifier", subject, "assign", contact_id,
                     reason, f"applied: {n} conflict(s) resolved")
        conn.execute(
            "UPDATE signal_resolution SET identity_status='pending', identity_reason=NULL,"
            " updated_at=? WHERE identity_status='ambiguous'", (now,))
        conn.execute("COMMIT")
    except IdentityResolutionError:
        raise
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return did
