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
* a signal by its canonical handle (``sig:<source>:<external id>``) only if that one signal is
  verified as theirs alone — never by its external id alone (F8) — and a signal with several
  participants only by their own copy of it (``sigfor:<contact id>:sig:...``, decision A,
  olo.participants): never another participant's copy, and never a representation the
  participant set no longer matches;
* an owner fact only while its current version is stated, scoped to them and its source still
  resolvable; a retracted fact is never recalled as one;
* a business commitment or outcome only if olo.db records it for them;
* and every projected document of theirs (a signal document, a provider-record document, an
  owner fact, a business commitment, an outcome) only while the server's copy is the one Olo
  confirmed for the exact rendering olo.db produces now (the outbox's fingerprint, as for the
  business bank), confirmed under the replacement contract (olo.hindsight_replace: deleted and
  retained anew, never retained over an earlier rendering, whose facts Hindsight's delta retain
  would keep): an earlier version of a corrected fact or an updated commitment, still held
  while the new one is being projected, is never returned as current, and neither is anything
  derived from it;
* in the business bank, only a document the business bank's own gate admits now
  (olo.memory.documents.business_bank: a held document, a profile that does not exist, an
  enforced configuration other than the one named, an outcome no record holds — none passes),
  and only while the server's copy is the one Olo confirmed for that exact rendering (the
  outbox's fingerprint), so a document a failed retirement left behind, or an older version,
  never passes (F3);
* a derived item (an observation, a mental model) only if it cites source memories and every
  one of them comes from a document that passes the same check — so derived memory cannot carry
  what its sources could not;
* and, because those citations are Hindsight's claim rather than proof of everything the text
  drew on, a derived item only while its scope's learned memory is current: no invalidation of
  that counterparty (or of the business bank) is owed, and every consolidated document the server
  may hold in it is in its current rendering (olo.hindsight_derived).  That state is read before
  the recall request is sent.  Nor is a counterparty's learned memory recalled while their
  commitments are unsettled (C19.3, C20.2): what Hindsight learned may restate one it does not
  cite.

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
from pathlib import Path
from typing import Any, Optional

from olo.memory.documents import BUSINESS_SCOPE_TAG
from olo.memory.provenance import (
    DERIVED,
    LEARNED,
    OWNER_STATED,
    PROVIDER_STATE,
    signal_provenance,
)
from olo.memory.timeline import Entry, gap_entries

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
    #: The gaps in the counterparty's record, each at its message's position (A12): nothing
    #: recalled, or not recalled, shows that something never happened there.
    gaps: list[Entry] = field(default_factory=list)


