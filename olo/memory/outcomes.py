"""Outcome records: what happened to a proposed action and how the owner decided (§5).

Every outcome is kept twice, in two forms, because the two banks are recalled in different
places:

* **Counterparty form** (``counterparty_text``): the full record with identity — what was
  proposed, the decision, the owner's reason in the owner's words (owner provenance, about this
  one case), what followed.  Recalled in that counterparty's runs only.
* **Business form** (``business_statement``): a de-identified statement rendered by code from a
  fixed vocabulary and the action's declared outcome facets.  No model writes it and no
  free text reaches it — not the proposal, not the owner's reason, not a date or a name.  A
  facet value outside the vocabulary is refused, so the statement can say nothing the
  vocabulary does not.

The business form's document is ``bizoutcome:<business_ref>``: a random identifier stored with
the record (olo.memory.schema), never derived from the outcome.  ``business_outcome`` opens it
to the statement alone; only ``resolve_business_outcome`` (worker and operator tooling) maps it
back to the record and its source.  The identifier is not part of ``Outcome``, so it never
reaches counterparty memory or a timeline.

An outcome's source is a handle the exact path opens (``olo.memory.timeline.read_handle``): a
stored signal or a provider-record version, of this outcome's counterparty.

A counterparty correction is never its text: it is the structural flag
``amended_after_counterparty`` (an executed action on a record followed, in the same work item
and after a counterparty signal, by another executed action on that record), rendered as a
fixed sentence.

X1 builds the record, its validation and both renderings.  Its writer (the executor's verified
outcome, X4) does not exist yet, so production holds no outcomes; tests write them through
``record_outcome``.  The vocabulary below is data, not capability logic: from X3 each action's
declaration supplies its own entry.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

__all__ = ["ACTIONS", "BUSINESS_PREFIX", "DECISIONS", "FACETS", "Outcome", "OutcomeRefused",
           "business_outcome", "business_refs", "business_statement", "counterparty_text",
           "outcomes_of", "record_outcome", "resolve_business_outcome"]

#: The business bank's outcome documents: ``bizoutcome:<business_ref>``.
BUSINESS_PREFIX = "bizoutcome:"

#: Facet name -> the values it may take, each with its phrase (``local_time`` is a 24-hour
#: HH:MM clock time, rendered by code).
FACETS: dict[str, dict[str, str]] = {
    "day_kind": {"weekday": "weekday", "weekend": "weekend"},
    "day_part": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "notice": {"same_day": "with same-day notice", "next_day": "with next-day notice",
               "within_week": "with less than a week's notice",
               "later": "with a week's notice or more"},
    "message_role": {"answer": "answering a question", "follow_up": "following up",
                     "clarification": "asking for clarification"},
}
_LOCAL_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")   # technical: HH:MM

#: Action type -> its phrase and a template over its facets (every placeholder is required).
ACTIONS: dict[str, dict[str, str]] = {
    "calendar.move": {"phrase": "A proposed calendar move",
                      "template": " to a {day_kind} {local_time} slot {notice}"},
    "message.reply": {"phrase": "A proposed reply", "template": " {message_role}"},
}
DECISIONS: dict[str, str] = {
    "approved": "was approved by the owner",
    "approved_after_edit": "was approved by the owner after an edit",
    "rejected": "was rejected by the owner",
    "expired": "expired without a decision from the owner",
}
RESULTS: dict[str, str] = {
    "verified": " It was executed and verified.",
    "executed": " It was executed.",
    "not_executed": "",
    "failed": " Its execution failed.",
}
_AMENDED = " It was amended after the counterparty responded."
#: Part of every business-bank outcome document's fingerprint.
RENDER_VERSION = "1"
#: The longest proposal and owner's reason kept; a longer one is refused, never truncated (D1).
MAX_PROPOSAL = 4000
MAX_REASON = 4000


class OutcomeRefused(ValueError):
    """An outcome record was refused; nothing was written."""


@dataclass(frozen=True)
class Outcome:
    id: str
    contact_id: str
    action_type: str
    facets: dict
    proposal: str
    decision: str
    owner_reason: str
    result: str
    amended_after_counterparty: bool
    source_handle: str
    decided_at: str
    recorded_at: str


def _placeholders(template: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", template))     # technical: format placeholders


def _validate_facets(action_type: str, facets: dict) -> dict:
    if action_type not in ACTIONS:
        raise OutcomeRefused(f"unknown action type {action_type!r}")
    wanted = _placeholders(ACTIONS[action_type]["template"])
    if not isinstance(facets, dict) or set(facets) != wanted:
        raise OutcomeRefused(f"{action_type} declares the facets {sorted(wanted)}")
    for name, value in facets.items():
        ok = (_LOCAL_TIME.fullmatch(value) if name == "local_time" and isinstance(value, str)
              else value in FACETS.get(name, {}))
        if not ok:
            raise OutcomeRefused(f"facet {name!r} has no value {value!r} in the vocabulary")
    return dict(sorted(facets.items()))


def _instant(value: str) -> str:
    try:
        ok = datetime.fromisoformat(value).utcoffset() is not None
    except (TypeError, ValueError):
        ok = False
    if not ok:
        raise OutcomeRefused("decided_at is an ISO-8601 instant with its offset")
    return value


def record_outcome(
    conn: sqlite3.Connection, outcome_id: str, *, contact_id: str, action_type: str,
    facets: dict, proposal: str, decision: str, result: str, source_handle: str,
    decided_at: str, recorded_at: str, owner_reason: str = "",
    amended_after_counterparty: bool = False,
) -> Outcome:
    """Record an outcome once (a repeat with the same id is refused unless identical)."""
    if not outcome_id or len(outcome_id) > 64 or not outcome_id.replace(
            "-", "").replace("_", "").isalnum():
        raise OutcomeRefused("an outcome id is 1-64 letters, digits, '-' or '_'")
    if not conn.execute("SELECT 1 FROM contacts WHERE id=?", (contact_id,)).fetchone():
        raise OutcomeRefused("an outcome's counterparty is in the rolodex")
    clean = _validate_facets(action_type, facets)
    if decision not in DECISIONS:
        raise OutcomeRefused(f"decision is one of {', '.join(DECISIONS)}")
    if result not in RESULTS:
        raise OutcomeRefused(f"result is one of {', '.join(RESULTS)}")
    if not (proposal or "").strip() or len(proposal) > MAX_PROPOSAL:
        raise OutcomeRefused(f"an outcome records what was proposed (1-{MAX_PROPOSAL} characters)")
    if len(owner_reason or "") > MAX_REASON:
        raise OutcomeRefused(f"the owner's reason is at most {MAX_REASON} characters")
    _source(conn, source_handle, contact_id)
    from olo.memory.schema import checked_instant, new_business_ref, write_transaction
    if not checked_instant(recorded_at):
        raise OutcomeRefused("recorded_at is an ISO-8601 instant with its offset")
    row = (contact_id, action_type, json.dumps(clean, sort_keys=True), proposal, decision,
           owner_reason or "", result, int(bool(amended_after_counterparty)), source_handle,
           _instant(decided_at))
    with write_transaction(conn, "record_outcome"):
        existing = conn.execute(
            "SELECT contact_id, action_type, facets, proposal, decision, owner_reason, result,"
            " amended_after_counterparty, source_handle, decided_at FROM outcome_records"
            " WHERE id=?", (outcome_id,)).fetchone()
        if existing is not None:
            if tuple(existing) != row:
                raise OutcomeRefused(f"outcome {outcome_id} is already recorded differently")
        else:
            conn.execute(
                "INSERT INTO outcome_records (id, contact_id, action_type, facets, proposal,"
                " decision, owner_reason, result, amended_after_counterparty, source_handle,"
                " decided_at, recorded_at, business_ref) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (outcome_id, *row, recorded_at, new_business_ref()))
    return outcomes_of(conn, outcome_id=outcome_id)[0]


def _source(conn: sqlite3.Connection, handle: str, contact_id: str) -> None:
    """Refuse a source the exact path cannot open, or one that is not this counterparty's: a
    signal resolved to them, or a provider-record version they held."""
    from olo.memory.timeline import UnknownHandle, read_handle
    if not (handle or "").startswith(("sig:", "ledger:")) or (handle or "").endswith(":ended"):
        raise OutcomeRefused("an outcome's source is a stored signal or a provider-record version")
    try:
        opened = read_handle(conn, handle)
    except UnknownHandle:
        raise OutcomeRefused(f"no stored record has the handle {handle!r}") from None
    if handle.startswith("sig:"):
        record = opened["record"]
        theirs = conn.execute(
            "SELECT 1 FROM signal_resolution WHERE source=? AND signal_id=?"
            " AND identity_status='resolved' AND contact_id=?",
            (record["source"], record["external_id"], contact_id)).fetchone()
    else:
        theirs = opened["record"].get("contact_id") == contact_id
    if not theirs:
        raise OutcomeRefused("an outcome's source is its counterparty's")


def outcomes_of(conn: sqlite3.Connection, contact_id: Optional[str] = None,
                outcome_id: Optional[str] = None) -> list[Outcome]:
    rows = conn.execute(
        "SELECT id, contact_id, action_type, facets, proposal, decision, owner_reason, result,"
        " amended_after_counterparty, source_handle, decided_at, recorded_at FROM outcome_records"
        " WHERE (? IS NULL OR contact_id=?) AND (? IS NULL OR id=?) ORDER BY decided_at, id",
        (contact_id, contact_id, outcome_id, outcome_id)).fetchall()
    return [Outcome(r[0], r[1], r[2], json.loads(r[3]), r[4], r[5], r[6], r[7], bool(r[8]),
                    r[9], r[10], r[11]) for r in rows]


def business_statement(outcome: Outcome) -> str:
    """The de-identified statement for the business bank, from the vocabulary alone."""
    facets = _validate_facets(outcome.action_type, outcome.facets)
    action = ACTIONS[outcome.action_type]
    words = {name: (value if name == "local_time" else FACETS[name][value])
             for name, value in facets.items()}
    clause = " ".join(action["template"].format(**words).split())
    text = f"{action['phrase']} {clause} {DECISIONS[outcome.decision]}.".replace("  ", " ")
    return text + RESULTS[outcome.result] + (_AMENDED if outcome.amended_after_counterparty else "")


def counterparty_text(outcome: Outcome) -> str:
    """The full record, for that counterparty's memory only."""
    lines = [f"Outcome of a proposed action ({outcome.action_type}) for counterparty "
             f"{outcome.contact_id}, decided {outcome.decided_at}.",
             f"Proposed: {outcome.proposal}",
             f"Decision: {DECISIONS[outcome.decision]}."]
    if outcome.owner_reason:
        lines.append(f"The owner's reason, in the owner's words: {outcome.owner_reason}")
    follow = RESULTS[outcome.result].strip()
    if follow:
        lines.append(follow)
    if outcome.amended_after_counterparty:
        lines.append(_AMENDED.strip())
    lines.append(f"Source: {outcome.source_handle}")
    return "\n".join(lines)


def business_refs(conn: sqlite3.Connection) -> dict[str, str]:
    """Each outcome's business-bank identifier, by outcome id (projection and reconciliation
    read the stored identifier; nothing regenerates it)."""
    return {r[0]: r[1] for r in conn.execute("SELECT id, business_ref FROM outcome_records")}


def business_outcome(conn: sqlite3.Connection, business_ref: str) -> Optional[str]:
    """The de-identified statement a business-bank outcome identifier stands for, or None.
    Nothing else of the record is returned."""
    row = conn.execute("SELECT id FROM outcome_records WHERE business_ref=?",
                       (business_ref,)).fetchone()
    return business_statement(outcomes_of(conn, outcome_id=row[0])[0]) if row else None


def resolve_business_outcome(conn: sqlite3.Connection, business_ref: str) -> Optional[Outcome]:
    """The authoritative outcome (with its counterparty and source) behind a business-bank
    identifier: for the worker and the operator's tooling only, never for an agent."""
    row = conn.execute("SELECT id FROM outcome_records WHERE business_ref=?",
                       (business_ref,)).fetchone()
    return outcomes_of(conn, outcome_id=row[0])[0] if row else None
