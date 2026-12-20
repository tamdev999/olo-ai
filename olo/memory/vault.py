"""The business vault in olo.db: the owner, owner-stated facts, the business profile, and the
enforced configuration read from the executor's own file.

* **The owner** is one verified identity (``bind_owner``), bound once.  Retiring it and binding
  another is a deliberate, recorded act; two can never be active.  This is the current rule, not
  a permanent restriction: the table holds a history of identities.
* **Owner-stated facts** are kept verbatim, versioned, each with its author, the owner who
  approved it, how it was approved, the handle of the source it was stated in, and when.  A
  version may be scoped to one counterparty (a relationship the owner states is such a fact);
  a scoped fact is that counterparty's memory only and never reaches the business bank.  The
  approver must be the active owner identity: approval authority over actions (the executor's
  enrolled operators) grants no authority over facts.  A fact cannot cite counterparty-authored
  text as its source (I7): what a counterparty wrote is never owner-stated.
* **The business profile** holds the business's name and time zone, versioned like a fact.
  ``business_local_time`` renders an instant in the business's zone with no capability
  configured.
* **Enforced configuration** is never copied into olo.db: ``enforced_configuration`` parses the
  executor's own configuration file with the executor's own parser (``olo.executor.config``), so
  the agent and the executor read one copy of each rule.  ``time_zone_conflict`` reports a
  profile whose zone differs from the zone the executor enforces.

Nothing here decides anything from what a statement says: statements are stored and rendered
verbatim.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from olo.memory.provenance import COUNTERPARTY_STATED, signal_provenance

__all__ = [
    "FactVersion",
    "NotOwner",
    "Profile",
    "VaultRefused",
    "bind_owner",
    "business_local_time",
    "current_facts",
    "current_profile",
    "enforced_configuration",
    "fact_history",
    "owner_approval",
    "owner_identity",
    "retire_owner",
    "source_resolvable",
    "state_fact",
    "state_profile",
    "time_zone_conflict",
]

#: The longest statement kept; a longer one is refused, never truncated.
MAX_STATEMENT = 4000
_SOURCE_PREFIXES = ("owner:", "sig:")


class VaultRefused(ValueError):
    """A vault write was refused; nothing was written."""


class NotOwner(VaultRefused):
    """The approver is not the active owner identity."""


@dataclass(frozen=True)
class FactVersion:
    fact_id: str
    version: int
    statement: str
    status: str
    scope_contact_id: Optional[str]
    author: str
    approver: str
    approval: str
    source_handle: str
    stated_at: str
    recorded_at: str


@dataclass(frozen=True)
class Profile:
    version: int
    name: str
    time_zone: str
    author: str
    approver: str
    approval: str
    source_handle: str
    stated_at: str


# ── The owner ────────────────────────────────────────────────────────────────

def _identity(value: str) -> str:
    v = (value or "").strip().lower()
    if not v or "@" not in v or any(c.isspace() for c in v) or len(v) > 254:
        raise VaultRefused("an owner identity is a verified email address")
    return v


def owner_identity(conn: sqlite3.Connection) -> Optional[str]:
    row = conn.execute(
        "SELECT identity FROM owner_identities WHERE retired_at IS NULL").fetchone()
    return row[0] if row else None


def bind_owner(conn: sqlite3.Connection, identity: str, *, verified_via: str, now: str) -> str:
    """Bind the owner's verified identity; repeating the same binding is a no-op.  Refused while
    another identity is active."""
    who = _identity(identity)
    if not (verified_via or "").strip():
        raise VaultRefused("an owner identity records how it was verified")
    current = owner_identity(conn)
    if current == who:
        return who
    if current is not None:
        raise VaultRefused("an owner identity is already bound; retire it first")
    conn.execute("INSERT INTO owner_identities (identity, verified_via, bound_at)"
                 " VALUES (?,?,?)", (who, verified_via.strip(), now))
    conn.commit()
    return who


def retire_owner(conn: sqlite3.Connection, *, now: str) -> None:
    conn.execute("UPDATE owner_identities SET retired_at=? WHERE retired_at IS NULL", (now,))
    conn.commit()


def owner_approval(conn: sqlite3.Connection, approver: str, approval: str,
                   what: str = "this record") -> str:
    """The bound owner identity, when *approver* is it and *approval* says how it was given;
    refused otherwise.  *what* is approved, in the refusal's words."""
    owner = owner_identity(conn)
    if owner is None:
        raise NotOwner("no owner identity is bound")
    if _identity(approver) != owner:
        raise NotOwner(f"only the owner approves {what}")
    if not (approval or "").strip():
        raise VaultRefused(f"{what} records how it was approved")
    return owner


def _approved(conn: sqlite3.Connection, approver: str, approval: str) -> str:
    return owner_approval(conn, approver, approval, "an owner-stated fact")


