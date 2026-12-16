"""olo/hindsight_derived.py — learned memory is current only by scope (§5 "Derived invalidation";
Fable's combined ruling D1–D6, X2 Stage 1).

A derived item's citations are Hindsight's claim, not proof of everything its text drew on.
Hindsight 1.2.1 keeps an observation that cited a deleted fact, citing only the facts that
survive (it re-reads them when it writes), and one model call carries up to eight facts plus the
observations recalled for them while citing only the fact whose answer produced the text. So
deleting a document's facts cannot be trusted to remove what was learned from them.  What does
hold is the observation scope: facts of different scopes never share a model call.  In Olo a
scope is one counterparty (``ent:<contact id>``) in the counterparty bank, and the whole business
bank.

* **Eligible documents** are the ones consolidation reads: verified-counterparty prose in the
  counterparty bank (its strategy is prose and it carries ``olo:prose``), and every document of the
  business bank.  Calendar, ledger and other structured documents are never consolidated.
* **Retained scope.** The outbox records the scope a rendering was retained under
  (``hindsight_projection.retained_scope``): ``''`` for a document consolidation never reads,
  ``ent:<contact id>``, or ``*`` (the whole bank: the business bank, or a scope not known).  A
  NULL (a row from before this rule) is not known, hence the whole bank.
* **Owed invalidation** (``hindsight_invalidation_due``): each deletion of an eligible document,
  and an eligible tracked document found unexpectedly absent, owes the invalidation of its scope,
  recorded before the deletion is sent.  A brand-new document owes nothing.
* **Discharge** (``discharge``), per bank: once every deletion the scope still owes is done (a
  replacement not yet made, a retirement not yet final, and any retirement still queued, of a
  document Olo tracks or not) and no consolidation of the bank is unsettled in olo.db or listed
  by the server (a completed consolidation may have queued a successor under an id Olo is not
  told), the scope's observations are cleared — the business bank, or a whole-bank scope, with
  Hindsight's bank-wide clear; a counterparty with the per-memory clear over its consolidated
  facts and then over what the observations left still cite, repeated until a read finds none —
  and the debt is discharged.  Observations left that cite nothing escalate the debt to the
  whole bank, recorded before the bank-wide clear is sent.  In the business bank the same
  transaction owes a mental-model refresh.  The bank is consolidated again, and its models
  refreshed, only while it owes no invalidation.
* **Recall** (``learned_current``): a derived item is admitted only while no invalidation of its
  scope is owed, no retirement in it is still queued, and every eligible document the server
  may hold in that scope is in its current rendering (``server_basis``: a document recorded
  absent, or one being sent for the first time, does not block).  A document merely not
  projected at present (``withholding``) keeps its scope withheld; health names it.  Direct
  facts are unaffected.

Nothing here waits before deleting: the deletion is sent at once; learned memory of the scope is
withheld until it is cleared and rebuilt.  Every Hindsight call goes through the stage's fenced
client and every write holds the projection lease (olo.hindsight.lease).
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any, Optional

__all__ = ["CLEARED", "REMAINING", "UNCITED", "WHOLE_BANK", "adopt", "conditions", "discharge",
           "last_clear", "learned_current", "owe_invalidation", "owed_scopes", "retained_scope",
           "row_scope", "withholding"]

#: The whole bank: the business bank's one scope, and any scope not known.
WHOLE_BANK = "*"
#: Rounds of the per-memory clear before a counterparty clear is left for the next run.
_CLEAR_ROUNDS = 10
_PAGE = 200

_DDL = """\
CREATE TABLE IF NOT EXISTS hindsight_invalidation_due (
    bank_id        TEXT NOT NULL,
    scope          TEXT NOT NULL,
    since          TEXT NOT NULL,
    reason         TEXT NOT NULL,
    discharged_at  TEXT,
    PRIMARY KEY (bank_id, scope)
)"""


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction): the outbox's retained scope and the
    owed invalidations.  The first time, every bank the outbox knows owes one whole-bank clear:
    its learned memory predates this rule.  Idempotent."""
    present = {r[1] for r in conn.execute("PRAGMA table_info(hindsight_projection)")}
    if "retained_scope" not in present:
        conn.execute("ALTER TABLE hindsight_projection ADD COLUMN retained_scope TEXT")
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table'"
                          " AND name='hindsight_invalidation_due'").fetchone()
    if exists:
        return
    conn.execute(_DDL)
    conn.execute(
        "INSERT INTO hindsight_invalidation_due (bank_id, scope, since, reason)"
        " SELECT DISTINCT bank_id, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),"
        " 'upgrade: learned memory predates scope invalidation' FROM hindsight_projection",
        (WHOLE_BANK,))