class _Registry:
    """olo.db's answer to "whose is this document, and is the server's copy current", computed
    once per recall."""

    def __init__(self, conn: sqlite3.Connection, bank_id: str,
                 await_commitment: bool = True) -> None:
        self.conn = conn
        self.bank_id = bank_id
        #: The projection's commitment-eligibility setting (ProjectionConfig.await_commitment):
        #: a signal document it does not project now has no current rendering here either.
        self.await_commitment = await_commitment
        self._ledger: Optional[dict[str, str]] = None
        self._fresh: Optional[set[str]] = None
        self._confirmed: Optional[dict[str, str]] = None
        self._current: Optional[dict[str, str]] = None

    def fresh(self, doc: str) -> bool:
        """The server's copy of *doc* is the one Olo confirmed for its current rendering."""
        if self._fresh is None:
            from olo.memory.documents import counterparty_documents
            from olo.projection import STRUCTURED_STRATEGY, _fingerprint, _ledger_documents
            current = {item["document_id"]: _fingerprint(item) for item in
                       _ledger_documents(self.conn)
                       + counterparty_documents(self.conn, STRUCTURED_STRATEGY)}
            self._fresh = {d for d, fp in self.confirmed().items() if current.get(d) == fp}
        return doc in self._fresh

    def current(self, doc: str) -> Optional[str]:
        """The fingerprint of *doc*'s rendering olo.db produces now (None: not projected)."""
        if doc.startswith(("sig:", "sigfor:")):
            from olo.participants import owner_of_document
            from olo.projection import _fingerprint, _signal_documents
            from olo.store import signal_by_handle
            signal = signal_by_handle(self.conn, owner_of_document(doc)[1])
            if signal is None:
                return None
            return next((_fingerprint(i) for i in _signal_documents(
                self.conn, signal[1], self.await_commitment, signal[2])
                if i["document_id"] == doc), None)
        if self._current is None:
            from olo.memory.documents import counterparty_documents
            from olo.projection import STRUCTURED_STRATEGY, _fingerprint, _ledger_documents
            self._current = {item["document_id"]: _fingerprint(item) for item in
                             _ledger_documents(self.conn)
                             + counterparty_documents(self.conn, STRUCTURED_STRATEGY)}
        return self._current.get(doc)

    def confirmed(self) -> dict[str, str]:
        """The bank's renderings confirmed under the replacement contract (§5 Replacement):
        never one retained over an earlier rendering."""
        if self._confirmed is None:
            from olo.hindsight_replace import confirmed_renderings
            self._confirmed = confirmed_renderings(self.conn, self.bank_id)
        return self._confirmed

    def ledger_owner(self, doc: str) -> Optional[str]:
        if self._ledger is None:
            from olo.projection import ledger_document_owners
            self._ledger = ledger_document_owners(self.conn)
        return self._ledger.get(doc)

    def fact(self, fact_id: str) -> Optional[tuple[str, Optional[str]]]:
        """The current version's (status, scope) of a fact; a fact whose source no longer
        resolves (a legacy reference) is no fact (F8)."""
        from olo.memory.vault import source_resolvable
        row = self.conn.execute(
            "SELECT status, scope_contact_id, source_handle FROM owner_fact_versions"
            " WHERE fact_id=? ORDER BY version DESC LIMIT 1", (fact_id,)).fetchone()
        if row is None or not source_resolvable(row[2]):
            return None
        return (row[0], row[1])


def _signal_label(reg: _Registry, doc: str, cid: str) -> Optional[str]:
    """A signal's document is *cid*'s only as the participant set projects it now (decision A,
    olo.participants): ``sig:`` when *cid* is its one participant, ``sigfor:<cid>:`` when *cid*
    is one of several; any other representation — superseded, or another participant's copy —
    is no one's here.  And only while the server's copy is the one Olo confirmed for the exact
    rendering olo.db produces now, so an earlier rendering under the same document id (one that
    named another attendee, say) is never returned while its replacement is projected."""
    from olo.participants import document_owners, owner_of_document
    from olo.projection import _fingerprint, _signal_documents
    from olo.store import signal_by_handle
    conn = reg.conn
    owner, handle = owner_of_document(doc)
    signal = signal_by_handle(conn, handle)
    if signal is None or (owner and owner != cid) or (cid, doc) not in {
            (c, d) for c, _, d in document_owners(conn, signal[1], signal[2])}:
        return None
    current = [_fingerprint(i) for i in _signal_documents(conn, signal[1], reg.await_commitment,
                                                          signal[2])
               if i["document_id"] == doc]
    if not current or reg.confirmed().get(doc) != current[0]:
        return None
    payload = json.loads(signal[6]) if isinstance(signal[6], str) else dict(signal[6])
    from olo.canonical import provenance
    return provenance(conn, signal[1], signal[2], signal[3], payload)


def _counterparty_label(reg: _Registry, doc: str, cid: str) -> Optional[str]:
    """The provenance of *doc* when olo.db says it belongs to counterparty *cid*, else None."""
    conn = reg.conn
    if doc.startswith(("sig:", "sigfor:")):
        return _signal_label(reg, doc, cid)
    head, _, rest = doc.partition(":")
    if head == "ledger":
        label = PROVIDER_STATE if reg.ledger_owner(doc) == cid else None
    elif head == "fact":
        label = OWNER_STATED if reg.fact(rest) == ("stated", cid) else None
    else:
        owner_sql = {
            "bc": "SELECT 1 FROM business_commitments WHERE id=? AND contact_id=?",
            "outcome": "SELECT 1 FROM outcome_records WHERE id=? AND contact_id=?",
        }.get(head)
        label = (DERIVED if owner_sql is not None
                 and conn.execute(owner_sql, (rest, cid)).fetchone() else None)
    return label if label is not None and reg.fresh(doc) else None


