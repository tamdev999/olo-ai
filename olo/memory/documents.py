"""The Hindsight documents of the vault, commitments and outcomes, for each bank (§5).

Business bank (``business_documents``), recalled in every counterparty's run, so nothing in it
may identify a counterparty:

  ===========================  ===============================================  =============
  document id                  what                                             provenance
  ===========================  ===============================================  =============
  ``fact:<fact id>``           an unscoped owner fact's current statement,      owner_stated
                               verbatim (replaced by a new version, deleted then
                               retained anew under the same id;
                               retired when retracted or scoped)
  ``profile:business``         the business's name and time zone                owner_stated
  ``config:enforced``          the rules the executor enforces, rendered from   owner_stated
                               the executor's own configuration file
  ``bizoutcome:<ref>``         an outcome's de-identified statement             derived
                               (olo.memory.outcomes.business_statement); the
                               ref is the record's stored random identifier,
                               so nothing about the outcome derives it
  ===========================  ===============================================  =============

Counterparty bank (``counterparty_documents``), each tagged with its one counterparty: a scoped
owner fact (``fact:<fact id>``, owner_stated), a business commitment's current version
(``bc:<id>``, derived) and an outcome's full record (``outcome:<id>``, derived).

``business_bank`` returns the business bank's set behind its gate (I7), which re-checks every
item against olo.db at two levels:

* **Systemic** — a document id, tag, entity, scope, metadata key, provenance or strategy outside
  the business set, or an unreadable enforced configuration (only the reading and validating of
  that file is reported as such; any other failure propagates as itself).  Olo's own code built
  every item, so this means the bank itself cannot be validated: ``BusinessBankRefused`` is
  raised and the stage submits and retires nothing.
* **Per document** — a fact that is not a current, unscoped, stated, verbatim owner fact with a
  resolvable source, an outcome whose identifier no record holds or whose record cannot be
  rendered, and any counterparty identifier anywhere in an item: a contact id, an identifier
  value (a phone number in any punctuation — ASCII or Unicode dashes, slashes, dots, spaces —
  compared as digits), a display or organisation name, or a handle that would open a
  counterparty's record.  That document alone is **held**: left out of the set (so an earlier
  version of it is retired) and reported with its reason; every other document goes on.
  Correcting, scoping or retracting a held fact releases it on the next run.

A handle is recognised by its syntax (``olo.memory.timeline``): ``sig:<source>:<id>``,
``legacy:sig:<id>``, ``ledger:<id>:v<n>[:ended]``, ``bc:<id>:v<n>``, ``fact:<id>:v<n>`` of a fact
ever scoped to a counterparty, a commitment's or outcome's own id after ``bc:`` / ``outcome:``,
a contact id, and a gap's reference (``gap_<hex>``).  A word followed by a colon in prose ("Expected outcome:", "Accounting
ledger:", "Shipping to BC:") is not a handle.

Every comparison is made on Unicode-normalised text (``_fold``: NFKC, invisible format
characters removed, case folded), so a name or identifier written in another, visually identical
form is still found; what is stored and submitted is never changed.  Only an item's identifying
content is compared (``_strings``).  Its structural parts are not: its tags and metadata keys
(validated as the business set, systemic), and any value that is exactly the business set's own
vocabulary — a business kind, provenance or fact source, its kind's fixed context label, the
render version, the content's own fingerprint, a fixed document id or a business outcome's
stored reference.  So a contact called "Business" does not hold every document tagged
``olo:business``; a value that is not the set's own (a changed context, a handle as a source)
is still compared as content.

Name matching is by whole token sequence: a counterparty's full display name or organisation
name.  A fragment of a name (a first name alone) is not matched, so it does not hold a fact.  The
business's own name — exactly the name the owner stated in the business profile — is not a
counterparty's (an employee's organisation is the business itself, Fable F4); every other name
and every contact identifier still is.  With no profile there is no exemption.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

from olo.memory.provenance import DERIVED, OWNER_STATED

__all__ = ["BUSINESS_SCOPE_TAG", "BUSINESS_STRATEGY", "BusinessBankRefused", "BusinessSet",
           "Held", "business_bank", "counterparty_documents", "gate_business_documents"]

#: Every business-bank document carries this tag; consolidation is scoped to it.
BUSINESS_SCOPE_TAG = "olo:business"
#: Retain strategy of business-bank documents (registered by olo.projection.prepare_bank).
BUSINESS_STRATEGY = "business"
RENDER_VERSION = "1"

_BUSINESS_PREFIXES = ("fact:", "profile:", "config:", "bizoutcome:")
_BUSINESS_KINDS = ("owner_fact", "business_profile", "enforced_configuration", "outcome")
_BUSINESS_TAGS = frozenset({BUSINESS_SCOPE_TAG, *(f"kind:{k}" for k in _BUSINESS_KINDS)})
_BUSINESS_METADATA = frozenset({
    "kind", "provenance", "render_version", "fact_id", "version", "stated_at", "source",
    "profile_version", "action_type", "decision", "result", "amended_after_counterparty",
    "content_sha256"})
_BUSINESS_PROVENANCE = frozenset({OWNER_STATED, DERIVED})
#: Each business kind's fixed context label.
_CONTEXTS = {
    "owner_fact": "Owner-stated fact, verbatim (authoritative record: olo.db)",
    "business_profile": "Business profile, as the owner stated it",
    "enforced_configuration": "Enforced configuration (the executor's rules)",
    "outcome": "Outcome record, de-identified and rendered by code",
}
#: Where an owner fact came from, as its metadata says it.
_FACT_SOURCES = frozenset({"owner", "business_message"})
#: Each business document id that is fixed (it carries nothing of anyone).
_FIXED_DOCUMENTS = frozenset({"profile:business", "config:enforced"})
#: Handle syntax that opens a counterparty's record (olo.memory.timeline), matched on lower-case
#: text; each needs its body right after the colon, so prose ("outcome: a refund") never matches
#: (technical: Olo's own handle grammar).
_HANDLE_SYNTAX = re.compile(
    r"(?<![\w-])(?:legacy:sig:\S+|sig:\S+"
    r"|ledger:[^\s:]+:v\d+(?::ended)?|bc:[^\s:]+:v\d+|cid_\w+|gap_[0-9a-f]{16})")
#: A fact version handle; it opens a counterparty's record when the fact was ever scoped.
_FACT_HANDLE = re.compile(r"(?<![\w-])fact:([^\s:]+):v\d+")      # technical
#: A commitment or outcome named by its own id (no version).
_ID_HANDLE = re.compile(r"(?<![\w-])(bc|outcome):([a-z0-9_-]{1,64})(?![\w-])")  # technical
#: Name tokens: runs of letters and digits, so punctuation around or inside a name (a full stop,
#: "'s", a hyphen) never hides it; a name and a text are split the same way (technical).
_NAME_TOKEN = re.compile(r"[^\W_]+")
#: Phone punctuation between digits: ASCII and Unicode dashes and minus signs, slashes, dots,
#: brackets and any space (technical: identifier normalisation).
_PHONE_PUNCT = "\\s().\\-/\u2010-\u2015\u2212\u2043\ufe58\ufe63\uff0d\uff0f"
#: A run of digits with phone punctuation between them.
_DIGIT_RUN = re.compile(rf"\+?\d[\d{_PHONE_PUNCT}]*\d")
_PHONE_SHAPE = re.compile(rf"\+?[\d{_PHONE_PUNCT}]+")
#: A phone identifier is compared by its last digits: at least this many must match.
_PHONE_MIN_DIGITS = 7


class BusinessBankRefused(Exception):
    """The business bank cannot be validated (a systemic failure); nothing is submitted or
    retired."""


@dataclass(frozen=True)
class Held:
    """A document the gate keeps out of the business bank, and why."""
    document_id: str
    version: str
    reason: str


@dataclass
class BusinessSet:
    items: list[dict] = field(default_factory=list)
    held: list[Held] = field(default_factory=list)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _item(doc_id: str, content: str, timestamp: str, tags: list[str], metadata: dict,
          strategy: str, context: str, scopes: Optional[list] = None,
          entities: Optional[list] = None) -> dict:
    item = {"content": content, "timestamp": timestamp, "document_id": doc_id,
            "entities": entities or [], "resolve_entities": False, "tags": tags,
            "metadata": {**metadata, "content_sha256": _sha(content),
                         "render_version": RENDER_VERSION},
            "strategy": strategy, "context": context}
    if scopes:
        item["observation_scopes"] = scopes
    return item


def _month(instant: str) -> str:
    """The first instant of *instant*'s UTC month: a business-bank outcome keeps no date."""
    from datetime import UTC
    dt = datetime.fromisoformat(instant).astimezone(UTC)
    return f"{dt.year:04d}-{dt.month:02d}-01T00:00:00Z"