def _source(conn: sqlite3.Connection, handle: str, scope: Optional[str] = None) -> str:
    """The handle a statement came from: ``owner:<reference>`` (stated to Olo directly, the
    reference not empty) or ``sig:<source>:<external id>`` of a stored signal that no
    counterparty wrote — named by its source and external id together, so a signal of another
    source with the same external id can never stand in for it (F8).  A legacy reference
    (``legacy:sig:``) names no signal and authorises nothing.  A fact scoped to a counterparty
    may not cite a signal verified as only other counterparties' (decision A: one it is a
    participant of, or one with no participant)."""
    from olo.participants import participants_of
    from olo.store import signal_by_handle
    h = (handle or "").strip()
    if not h.startswith(_SOURCE_PREFIXES) or not h.partition(":")[2].strip():
        raise VaultRefused("a source is owner:<reference> or sig:<source>:<signal id>")
    if h.startswith("sig:"):
        row = signal_by_handle(conn, h)
        if row is None:
            raise VaultRefused(f"{h} names no stored signal (a signal is sig:<source>:<id>)")
        payload = json.loads(row[6]) if isinstance(row[6], str) else dict(row[6])
        from olo.canonical import provenance
        if provenance(conn, row[1], row[2], row[3], payload) == COUNTERPARTY_STATED:
            raise VaultRefused("counterparty-authored text cannot be an owner-stated fact")
        theirs = participants_of(conn, row[1], row[2])
        if scope is not None and theirs and scope not in theirs:
            raise VaultRefused("a fact scoped to a counterparty cannot cite another "
                               "counterparty's message")
    return h


def _instant(value: str, what: str) -> str:
    from olo.memory.schema import checked_instant
    if not checked_instant(value):
        raise VaultRefused(f"{what} is an ISO-8601 instant with its offset")
    return value


# ── Owner-stated facts ───────────────────────────────────────────────────────

def _scope(conn: sqlite3.Connection, contact_id: Optional[str]) -> Optional[str]:
    if contact_id is None:
        return None
    if not conn.execute("SELECT 1 FROM contacts WHERE id=?", (contact_id,)).fetchone():
        raise VaultRefused("a fact's scope is a counterparty in the rolodex")
    return contact_id


