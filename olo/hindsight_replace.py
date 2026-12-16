"""olo/hindsight_replace.py — Olo never replaces a Hindsight document in place (§5 "Replacement",
Fable's replacement decision, X2 Stage 1).

Hindsight 1.2.1 re-retains a document by delta retain: chunks whose text is unchanged keep the
facts, entities and links extracted from them, whatever else about the document changed (its
retain context, tags, entities, metadata, observation scopes or strategy).  Retained over the
earlier rendering, a changed rendering therefore keeps facts — and observations derived from
them — of the earlier one, and a confirmed fingerprint would no longer say what the server holds.

So a changed rendering is deleted, confirmed absent, and only then retained anew under the same
document id.  The outbox (``hindsight_projection``) records per document what the server's copy
can be, in ``server_basis``:

  ==========  ====================================================================================
  NULL        unknown: a confirmation made before this contract, a row reconciliation corrected,
              or a document Olo has no row for — the server may hold any rendering
  ``absent``  the server confirmed the document absent, and nothing was sent since
  <fp>        every retain sent since the last confirmed absence carried this fingerprint
  ==========  ====================================================================================

* A retain is admissible only onto ``absent`` or onto its own fingerprint (a retry of the
  identical rendering, after a lost reply or a failed or cancelled retain); ``admit`` refuses
  any other (``ReplacementRefused``) inside the transaction that records the submission.
* Any other document is first ``clear``-ed: read, deleted if present, and read again until the
  server reports it absent.  The projection stage clears only documents of a batch the usage
  guard and the run and window caps already admitted, so a document is never deleted when its
  retain cannot be submitted in the same stage.
* A completed retain confirms a document only when its basis is the fingerprint it was sent
  with (``olo.projection._settle``), so a confirmation always means the server's copy was
  retained whole from that one rendering; ``confirmed_renderings`` is what recall admits.
* Deleting a business-bank document owes a refresh of its mental models: the obligation is
  recorded before the deletion is sent, so no interruption can lose it.
* Nothing is cleared while an operation that may still write the document is unsettled
  (olo.hindsight_unsettled): only a retry of the identical rendering is sent until it settles.

Every step is recorded before the next is sent and is safe to repeat: an interruption leaves the
document either as the earlier rendering (which recall already drops: its fingerprint is not the
confirmed one) or absent.  Omission is the only failure.  Every Hindsight call goes through the
stage's client, so a projection lease fences it (olo.hindsight.lease), and every write holds it.

The one-time upgrade (olo.store ``_adopt_replacement_contract``): adding ``server_basis``
unconfirms every confirmation made before it, so each such document is replaced once under this
contract, including documents whose rendering has not changed.
"""
from __future__ import annotations

import sqlite3
from typing import Any, Iterable, Optional

__all__ = ["ABSENT", "ReplacementRefused", "admit", "bases", "clear", "confirmed_renderings",
           "owe_refresh", "ready"]

#: ``server_basis`` of a document the server confirmed absent.
ABSENT = "absent"


class ReplacementRefused(Exception):
    """A retain would land over a server copy that may hold another rendering."""


def confirmed_renderings(conn: sqlite3.Connection, bank_id: str) -> dict[str, str]:
    """``document id → fingerprint`` of every document of *bank_id* confirmed under this
    contract.  A database not yet upgraded (no ``server_basis``) has none: its confirmations
    predate the contract, so nothing is admitted until they are replaced."""
    try:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT signal_id, content_sha256 FROM hindsight_projection WHERE bank_id=?"
            " AND status='confirmed' AND server_basis=content_sha256", (bank_id,))}
    except sqlite3.OperationalError:
        return {}


def bases(conn: sqlite3.Connection, bank_id: str, docs: Iterable[str]) -> dict[str, Optional[str]]:
    """``server_basis`` of each of *docs* (None: unknown, including a document with no row)."""
    wanted = set(docs)
    found = {r[0]: r[1] for r in conn.execute(
        "SELECT signal_id, server_basis FROM hindsight_projection WHERE bank_id=?", (bank_id,))
        if r[0] in wanted}
    return {d: found.get(d) for d in wanted}


def admit(conn: sqlite3.Connection, bank_id: str, doc: str, fingerprint: str,
          operation_id: str, scope: str = "*") -> None:
    """Record the submission of *doc*'s rendering *fingerprint* (caller's transaction), only
    over a server copy confirmed absent or of this same rendering; else ReplacementRefused.
    *scope*: the observation scope it is retained under (olo.hindsight_derived)."""
    n = conn.execute(
        "UPDATE hindsight_projection SET content_sha256=?, operation_id=?, status='pending',"
        " confirmed_at=NULL, server_basis=?, retained_scope=? WHERE signal_id=? AND bank_id=?"
        " AND server_basis IN (?, ?)",
        (fingerprint, operation_id, fingerprint, scope, doc, bank_id, ABSENT,
         fingerprint)).rowcount
    if n != 1:
        raise ReplacementRefused(f"{doc}: the server may hold another rendering; it is deleted"
                                 " and confirmed absent before it is retained")


def owe_refresh(conn: sqlite3.Connection, bank_id: str, now: str, reason: str) -> None:
    """Record that the business bank's mental models must be refreshed (caller's transaction):
    deleting a document is not refreshing what was derived from it.  A refresh requested before
    this deletion, even at the same instant, never settles it: the request it recorded is
    forgotten, and a new one is made once no model request is in flight."""
    conn.execute("INSERT INTO hindsight_refresh_due (bank_id, since, reason) VALUES (?,?,?)"
                 " ON CONFLICT(bank_id) DO UPDATE SET since=excluded.since,"
                 " reason=excluded.reason, requested_at=NULL, operations=NULL",
                 (bank_id, now, reason[:200]))