# ── Business bank ────────────────────────────────────────────────────────────

def _config_text(config) -> str:
    lines = ["Enforced configuration: the rules the executor enforces on every action "
             "(authoritative copy: the executor's configuration).",
             f"An approval is valid for {int(config.approval_ttl.total_seconds())} seconds."]
    rules = getattr(config, "scheduling", None)
    if rules is not None:
        days = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
        lines.append(f"Time zone: {rules.time_zone}.")
        for day, spans in zip(days, rules.hours):
            text = ", ".join(f"{a // 60:02d}:{a % 60:02d}-{b // 60:02d}:{b % 60:02d}"
                             for a, b in spans) or "closed"
            lines.append(f"{day}: {text}.")
        lines.append(f"Minimum notice: {int(rules.min_notice.total_seconds() // 60)} minutes; "
                     f"buffer before: {int(rules.buffer_before.total_seconds() // 60)} minutes; "
                     f"buffer after: {int(rules.buffer_after.total_seconds() // 60)} minutes; "
                     f"slot step: {int(rules.step.total_seconds() // 60)} minutes.")
    return "\n".join(lines)


def business_bank(conn: sqlite3.Connection, *,
                  enforced_config: Optional[Path] = None) -> BusinessSet:
    """The documents the business bank should hold, and the ones its gate holds back (see
    module).  Raises BusinessBankRefused on a systemic failure."""
    items, held = _business_documents(conn, enforced_config)
    out = gate_business_documents(conn, items)
    out.held = held + out.held
    return out