def retained_scope(item: dict, role: str) -> str:
    """The scope a rendering is retained under: ``*`` in the business bank; ``ent:<contact>`` for
    verified-counterparty prose; ``''`` for a document consolidation never reads."""
    from olo.projection import PROSE_SCOPE_TAG, PROSE_STRATEGY
    if role == "business":
        return WHOLE_BANK
    tags = item.get("tags") or []
    if item.get("strategy") != PROSE_STRATEGY or PROSE_SCOPE_TAG not in tags:
        return ""
    ents = [t for t in tags if t.startswith("ent:")]
    return ents[0] if len(ents) == 1 else WHOLE_BANK


def row_scope(conn: sqlite3.Connection, bank_id: str, doc: str) -> str:
    """The scope *doc*'s copy on the server was retained under: ``''`` (not eligible), a scope, or
    ``*`` when it is not known (no row, or a row from before this rule)."""
    row = conn.execute("SELECT retained_scope FROM hindsight_projection WHERE bank_id=? AND"
                       " signal_id=?", (bank_id, doc)).fetchone()
    return WHOLE_BANK if row is None or row[0] is None else row[0]


def owe_invalidation(conn: sqlite3.Connection, bank_id: str, scope: str, now: str,
                     reason: str) -> None:
    """Record that *scope*'s learned memory must be cleared (caller's transaction).  ``''``
    (a document consolidation never read) owes nothing."""
    if scope == "":
        return
    conn.execute(
        "INSERT INTO hindsight_invalidation_due (bank_id, scope, since, reason) VALUES (?,?,?,?)"
        " ON CONFLICT(bank_id, scope) DO UPDATE SET since=excluded.since, reason=excluded.reason,"
        " discharged_at=NULL", (bank_id, scope, now, reason[:200]))


def owed_scopes(conn: sqlite3.Connection, bank_id: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT scope FROM hindsight_invalidation_due WHERE bank_id=? AND discharged_at IS NULL"
        " ORDER BY scope", (bank_id,))]


def last_clear(conn: sqlite3.Connection, bank_id: str) -> str:
    """When the bank's learned memory was last cleared (``''``: never): consolidation attempts are
    counted from then, as from new prose."""
    row = conn.execute("SELECT MAX(discharged_at) FROM hindsight_invalidation_due WHERE"
                       " bank_id=?", (bank_id,)).fetchone()
    return (row[0] if row else None) or ""


def _retirement_queued(conn: sqlite3.Connection, bank_id: str, scope: str) -> bool:
    """A retirement still queued (``hindsight_pending_retirements``) for a document of *scope*
    (``*``: any): the server may still hold it.  A document Olo does not track has no recorded
    scope, so it is the whole bank's (a business-bank document reconciliation found unwanted)."""
    for (doc,) in conn.execute("SELECT document_id FROM hindsight_pending_retirements WHERE"
                               " bank_id=?", (bank_id,)):
        queued = row_scope(conn, bank_id, doc)
        if queued and (scope == WHOLE_BANK or queued in (WHOLE_BANK, scope)):
            return True
    return False


def _renderings_current(conn: sqlite3.Connection, bank_id: str, scope: str,
                        current: Callable[[str], Optional[str]]) -> bool:
    """Every eligible document the server may hold in *scope* (``*``: the whole bank) is in its
    current rendering (*current*: a document's current fingerprint, None when olo.db no longer
    projects it), and no retirement of one is still queued.  A document recorded absent, or sent
    for the first time, does not count."""
    from olo.hindsight_replace import ABSENT
    if _retirement_queued(conn, bank_id, scope):
        return False
    for doc, basis, rscope in conn.execute(
            "SELECT signal_id, server_basis, retained_scope FROM hindsight_projection"
            " WHERE bank_id=?", (bank_id,)):
        if rscope == "" or basis == ABSENT:
            continue
        if scope != WHOLE_BANK and rscope not in (None, WHOLE_BANK, scope):
            continue
        if basis is None or basis != current(doc):
            return False
    return True


