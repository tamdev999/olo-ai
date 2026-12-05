"""olo/requeue.py — give permanently failed work another chance, on purpose.

Two kinds of work stop retrying on their own (olo.health counts them as
needing an operator): an extraction that failed ``max_attempts`` times, and
a Hindsight document whose retains failed ``max_attempts_per_doc`` times.
After fixing the cause (a model outage, a server misconfiguration), an
operator re-queues them with ``hermes olo retry``.  Nothing is deleted: the
earlier failures stay in olo.db, and every re-queue is recorded
(``hindsight_requeues``, olo.store).

Invitation UIDs read late (``hermes olo replay-invitations``) make earlier
outcomes linkable; ``link_replayed_invitations`` settles them without a
model call where it can and re-queues only what needs the commitment stage.

A rejected extraction never retries on its own.  When a newer extraction
contract could answer it (``EXTRACTION_VERSION``), ``requeue_rejected``
sends exactly one named signal back to the commitment stage, once per
version: the next scheduled run extracts it under its usual budget.  The
signal, its stored content and the earlier answer (cached under the old
version) are untouched; the earlier outcome is kept in ``audit_events``
(append-only).  A replay that applies is still one ledger version: the
ledger is idempotent per message, and its write commits with the status.
"""
from __future__ import annotations

import json
import sqlite3

__all__ = ["link_replayed_invitations", "requeue_extractions", "requeue_projection",
           "requeue_rejected"]

#: ``audit_events.action`` of a re-queued rejected extraction.
REQUEUED_REJECTED = "extraction.rejected_requeued"


def requeue_rejected(conn: sqlite3.Connection, signal_id: str, now: str, *, actor: str) -> dict:
    """Send the one rejected signal *signal_id* back to the commitment stage.

    Refused (ValueError, nothing changed) unless the signal exists exactly
    once, its customer is verified, its extraction was rejected and it has not
    been re-queued under the current extraction version.  Returns the
    previous outcome, as recorded in ``audit_events``.
    """
    from olo.extractor import EXTRACTION_VERSION
    from olo.signal_content import PROSE_KINDS
    conn.execute("BEGIN IMMEDIATE")
    try:
        rows = conn.execute(
            "SELECT sr.source, s.kind, sr.identity_status, sr.contact_id, sr.commitment_status,"
            "       sr.commitment_outcome, sr.commitment_reason, sr.commitment_attempts,"
            "       sr.processed_at"
            " FROM signal_resolution sr JOIN signals s"
            "   ON s.external_id = sr.signal_id AND s.source = sr.source"
            " WHERE sr.signal_id = ?", (signal_id,)).fetchall()
        if len(rows) != 1:
            raise ValueError(f"{signal_id!r} names {len(rows)} signals; exactly one is required")
        source, kind, identity, contact, status, outcome, reason, attempts, processed = rows[0]
        if kind not in PROSE_KINDS:
            raise ValueError(f"{signal_id!r} is a {kind} signal, not a message")
        if identity != "resolved":
            raise ValueError(f"{signal_id!r} has no verified customer (identity {identity})")
        if (status, outcome) != ("unresolved", "rejected"):
            raise ValueError(f"{signal_id!r} is {status}/{outcome}, not a rejected extraction")
        for (detail,) in conn.execute(
                "SELECT detail FROM audit_events WHERE action=? AND subject_id=?",
                (REQUEUED_REJECTED, signal_id)).fetchall():
            if json.loads(detail).get("extraction_version") == EXTRACTION_VERSION:
                raise ValueError(f"{signal_id!r} was already re-queued under extraction version "
                                 f"{EXTRACTION_VERSION}")
        previous = {"source": source, "contact_id": contact, "commitment_status": status,
                    "commitment_outcome": outcome, "commitment_reason": reason,
                    "commitment_attempts": attempts, "processed_at": processed}
        conn.execute(
            "INSERT INTO audit_events (at, actor, action, subject_type, subject_id, detail)"
            " VALUES (?,?,?,?,?,?)",
            (now, actor, REQUEUED_REJECTED, "signal", signal_id,
             json.dumps({"previous": previous, "extraction_version": EXTRACTION_VERSION},
                        sort_keys=True)))
        conn.execute(
            "UPDATE signal_resolution SET commitment_status='pending', commitment_outcome=NULL,"
            " commitment_reason='re-queued at ' || ? || ' for extraction version ' || ? ||"
            " ' after: ' || COALESCE(commitment_reason, ''), updated_at=?"
            " WHERE signal_id=? AND source=?",
            (now, EXTRACTION_VERSION, now, signal_id, source))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return previous