def _enforced(enforced_config: Path):
    """The executor's configuration and its modification time.  Only this read and the
    executor's own validation are reported as an unreadable configuration (F4)."""
    from datetime import UTC
    from olo.memory.vault import enforced_configuration
    try:
        config = enforced_configuration(enforced_config)
        changed = datetime.fromtimestamp(Path(enforced_config).stat().st_mtime, UTC)
    except (OSError, ValueError) as exc:
        raise BusinessBankRefused(
            f"the enforced configuration cannot be read: {type(exc).__name__}: {exc}") from exc
    return config, changed


def _business_documents(conn: sqlite3.Connection, enforced_config: Optional[Path]
                        ) -> tuple[list[dict], list[Held]]:
    """Every candidate document, and the outcomes held because their record cannot be rendered
    (one bad record holds its own document, never the bank).  Reading *enforced_config* raises
    BusinessBankRefused rather than leave the rules out; its document is dated by the file's
    modification time, so an unchanged file is not resubmitted."""
    from olo.memory.outcomes import BUSINESS_PREFIX, business_refs, business_statement, outcomes_of
    from olo.memory.vault import current_facts, current_profile
    tags = [BUSINESS_SCOPE_TAG]
    scopes = [[BUSINESS_SCOPE_TAG]]
    items: list[dict] = []
    held: list[Held] = []
    for f in current_facts(conn):
        if f.status != "stated" or f.scope_contact_id is not None:
            continue
        items.append(_item(
            f"fact:{f.fact_id}", f.statement, f.stated_at, [*tags, "kind:owner_fact"],
            {"kind": "owner_fact", "provenance": OWNER_STATED, "fact_id": f.fact_id,
             "version": str(f.version), "stated_at": f.stated_at,
             "source": "owner" if f.source_handle.startswith("owner:") else "business_message"},
            BUSINESS_STRATEGY, _CONTEXTS["owner_fact"], scopes))
    profile = current_profile(conn)
    if profile is not None:
        items.append(_item(
            "profile:business",
            f"The business is called {profile.name}. Its time zone is {profile.time_zone}.",
            profile.stated_at, [*tags, "kind:business_profile"],
            {"kind": "business_profile", "provenance": OWNER_STATED,
             "profile_version": str(profile.version), "stated_at": profile.stated_at},
            BUSINESS_STRATEGY, _CONTEXTS["business_profile"], scopes))
    if enforced_config is not None:
        config, changed = _enforced(enforced_config)
        items.append(_item(
            "config:enforced", _config_text(config), changed.strftime("%Y-%m-%dT%H:%M:%SZ"),
            [*tags, "kind:enforced_configuration"],
            {"kind": "enforced_configuration", "provenance": OWNER_STATED},
            BUSINESS_STRATEGY, _CONTEXTS["enforced_configuration"], scopes))
    from olo.memory.outcomes import OutcomeRefused
    refs = business_refs(conn)
    for o in outcomes_of(conn):
        doc = BUSINESS_PREFIX + refs[o.id]
        try:
            statement, month = business_statement(o), _month(o.decided_at)
        except (OutcomeRefused, ValueError) as exc:
            held.append(Held(doc, "", f"its outcome record cannot be rendered: "
                                      f"{type(exc).__name__}: {exc}"[:200]))
            continue
        items.append(_item(
            doc, statement, month, [*tags, "kind:outcome"],
            {"kind": "outcome", "provenance": DERIVED, "action_type": o.action_type,
             "decision": o.decision, "result": o.result,
             "amended_after_counterparty": str(o.amended_after_counterparty).lower()},
            BUSINESS_STRATEGY, _CONTEXTS["outcome"], scopes))
    return items, held