def learned_current(conn: sqlite3.Connection, bank_id: str, scope: str,
                    current: Callable[[str], Optional[str]]) -> bool:
    """Whether learned memory of *scope* (``*``: the whole bank) may be recalled: no invalidation
    of it is owed, and every eligible document the server may hold in it is in its current
    rendering.  Fails closed on a database without the rule."""
    try:
        owed = set(owed_scopes(conn, bank_id))
        if owed and (scope == WHOLE_BANK or WHOLE_BANK in owed or scope in owed):
            return False
        return _renderings_current(conn, bank_id, scope, current)
    except sqlite3.OperationalError:
        return False


def _listed(client: Any, bank_id: str, scope: str, **kind: str) -> list[dict]:
    """Every memory of *kind* in *scope* (``*``: the whole bank), page by page."""
    tags = None if scope == WHOLE_BANK else [scope]
    out: list[dict] = []
    while True:
        page = client.list_memories(tags=tags, limit=_PAGE, offset=len(out), bank_id=bank_id,
                                    **kind) or {}
        items = page.get("items") or []
        out += items
        if len(items) < _PAGE:
            return out


#: What a clear of one scope came to (``_clear``).
CLEARED, REMAINING, UNCITED = "cleared", "remaining", "uncited"


def _clear(client: Any, bank_id: str, scope: str) -> str:
    """Clear *scope*'s observations and confirm by a read that none remain (``CLEARED``).  The
    whole bank: Hindsight's bank-wide clear.  One counterparty: the per-memory clear over its
    consolidated facts (each is requeued), then over whatever the observations still left cite,
    until a read finds none.  A successful read that finds observations left, none of which
    cites anything, is ``UNCITED``: the per-memory clear cannot reach them, and the whole bank's
    invalidation is owed instead.  Observations still citing something after the last round
    are ``REMAINING``, tried again next run; a failed request raises."""
    observation = {"type": "observation"}
    if scope == WHOLE_BANK:
        client.clear_observations(bank_id=bank_id)
        return REMAINING if _listed(client, bank_id, scope, **observation) else CLEARED
    sources = {str(m["id"]) for m in _listed(client, bank_id, scope, consolidation_state="done")}
    for _ in range(_CLEAR_ROUNDS):
        for memory in sorted(sources):
            client.clear_memory_observations(memory, bank_id=bank_id)
        found = _listed(client, bank_id, scope, **observation)
        if not found:
            return CLEARED
        sources = {str(s) for o in found for s in o.get("source_memory_ids") or []}
        if not sources:
            return UNCITED
    return REMAINING


def _deletions_done(conn: sqlite3.Connection, bank_id: str, scope: str,
                    deleting: Callable[[str, Optional[str]], bool]) -> bool:
    """No eligible document of *scope* still waits on a deletion Olo will send (*deleting*:
    whether a document whose server copy has basis *basis* is still to be deleted — a
    replacement not yet made, or a retirement not yet final)."""
    from olo.hindsight_replace import ABSENT
    if _retirement_queued(conn, bank_id, scope):
        return False                     # a queued retirement, tracked or not, is not done
    for doc, basis, rscope in conn.execute(
            "SELECT signal_id, server_basis, retained_scope FROM hindsight_projection"
            " WHERE bank_id=?", (bank_id,)):
        if rscope == "" or basis == ABSENT:
            continue
        if scope != WHOLE_BANK and rscope not in (None, WHOLE_BANK, scope):
            continue
        if deleting(doc, basis):
            return False
    return True


