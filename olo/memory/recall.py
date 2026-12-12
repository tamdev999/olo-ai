"""The semantic retrieval path (§5, "Two retrieval paths"): Hindsight recall scoped by code to one
counterparty or to the business bank, every item labelled with its provenance.

Scope is set by code, never by the caller's query: a counterparty recall asks Hindsight only for
memories tagged with that counterparty (``all_strict``: an untagged memory is never returned —
the non-strict modes would add them, verified live), and the business recall only for the
business bank's tag.  Every returned item is then checked again against olo.db, and anything
that does not belong to the scope is dropped and counted, so stale tags or metadata from
Hindsight fail closed:

* a provider-record document belongs to a counterparty only if olo.db's current derivation
  projects that exact document for them (olo.projection.ledger_document_owners): the versions of
  their span and the reassignment documents that tell them it began or ended — never another
  counterparty's later version of a reassigned record;
* an owner fact only while its current version is stated and scoped to them (business: stated
  and unscoped); a retracted fact is never recalled as one;
* a business commitment or outcome only if olo.db records it for them; a business outcome only
  under the identifier its record holds;
* a derived item (an observation, a mental model) only if it cites source memories and every
  one of them comes from a document that passes the same check — so derived memory cannot carry
  what its sources could not.

Provenance comes from where an item came from, never from its text: a fact extracted from a
document takes that document's label (olo.memory.provenance), and anything Hindsight derived
itself (observations, mental models) is ``learned``.  Recall is probabilistic and can miss;
anything stated as fact or acted on must be reachable on the exact path
(olo.memory.timeline).
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Optional

from olo.memory.documents import BUSINESS_SCOPE_TAG
from olo.memory.provenance import (
    DERIVED,
    LEARNED,
    OWNER_STATED,
    PROVIDER_STATE,
    signal_provenance,
)

__all__ = ["RecallResult", "Recalled", "recall_business", "recall_counterparty"]

_DERIVED_TYPES = ("observation", "mental_model")


@dataclass(frozen=True)
class Recalled:
    text: str
    type: str
    provenance: str
    document_id: Optional[str]
    memory_id: Optional[str]


@dataclass
class RecallResult:
    items: list[Recalled] = field(default_factory=list)
    dropped: int = 0


class _Registry:
    """olo.db's answer to "whose is this document", computed once per recall."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._ledger: Optional[dict[str, str]] = None

    def ledger_owner(self, doc: str) -> Optional[str]:
        if self._ledger is None:
            from olo.projection import ledger_document_owners
            self._ledger = ledger_document_owners(self.conn)
        return self._ledger.get(doc)

    def fact(self, fact_id: str) -> Optional[tuple[str, Optional[str]]]:
        """The current version's (status, scope) of a fact."""
        row = self.conn.execute(
            "SELECT status, scope_contact_id FROM owner_fact_versions WHERE fact_id=?"
            " ORDER BY version DESC LIMIT 1", (fact_id,)).fetchone()
        return (row[0], row[1]) if row else None


def _counterparty_label(reg: _Registry, doc: str, cid: str) -> Optional[str]:
    """The provenance of *doc* when olo.db says it belongs to counterparty *cid*, else None."""
    conn = reg.conn
    if doc.startswith("sig:"):
        row = conn.execute(
            "SELECT s.kind, s.payload FROM signals s JOIN signal_resolution sr"
            " ON sr.signal_id = s.external_id AND sr.source = s.source"
            " WHERE s.external_id=? AND sr.identity_status='resolved' AND sr.contact_id=?",
            (doc[4:], cid)).fetchone()
        if row is None:
            return None
        payload = json.loads(row[1]) if isinstance(row[1], str) else dict(row[1])
        return signal_provenance(row[0], payload)
    head, _, rest = doc.partition(":")
    if head == "ledger":
        return PROVIDER_STATE if reg.ledger_owner(doc) == cid else None
    if head == "fact":
        return OWNER_STATED if reg.fact(rest) == ("stated", cid) else None
    owner_sql = {
        "bc": "SELECT 1 FROM business_commitments WHERE id=? AND contact_id=?",
        "outcome": "SELECT 1 FROM outcome_records WHERE id=? AND contact_id=?",
    }.get(head)
    if owner_sql is None or not conn.execute(owner_sql, (rest, cid)).fetchone():
        return None
    return DERIVED


def _business_label(reg: _Registry, doc: str) -> Optional[str]:
    from olo.memory.outcomes import BUSINESS_PREFIX
    if doc.startswith("fact:"):
        return OWNER_STATED if reg.fact(doc[5:]) == ("stated", None) else None
    if doc in ("profile:business", "config:enforced"):
        return OWNER_STATED
    if doc.startswith(BUSINESS_PREFIX):
        held = reg.conn.execute("SELECT 1 FROM outcome_records WHERE business_ref=?",
                                (doc[len(BUSINESS_PREFIX):],)).fetchone()
        return DERIVED if held else None
    return None


def _sources_pass(r: dict, source_facts: dict, label_of) -> bool:
    """A derived item cites source memories, and each comes from a document in scope."""
    cited = r.get("source_fact_ids") or r.get("source_memory_ids") or []
    if not cited:
        return False
    for fid in cited:
        fact = source_facts.get(str(fid)) or {}
        doc = fact.get("document_id")
        if not doc or label_of(doc) is None:
            return False
    return True


def _label(resp: dict, tag: str, label_of) -> RecallResult:
    out = RecallResult()
    source_facts = resp.get("source_facts") or {}
    for r in resp.get("results") or []:
        if tag not in (r.get("tags") or []):
            out.dropped += 1
            continue
        kind = r.get("type") or ""
        doc = r.get("document_id")
        if kind in _DERIVED_TYPES:
            provenance: Optional[str] = (LEARNED if _sources_pass(r, source_facts, label_of)
                                         else None)
        else:
            provenance = label_of(doc) if doc else None
        if provenance is None:
            out.dropped += 1
            continue
        out.items.append(Recalled(r.get("text") or "", kind, provenance, doc, r.get("id")))
    return out


def recall_counterparty(conn: sqlite3.Connection, client: Any, bank_id: str, contact_id: str,
                        query: str, *, max_tokens: int = 2000) -> RecallResult:
    """Recall from one counterparty's memory only."""
    if not contact_id.startswith("cid_"):
        raise ValueError("a counterparty recall is scoped to one rolodex contact")
    tag = f"ent:{contact_id}"
    resp = client.recall(query, tags=[tag], tags_match="all_strict", max_tokens=max_tokens,
                         trace=False, bank_id=bank_id, include_source_facts=True)
    reg = _Registry(conn)
    return _label(resp, tag, lambda doc: _counterparty_label(reg, doc, contact_id))


def recall_business(conn: sqlite3.Connection, client: Any, bank_id: str, query: str, *,
                    max_tokens: int = 2000) -> RecallResult:
    """Recall from the business bank: how the business operates and what Olo has learned."""
    resp = client.recall(query, tags=[BUSINESS_SCOPE_TAG], tags_match="all_strict",
                         max_tokens=max_tokens, trace=False, bank_id=bank_id,
                         include_source_facts=True)
    reg = _Registry(conn)
    return _label(resp, BUSINESS_SCOPE_TAG, lambda doc: _business_label(reg, doc))