class _BusinessAuthority:
    """The business bank as olo.db states it now: each document its gate admits, with the
    fingerprint of its rendering, and the copy the outbox confirmed on the server (F3)."""

    def __init__(self, conn: sqlite3.Connection, bank_id: str,
                 enforced_config: Optional[Path]) -> None:
        from olo.hindsight_replace import confirmed_renderings
        from olo.memory.documents import business_bank
        from olo.projection import _fingerprint
        admitted = business_bank(conn, enforced_config=enforced_config).items
        held = {r[0] for r in conn.execute("SELECT document_id FROM business_bank_holds")}
        confirmed = confirmed_renderings(conn, bank_id)
        self.renderings = {item["document_id"]: _fingerprint(item) for item in admitted
                           if item["document_id"] not in held}
        self.labels = {
            item["document_id"]: item["metadata"]["provenance"] for item in admitted
            if item["document_id"] not in held
            and confirmed.get(item["document_id"]) == _fingerprint(item)}

    def label(self, doc: str) -> Optional[str]:
        provenance = self.labels.get(doc)
        return {OWNER_STATED: OWNER_STATED, DERIVED: DERIVED}.get(provenance)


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


def _label(resp: dict, tag: str, label_of, learned: bool) -> RecallResult:
    """Label each item; a derived one only while *learned* (its scope is current)."""
    out = RecallResult()
    source_facts = resp.get("source_facts") or {}
    for r in resp.get("results") or []:
        if tag not in (r.get("tags") or []):
            out.dropped += 1
            continue
        kind = r.get("type") or ""
        doc = r.get("document_id")
        if kind in _DERIVED_TYPES:
            provenance: Optional[str] = (LEARNED if learned and _sources_pass(
                r, source_facts, label_of) else None)
        else:
            provenance = label_of(doc) if doc else None
        if provenance is None:
            out.dropped += 1
            continue
        out.items.append(Recalled(r.get("text") or "", kind, provenance, doc, r.get("id")))
    return out


def recall_counterparty(conn: sqlite3.Connection, client: Any, bank_id: str, contact_id: str,
                        query: str, *, max_tokens: int = 2000,
                        await_commitment: bool = True) -> RecallResult:
    """Recall from one counterparty's memory only.  *await_commitment* is the projection's
    setting (ProjectionConfig.await_commitment): a signal whose commitment the projection waits
    for is not current here either, so neither its document nor its scope's learned memory is
    admitted.  Olo's exact reads of olo.db are unaffected."""
    if not contact_id.startswith("cid_"):
        raise ValueError("a counterparty recall is scoped to one rolodex contact")
    from olo.hindsight_derived import learned_current
    tag = f"ent:{contact_id}"
    reg = _Registry(conn, bank_id, await_commitment)
    learned = learned_current(conn, bank_id, tag, reg.current)     # read before the request
    resp = client.recall(query, tags=[tag], tags_match="all_strict", max_tokens=max_tokens,
                         trace=False, bank_id=bank_id, include_source_facts=True)
    from olo.memory.business_commitments import unsettled_counterparties
    learned = learned and not unsettled_counterparties(conn, contact_id)
    out = _label(resp, tag, lambda doc: _counterparty_label(reg, doc, contact_id), learned)
    out.gaps = gap_entries(conn, contact_id)
    return out


def recall_business(conn: sqlite3.Connection, client: Any, bank_id: str, query: str, *,
                    enforced_config: Optional[Path] = None,
                    max_tokens: int = 2000) -> RecallResult:
    """Recall from the business bank: how the business operates and what Olo has learned.

    *enforced_config* is the executor's configuration file the business bank renders (the one
    the projection uses); without it, no ``config:enforced`` item passes.  A systemic failure
    of the business bank's gate (BusinessBankRefused) admits nothing: it propagates."""
    from olo.hindsight_derived import WHOLE_BANK, learned_current
    authority = _BusinessAuthority(conn, bank_id, enforced_config)  # read before the request
    learned = learned_current(conn, bank_id, WHOLE_BANK, authority.renderings.get)
    resp = client.recall(query, tags=[BUSINESS_SCOPE_TAG], tags_match="all_strict",
                         max_tokens=max_tokens, trace=False, bank_id=bank_id,
                         include_source_facts=True)
    return _label(resp, BUSINESS_SCOPE_TAG, authority.label, learned)