def withholding(conn: sqlite3.Connection, bank_id: str,
                kept: Callable[[str], bool]) -> list[str]:
    """Documents the server may hold that withhold their scope's learned memory although no
    deletion of them is owed: eligible, not recorded absent, and neither desired nor retirable
    (*kept*: True for those) -- content unreadable for now, or a commitment not yet settled.
    For health: they are not deleted, and their scope stays withheld until they are current."""
    from olo.hindsight_replace import ABSENT
    return sorted(doc for doc, basis, rscope in conn.execute(
        "SELECT signal_id, server_basis, retained_scope FROM hindsight_projection WHERE"
        " bank_id=?", (bank_id,)) if rscope != "" and basis != ABSENT and kept(doc))


def discharge(conn: sqlite3.Connection, cfg: Any, now: str, counts: dict,
              deleting: Callable[[str, Optional[str]], bool]) -> None:
    """Clear and discharge what *cfg*'s bank owes, once its deletions are done (a deletion that
    failed leaves the old facts a later consolidation would learn from again: see
    ``_deletions_done``) and no consolidation of it is unsettled or listed by the server (see
    module).  A failure leaves it owed for the next run."""
    from olo.hindsight.client import HindsightError
    from olo.hindsight.lease import begin_held
    from olo.hindsight_replace import owe_refresh
    from olo.hindsight_unsettled import unsettled_operations
    from olo.projection import _server_consolidation   # a successor Olo was never told of
    owed = owed_scopes(conn, cfg.bank_id)
    if not owed:
        return
    counts["invalidation_owed"] = owed[:20]
    whole = cfg.role == "business" or WHOLE_BANK in owed
    if not all(_deletions_done(conn, cfg.bank_id, s, deleting)
               for s in ([WHOLE_BANK] if whole else owed)):
        counts["invalidation_waiting"] = len(owed)   # a deletion or replacement is not done
        return
    try:
        if unsettled_operations(conn, cfg.bank_id, ("consolidation", "server")) or \
                _server_consolidation(cfg.client, cfg.bank_id):
            counts["invalidation_waiting"] = len(owed)
            return
        scopes = [WHOLE_BANK] if whole else owed
        outcomes = {s: _clear(cfg.client, cfg.bank_id, s) for s in scopes}
    except HindsightError as exc:
        counts["invalidation_failed"] = len(owed)
        counts["invalidation_failed_reason"] = f"{type(exc).__name__}: {exc}"[:200]
        return
    uncited = [s for s, outcome in outcomes.items() if outcome == UNCITED]
    if uncited:
        # Recorded before the bank-wide clear is sent (a later pass, under the whole bank's
        # conditions); recall withholds the bank's learned memory from now on.
        begin_held(conn, cfg.lease)
        owe_invalidation(conn, cfg.bank_id, WHOLE_BANK, now,
                         "observations citing nothing remain in " + ", ".join(uncited))
        conn.execute("COMMIT")
        counts["invalidation_escalated"] = uncited[:20]
    cleared = [s for s, outcome in outcomes.items() if outcome == CLEARED]
    done = owed if cleared == [WHOLE_BANK] else [s for s in owed if s in cleared]
    if not done:
        if not uncited:
            counts["invalidation_failed"] = len(owed)
        return
    begin_held(conn, cfg.lease)
    for scope in done:
        conn.execute("UPDATE hindsight_invalidation_due SET discharged_at=? WHERE bank_id=?"
                     " AND scope=? AND discharged_at IS NULL", (now, cfg.bank_id, scope))
    if cfg.role == "business":       # a refresh requested before the clear never settles it
        row = conn.execute("SELECT reason FROM hindsight_refresh_due WHERE bank_id=?",
                           (cfg.bank_id,)).fetchone()
        owe_refresh(conn, cfg.bank_id, now, row[0] if row else "learned memory cleared")
    conn.execute("COMMIT")
    counts["invalidation_cleared"] = len(done)


def conditions(conn: sqlite3.Connection) -> list[str]:
    """For health: each bank's owed invalidations, whose learned memory is withheld."""
    try:
        rows = conn.execute("SELECT bank_id, scope, since, reason FROM hindsight_invalidation_due"
                            " WHERE discharged_at IS NULL ORDER BY bank_id, scope").fetchall()
    except sqlite3.OperationalError:
        return []
    return [f"bank {bank}: learned memory of {'the whole bank' if scope == WHOLE_BANK else scope}"
            f" withheld since {since} until it is cleared ({reason[:120]})"
            for bank, scope, since, reason in rows]