def _held(client: Any, bank_id: str, doc: str) -> Optional[bool]:
    """Whether the server holds *doc*: True, False (it reports it absent), None (unknown: the
    document waits; anything but Hindsight's own errors stops the stage)."""
    from olo.hindsight.client import HindsightAPIError, HindsightError
    try:
        client.get_document(doc, bank_id=bank_id)
        return True
    except HindsightAPIError as exc:
        return False if exc.status_code == 404 else None
    except HindsightError:
        return None


def _deleted(client: Any, bank_id: str, doc: str) -> bool:
    """Send the deletion; a document already gone counts as deleted.  False when Hindsight
    refuses or cannot be reached (counted; the next run deletes again)."""
    from olo.hindsight.client import HindsightAPIError, HindsightError
    try:
        client.delete_document(doc, bank_id=bank_id)
        return True
    except HindsightAPIError as exc:
        return exc.status_code == 404
    except HindsightError:
        return False


def _record_absent(conn: sqlite3.Connection, cfg: Any, doc: str) -> None:
    from olo.hindsight.lease import begin_held
    begin_held(conn, cfg.lease)
    conn.execute(
        "INSERT INTO hindsight_projection (signal_id, bank_id, content_sha256, operation_id,"
        " status, server_basis) VALUES (?,?,'','','failed',?) ON CONFLICT(signal_id, bank_id)"
        " DO UPDATE SET status='failed', confirmed_at=NULL, server_basis=excluded.server_basis",
        (doc, cfg.bank_id, ABSENT))
    conn.execute("COMMIT")


def _clear_one(conn: sqlite3.Connection, cfg: Any, doc: str, now: str, counts: dict) -> bool:
    """Make the server hold nothing of *doc*, confirmed by a read; record it.  False when that
    could not be established this run (nothing is submitted for it)."""
    held = _held(cfg.client, cfg.bank_id, doc)
    if held is None:
        return False
    # A copy the server held, or one Olo confirmed and now finds unexpectedly absent (deleted
    # out of band before reconciliation noticed), owes what was learned from it, recorded
    # before any deletion is sent: the business bank's models and the document's scope's
    # learned memory (olo.hindsight_derived; as olo.hindsight_reconcile does for a missing one).
    # A document never confirmed owes nothing.
    gone = not held and conn.execute(
        "SELECT 1 FROM hindsight_projection WHERE bank_id=? AND signal_id=? AND"
        " status='confirmed'", (cfg.bank_id, doc)).fetchone() is not None
    if held or gone:
        from olo.hindsight.lease import begin_held
        from olo.hindsight_derived import WHOLE_BANK, owe_invalidation, row_scope
        scope = row_scope(conn, cfg.bank_id, doc) if cfg.role == "counterparty" else WHOLE_BANK
        why = f"replaced {doc}" if held else f"missing {doc} (found absent at replacement)"
        begin_held(conn, cfg.lease)
        if cfg.role == "business":
            owe_refresh(conn, cfg.bank_id, now, why)
        owe_invalidation(conn, cfg.bank_id, scope, now, why)
        conn.execute("COMMIT")
    if held:
        if not _deleted(cfg.client, cfg.bank_id, doc) or _held(cfg.client, cfg.bank_id,
                                                                doc) is not False:
            return False
        counts["replaced"] = counts.get("replaced", 0) + 1
    _record_absent(conn, cfg, doc)
    return True


def clear(conn: sqlite3.Connection, cfg: Any, docs: Iterable[str], now: str,
          counts: dict) -> set[str]:
    """Clear each of *docs* whose server copy may hold another rendering than the one about to
    be sent (see module); returns those now confirmed absent.  *cfg*: the stage's
    ProjectionConfig (its fenced client, bank, role and lease)."""
    from olo.hindsight_unsettled import unsettled_retains
    waiting = unsettled_retains(conn, cfg.bank_id)
    cleared = set()
    for doc in sorted(set(docs)):
        if doc in waiting:
            # An operation that may still write it is unsettled: a changed rendering is neither
            # deleted nor retained until it is (olo.hindsight_unsettled).
            counts["replace_waiting"] = counts.get("replace_waiting", 0) + 1
            counts.setdefault("replace_waiting_documents", []).append(doc)
        elif _clear_one(conn, cfg, doc, now, counts):
            cleared.add(doc)
        else:
            counts["replace_deferred"] = counts.get("replace_deferred", 0) + 1
    return cleared


def ready(conn: sqlite3.Connection, cfg: Any, batch: list[tuple[dict, str]], now: str,
          counts: dict) -> list[tuple[dict, str]]:
    """The ``(item, fingerprint)`` pairs of an admitted *batch* that may be retained now: those
    whose server copy is absent or of the same rendering, and those ``clear`` makes absent."""
    from olo.hindsight_unsettled import unsettled_retains
    basis = bases(conn, cfg.bank_id, [item["document_id"] for item, _ in batch])
    waiting = unsettled_retains(conn, cfg.bank_id)
    # While an operation that may still write a document is unsettled, only its own rendering
    # may be sent again (its basis is the fingerprint that operation carried).
    fine = {item["document_id"] for item, fp in batch if basis[item["document_id"]] == fp
            or (basis[item["document_id"]] == ABSENT and item["document_id"] not in waiting)}
    cleared = clear(conn, cfg, [item["document_id"] for item, _ in batch
                                if item["document_id"] not in fine], now, counts)
    return [(item, fp) for item, fp in batch if item["document_id"] in fine | cleared]