def requeue_extractions(conn: sqlite3.Connection, now: str, *, max_attempts: int = 5) -> int:
    """Exhausted extractions back to pending, attempts reset; returns count."""
    conn.execute("BEGIN IMMEDIATE")
    n = conn.execute(
        "UPDATE signal_resolution SET commitment_status='pending', commitment_attempts=0,"
        " commitment_reason='re-queued by operator at ' || ? || ' after: ' ||"
        " COALESCE(commitment_reason, ''), updated_at=?"
        " WHERE commitment_status='failed' AND commitment_attempts >= ?",
        (now, now, max_attempts)).rowcount
    conn.execute("COMMIT")
    return n


def link_replayed_invitations(conn: sqlite3.Connection, source: str, now: str) -> dict:
    """Downstream work a message's ``email.calendar`` UIDs make linkable.

    For each Gmail message of *source* whose calendar parts name meeting UIDs:

    * its email, already applied to a commitment that does not hold the UID
      (nor does any other), takes the UID now (olo.commitments.link_uid) —
      exactly what its first processing would have recorded; no re-extraction;
    * its email, left ledger_unresolved while a UID it names now identifies
      a commitment, is re-queued (the extraction cache answers it again);
    * calendar revisions left unresolved for want of a new UID are re-queued
      by link_uid.

    Idempotent (a second call finds nothing to do) and safe to repeat after
    an interruption: it reads only olo.db.  Returns
    ``{"linked": [(message id, uid)], "requeued": [signal id]}``.
    """
    from olo.commitments import link_uid
    from olo.ledger import alias_target
    from olo.signal_content import EMAIL_KINDS
    out: dict = {"linked": [], "requeued": []}
    marks = ",".join("?" * len(EMAIL_KINDS))
    conn.execute("BEGIN IMMEDIATE")
    try:
        for (raw,) in conn.execute(
                "SELECT payload FROM signals WHERE source=? AND kind='email.calendar' ORDER BY id",
                (source,)).fetchall():
            payload = json.loads(raw)
            mid = str(payload.get("message_id") or "")
            uids = sorted({u for p in payload.get("calendar_parts") or [] for u in p.get("uids") or []})
            if not mid or not uids:
                continue
            for sid, outcome, cid in conn.execute(
                    "SELECT sr.signal_id, sr.commitment_outcome, sr.commitment_id"
                    " FROM signals s JOIN signal_resolution sr"
                    "   ON sr.signal_id=s.external_id AND sr.source=s.source"
                    f" WHERE s.source=? AND s.kind IN ({marks})"
                    "   AND json_extract(s.payload, '$.message_id')=?",
                    (source, *sorted(EMAIL_KINDS), mid)).fetchall():
                targets = {alias_target(conn, f"ical:{u}") for u in uids} - {None}
                if outcome == "applied" and cid and not targets:
                    for u in uids:
                        if link_uid(conn, u, cid, f"replay:{mid}", now):
                            out["linked"].append((mid, u))
                elif outcome == "ledger_unresolved" and targets:
                    conn.execute(
                        "UPDATE signal_resolution SET commitment_status='pending', updated_at=?,"
                        " commitment_reason='re-queued: its invitation UID now names a commitment'"
                        " WHERE signal_id=? AND source=? AND commitment_status='unresolved'",
                        (now, sid, source))
                    out["requeued"].append(sid)
        out["requeued"] += [r[0] for r in conn.execute(
            "SELECT signal_id FROM signal_resolution WHERE commitment_status='pending'"
            " AND commitment_reason LIKE 're-queued: invitation UID %' AND updated_at=?",
            (now,)).fetchall()]
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    out["requeued"] = sorted(set(out["requeued"]))
    return out


def requeue_projection(conn: sqlite3.Connection, bank_id: str, now: str, *,
                       max_attempts: int = 3) -> int:
    """Documents out of retain attempts get a fresh attempt budget."""
    from olo.projection import exhausted_documents
    docs = exhausted_documents(conn, bank_id, max_attempts)
    conn.execute("BEGIN IMMEDIATE")
    conn.executemany("INSERT OR IGNORE INTO hindsight_requeues VALUES (?,?,?)",
                     [(d, bank_id, now) for d in docs])
    conn.execute("COMMIT")
    return len(docs)