# ── The business bank's gate ─────────────────────────────────────────────────

def _fold(text: str) -> str:
    """*text* for comparison only: NFKC-normalised, invisible format characters (category Cf,
    such as zero-width spaces) removed, case folded (technical: Unicode normalisation)."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(c for c in text if unicodedata.category(c) != "Cf").casefold()


def _tokens(text: str) -> tuple[str, ...]:
    return tuple(_NAME_TOKEN.findall(_fold(text)))


def _identifiers(conn: sqlite3.Connection
                 ) -> tuple[set[str], set[str], set[tuple[str, ...]]]:
    """Every counterparty's identifying strings, folded (``_fold``): exact values (contact ids
    and identifier values), phone-shaped identifiers as digits, and names as token sequences."""
    values: set[str] = set()
    phones: set[str] = set()
    names: set[tuple[str, ...]] = set()
    for (cid, name) in conn.execute("SELECT id, display_name FROM contacts"):
        values.add(_fold(cid))
        if name:
            names.add(_tokens(name))
    for (value,) in conn.execute("SELECT identifier_value FROM contact_identifiers"):
        if not value:
            continue
        folded = _fold(value.strip())
        values.add(folded)
        digits = _digits(folded)
        if _PHONE_SHAPE.fullmatch(folded) and len(digits) >= _PHONE_MIN_DIGITS:
            phones.add(digits)
    for (name,) in conn.execute(
            "SELECT o.name FROM organizations o WHERE o.id IN"
            " (SELECT organization_id FROM contacts WHERE organization_id IS NOT NULL)"):
        if name:
            names.add(_tokens(name))
    # The business's own name, exactly as the owner stated it in the business profile, is not a
    # counterparty's: an employee's organisation is the business itself (Fable, F4).  Nothing
    # else is exempt, and without a profile nothing is.
    from olo.memory.vault import current_profile
    profile = current_profile(conn)
    if profile is not None:
        names.discard(_tokens(profile.name))
    return values, phones, {n for n in names if n and sum(map(len, n)) >= 2}


def _digits(text: str) -> str:
    """The decimal digits of *text*, any script's digits read as their value."""
    return "".join(str(unicodedata.digit(c)) for c in text if c.isdigit())


def _phone_in(text: str, phones: set[str]) -> bool:
    """A run of digits in *text* (any punctuation between them) that is a phone identifier, or
    its last digits: ``555-123-4567`` matches ``+15551234567``."""
    for run in _DIGIT_RUN.findall(text):
        digits = _digits(run)
        if len(digits) < _PHONE_MIN_DIGITS:
            continue
        if any(p.endswith(digits) or digits.endswith(p) for p in phones):
            return True
    return False


def _structural(item: dict, key: str, value: str, refs: set[str]) -> bool:
    """*value* (of metadata *key*, or the item's ``document_id`` / ``context``) is exactly the
    business set's own vocabulary (see module)."""
    from olo.memory.outcomes import BUSINESS_PREFIX
    meta = item.get("metadata") or {}
    return {
        "document_id": value in _FIXED_DOCUMENTS or (value.startswith(BUSINESS_PREFIX)
                                                      and value[len(BUSINESS_PREFIX):] in refs),
        "context": value == _CONTEXTS.get(str(meta.get("kind"))),
        "kind": value in _CONTEXTS,
        "provenance": value in _BUSINESS_PROVENANCE,
        "source": value in _FACT_SOURCES,
        "render_version": value == RENDER_VERSION,
        "content_sha256": value == _sha(str(item.get("content", ""))),
    }.get(key, False)