def state_fact(
    conn: sqlite3.Connection, fact_id: str, statement: str, *, author: str, approver: str,
    approval: str, source_handle: str, stated_at: str, recorded_at: str,
    scope_contact_id: Optional[str] = None, retract: bool = False,
) -> FactVersion:
    """Record a new version of owner fact *fact_id* (created on its first version).  A version
    identical to the current one is not written again.  Raises VaultRefused (or NotOwner) and
    writes nothing when the statement, its approval or its source does not qualify."""
    if not fact_id or not fact_id.replace("-", "").replace("_", "").isalnum() or len(fact_id) > 64:
        raise VaultRefused("a fact id is 1-64 letters, digits, '-' or '_'")
    if not statement or not statement.strip() or len(statement) > MAX_STATEMENT:
        raise VaultRefused(f"a statement is 1-{MAX_STATEMENT} characters, kept verbatim")
    if not (author or "").strip():
        raise VaultRefused("a statement records its author")
    _instant(recorded_at, "recorded_at")
    _approved(conn, approver, approval)
    from olo.memory.schema import write_transaction
    with write_transaction(conn, "state_fact"):
        history = fact_history(conn, fact_id)
        if not history and retract:
            raise VaultRefused("only a stated fact can be retracted")
        if retract and history:
            # A retraction belongs where the fact is: a scoped fact's retraction stays in that
            # counterparty's history (and timeline), never another's, and never becomes a
            # business-wide version (D1).
            held = history[-1].scope_contact_id
            if scope_contact_id is not None and scope_contact_id != held:
                raise VaultRefused("a retraction is recorded in the scope of the fact it "
                                   "retracts")
            scope_contact_id = held
        scope = _scope(conn, scope_contact_id)
        fields = (statement, "retracted" if retract else "stated", scope,
                  author.strip(), _identity(approver), approval.strip(),
                  _source(conn, source_handle, scope), _instant(stated_at, "stated_at"))
        if history and (history[-1].statement, history[-1].status,
                        history[-1].scope_contact_id, history[-1].author, history[-1].approver,
                        history[-1].approval, history[-1].source_handle,
                        history[-1].stated_at) == fields:
            return history[-1]
        version = len(history) + 1
        if version == 1:
            conn.execute("INSERT INTO owner_facts (id, created_at) VALUES (?,?)",
                         (fact_id, recorded_at))
        conn.execute(
            "INSERT INTO owner_fact_versions (fact_id, version, statement, status,"
            " scope_contact_id, author, approver, approval, source_handle, stated_at,"
            " recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (fact_id, version, *fields, recorded_at))
    return fact_history(conn, fact_id)[-1]


def source_resolvable(handle: str) -> bool:
    """A fact's stored source still names its origin: ``owner:<reference>`` or a canonical
    signal handle.  A legacy reference (``legacy:sig:``) authorises no fact (F8)."""
    from olo.signals import parse_signal_handle
    h = handle or ""
    return (h.startswith("owner:") and bool(h[6:].strip())) or parse_signal_handle(h) is not None


def _fact(row) -> FactVersion:
    return FactVersion(*row)


_FACT_COLUMNS = ("fact_id, version, statement, status, scope_contact_id, author, approver,"
                 " approval, source_handle, stated_at, recorded_at")


def fact_history(conn: sqlite3.Connection, fact_id: str) -> list[FactVersion]:
    return [_fact(tuple(r)) for r in conn.execute(
        f"SELECT {_FACT_COLUMNS} FROM owner_fact_versions WHERE fact_id=? ORDER BY version",
        (fact_id,))]


def current_facts(conn: sqlite3.Connection) -> list[FactVersion]:
    """Every fact's latest version, stated or retracted, by fact id."""
    return [_fact(tuple(r)) for r in conn.execute(
        f"SELECT {_FACT_COLUMNS} FROM owner_fact_versions v WHERE version ="
        " (SELECT MAX(version) FROM owner_fact_versions WHERE fact_id = v.fact_id)"
        " ORDER BY fact_id")]


# ── The business profile and business-local time ─────────────────────────────

def _zone(name: str) -> str:
    try:
        ZoneInfo(name if isinstance(name, str) and name else "?")
    except (ZoneInfoNotFoundError, ValueError):
        raise VaultRefused(f"{name!r} is not an IANA time zone") from None
    return name


def state_profile(
    conn: sqlite3.Connection, *, name: str, time_zone: str, author: str, approver: str,
    approval: str, source_handle: str, stated_at: str, recorded_at: str,
) -> Profile:
    if not (name or "").strip() or len(name) > 200:
        raise VaultRefused("a business name is 1-200 characters")
    if not (author or "").strip():
        raise VaultRefused("a statement records its author")
    _instant(recorded_at, "recorded_at")
    _approved(conn, approver, approval)
    fields = (name, _zone(time_zone), author.strip(), _identity(approver), approval.strip(),
              _source(conn, source_handle), _instant(stated_at, "stated_at"))
    from olo.memory.schema import write_transaction
    with write_transaction(conn, "state_profile"):
        current = current_profile(conn)
        if current and (current.name, current.time_zone, current.author, current.approver,
                        current.approval, current.source_handle, current.stated_at) == fields:
            return current
        conn.execute(
            "INSERT INTO business_profile_versions (version, name, time_zone, author, approver,"
            " approval, source_handle, stated_at, recorded_at) VALUES (?,?,?,?,?,?,?,?,?)",
            ((current.version if current else 0) + 1, *fields, recorded_at))
    return current_profile(conn)


def current_profile(conn: sqlite3.Connection) -> Optional[Profile]:
    row = conn.execute(
        "SELECT version, name, time_zone, author, approver, approval, source_handle, stated_at"
        " FROM business_profile_versions ORDER BY version DESC LIMIT 1").fetchone()
    return Profile(*tuple(row)) if row else None


def business_local_time(conn: sqlite3.Connection, instant: datetime) -> Optional[dict]:
    """*instant* in the business's own time zone, rendered by code; None with no profile."""
    profile = current_profile(conn)
    if profile is None:
        return None
    if instant.utcoffset() is None:
        raise ValueError("an instant needs its offset")
    local = instant.astimezone(ZoneInfo(profile.time_zone))
    return {"time_zone": profile.time_zone, "iso": local.isoformat(),
            "date": local.date().isoformat(), "weekday": local.strftime("%A"),
            "time": local.strftime("%H:%M"), "utc_offset": local.strftime("%z")}


# ── Enforced configuration: the executor's own file and parser ───────────────

def enforced_configuration(path: Path):
    """The executor's configuration at *path*, parsed by the executor's own parser
    (``olo.executor.config.Config.load``).  Raises OSError when the file cannot be read and
    ValueError when the executor would refuse it; nothing is ever copied into olo.db."""
    from olo.executor.config import Config
    return Config.load(Path(path))


def time_zone_conflict(conn: sqlite3.Connection, config) -> Optional[str]:
    """A description of a profile time zone that differs from the one the executor enforces,
    or None (no profile, no scheduling rules, or the same zone)."""
    profile = current_profile(conn)
    rules = getattr(config, "scheduling", None)
    if profile is None or rules is None or profile.time_zone == rules.time_zone:
        return None
    return (f"the business profile states {profile.time_zone} but the executor enforces "
            f"{rules.time_zone}")
