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
"""
from __future__ import annotations

import json
import sqlite3

__all__ = ["link_replayed_invitations", "requeue_extractions", "requeue_projection"]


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