def _strings(item: dict, refs: set[str]) -> list[str]:
    """The identifying content of a business item (see module): its text, its document id and
    context and its metadata values, less what is structural (a fact's id is content)."""
    doc = str(item.get("document_id", ""))
    fields = [("document_id", doc.removeprefix("fact:")),
              ("content", item.get("content", "")), ("context", item.get("context", "")),
              *((str(k), str(v)) for k, v in (item.get("metadata") or {}).items())]
    return [v for k, v in fields if v and not _structural(item, k, str(v), refs)]


def _names_in(text: str, names: set[tuple[str, ...]]) -> bool:
    tokens = _tokens(text)
    for name in names:
        n = len(name)
        if any(tuple(tokens[i:i + n]) == name for i in range(len(tokens) - n + 1)):
            return True
    return False


def _refuse(doc: str, why: str) -> None:
    raise BusinessBankRefused(f"business bank refuses {doc!r}: {why}")


def _systemic(item: dict) -> None:
    """Raise unless *item* has the business bank's shape (Olo's own code built it)."""
    doc = str(item.get("document_id", ""))
    if not doc.startswith(_BUSINESS_PREFIXES):
        _refuse(doc, "not a business document id")
    if item.get("entities") or item.get("resolve_entities"):
        _refuse(doc, "a business document names no entity")
    if not set(item.get("tags", [])) <= _BUSINESS_TAGS:
        _refuse(doc, f"tags outside the business set: "
                     f"{sorted(set(item.get('tags', [])) - _BUSINESS_TAGS)}")
    if item.get("observation_scopes", [[BUSINESS_SCOPE_TAG]]) != [[BUSINESS_SCOPE_TAG]]:
        _refuse(doc, "observation scopes outside the business scope")
    meta = item.get("metadata") or {}
    if not set(meta) <= _BUSINESS_METADATA:
        _refuse(doc, f"metadata outside the business set: {sorted(set(meta) - _BUSINESS_METADATA)}")
    if meta.get("provenance") not in _BUSINESS_PROVENANCE:
        _refuse(doc, f"provenance {meta.get('provenance')!r} is not the business's")
    if item.get("strategy") != BUSINESS_STRATEGY:
        _refuse(doc, "not the business retain strategy")


@dataclass(frozen=True)
class _Known:
    """What olo.db names that a handle could open: commitment and outcome ids, and the facts
    ever scoped to a counterparty (lower-case)."""
    commitments: frozenset
    outcomes: frozenset
    scoped_facts: frozenset

    @classmethod
    def read(cls, conn: sqlite3.Connection) -> _Known:
        def ids(sql: str) -> frozenset:
            return frozenset(str(r[0]).lower() for r in conn.execute(sql))
        return cls(ids("SELECT id FROM business_commitments"), ids("SELECT id FROM outcome_records"),
                   ids("SELECT DISTINCT fact_id FROM owner_fact_versions"
                       " WHERE scope_contact_id IS NOT NULL"))


def _handle_in(low: str, known: _Known) -> bool:
    """*low* (lower-case) holds a handle that opens a counterparty's record (see module)."""
    if _HANDLE_SYNTAX.search(low):
        return True
    if any(m.group(1) in known.scoped_facts for m in _FACT_HANDLE.finditer(low)):
        return True
    return any(m.group(2) in (known.commitments if m.group(1) == "bc" else known.outcomes)
               for m in _ID_HANDLE.finditer(low))


def _hold_reason(item: dict, facts: dict, refs: set[str], values: set[str], phones: set[str],
                 names: set[tuple[str, ...]], known: _Known) -> Optional[str]:
    """Why this one document may not be in the business bank, or None."""
    from olo.memory.outcomes import BUSINESS_PREFIX
    from olo.memory.vault import source_resolvable
    doc = str(item.get("document_id", ""))
    if doc.startswith("fact:"):
        f = facts.get(doc[5:])
        if f is None or f.status != "stated" or f.scope_contact_id is not None:
            return "only an unscoped, stated owner fact"
        if item.get("content") != f.statement:
            return "an owner fact is its statement, verbatim"
        if not source_resolvable(f.source_handle):
            return "its source reference names no single stored signal (legacy, unresolved)"
    if doc.startswith(BUSINESS_PREFIX) and doc[len(BUSINESS_PREFIX):] not in refs:
        return "no outcome record holds this identifier"
    for text in _strings(item, refs):
        low = _fold(text)
        if _handle_in(low, known):
            return "a handle that opens a counterparty's record"
        if any(v in low for v in values) or _phone_in(low, phones):
            return "a counterparty identifier"
        if _names_in(text, names):
            return "a counterparty's name"
    return None


def gate_business_documents(conn: sqlite3.Connection, items: list[dict]) -> BusinessSet:
    """Split *items* into the documents the business bank may hold and the ones held back (see
    module); raise BusinessBankRefused on a systemic failure."""
    from olo.memory.outcomes import business_refs
    from olo.memory.vault import current_facts
    for item in items:
        _systemic(item)
    values, phones, names = _identifiers(conn)
    facts = {f.fact_id: f for f in current_facts(conn)}
    refs = set(business_refs(conn).values())
    known = _Known.read(conn)
    out = BusinessSet()
    for item in items:
        why = _hold_reason(item, facts, refs, values, phones, names, known)
        if why is None:
            out.items.append(item)
        else:
            meta = item.get("metadata") or {}
            out.held.append(Held(str(item["document_id"]),
                                 str(meta.get("version") or meta.get("profile_version") or ""),
                                 why))
    return out


# ── Counterparty bank ────────────────────────────────────────────────────────

def counterparty_documents(conn: sqlite3.Connection, structured_strategy: str) -> list[dict]:
    """Scoped owner facts, business commitments and outcomes, each in its counterparty's
    memory only.  A retracted commitment is no document (its copy is retired); an unsettled one
    is not projected at present (its copy is kept, unrecalled: olo.projection)."""
    from olo.memory.business_commitments import (RETRACTED, commitments_of,
                                                 unsettled_counterparties)
    from olo.memory.outcomes import counterparty_text, outcomes_of
    from olo.memory.vault import current_facts
    from olo.purges import commitment_as_read, outcome_as_read
    items = []

    def tagged(cid: str, kind: str) -> tuple[list, list, list]:
        ent = f"ent:{cid}"
        return [ent, f"kind:{kind}"], [[ent]], [{"text": cid, "type": "person"}]

    from olo.memory.vault import source_resolvable
    for f in current_facts(conn):
        if (f.status != "stated" or f.scope_contact_id is None
                or not source_resolvable(f.source_handle)):
            continue                   # an unresolved legacy source authorises no fact (F8)
        tags, scopes, ents = tagged(f.scope_contact_id, "owner_fact")
        items.append(_item(
            f"fact:{f.fact_id}", f.statement, f.stated_at, tags,
            {"kind": "owner_fact", "provenance": OWNER_STATED, "fact_id": f.fact_id,
             "version": str(f.version), "scope": f.scope_contact_id},
            structured_strategy,
            f"Owner-stated fact about counterparty {f.scope_contact_id}, verbatim", scopes, ents))
    unsettled = unsettled_counterparties(conn)
    for c in commitments_of(conn):
        if c.status == RETRACTED or c.contact_id in unsettled:
            continue
        c = commitment_as_read(conn, c)
        tags, scopes, ents = tagged(c.contact_id, "business_commitment")
        due = f" Due {c.due_at}." if c.due_at else ""
        items.append(_item(
            f"bc:{c.commitment_id}",
            f"Business commitment ({c.status}) to counterparty {c.contact_id}: {c.promise}.{due}"
            f" Derived from {c.source_handle}; not provider state.", c.recorded_at, tags,
            {"kind": "business_commitment", "provenance": DERIVED,
             "commitment_id": c.commitment_id, "version": str(c.version), "status": c.status,
             "source_handle": c.source_handle}, structured_strategy,
            "Business commitment (derived)", scopes, ents))
    for o in outcomes_of(conn):
        tags, scopes, ents = tagged(o.contact_id, "outcome")
        items.append(_item(
            f"outcome:{o.id}", counterparty_text(outcome_as_read(conn, o)), o.decided_at, tags,
            {"kind": "outcome", "provenance": DERIVED, "outcome_id": o.id,
             "decision": o.decision, "result": o.result, "source_handle": o.source_handle,
             "owner_reason_provenance": OWNER_STATED if o.owner_reason else ""},
            structured_strategy, "Outcome record", scopes, ents))
    return items
