"""olo/series_state.py — a recurring agreement's occurrences, read from olo.db.

The ledger holds one commitment per accepted series (olo.calendar_commitments)
and one per occurrence Google materialised as its own event; it never holds
a version per ordinary occurrence.  This module computes, at read time and
for a bounded window, which occurrences of one series are in force.  It
writes nothing and is the only place series occurrences are expanded.

Sources, all of them this customer's, in this order of authority:

  1. The occurrence's own ledger commitment (alias
     ``series:<series key>@<original start>``): its ledger status decides —
     scheduled at its slot (possibly moved), ``reschedule_pending`` /
     ``reacceptance_pending`` (no slot in force; the original slot is history
     and the calendar's new slot is the customer's request), or cancelled.
  2. A Google revision of the occurrence the ledger has not applied: a
     cancelled occurrence is cancelled whatever its attendee response says
     (live probe: accepting the series flipped a cancelled occurrence's
     response to accepted); any other is ``unsettled`` — never in force.
  3. The series rule: while the series commitment is scheduled, every slot
     the rule of the version in force produces is in force.  A rule shortened
     later produces fewer slots, so a removed date never comes back.

The rule is read from the event resource the series' version in force cites
(its ``sig:<signal>`` notes), never from a newer revision the ledger did not
accept.  A rule olo.recurrence cannot expand is reported as such
(``coverage``), with no occurrence guessed.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Optional

__all__ = [
    "CANCELLED",
    "DEFAULT_HORIZON_DAYS",
    "IN_FORCE",
    "MAX_HORIZON_DAYS",
    "PENDING",
    "UNSETTLED",
    "occurrence_links",
    "series_commitments",
    "series_view",
]

DEFAULT_HORIZON_DAYS = 14
MAX_HORIZON_DAYS = 90

IN_FORCE = "in_force"        # the business's commitment at this slot
PENDING = "pending"          # changed by the customer, not accepted: no slot in force
CANCELLED = "cancelled"      # cancelled, or declined by the business
UNSETTLED = "unsettled"      # Google changed it and the ledger has not applied it


def series_commitments(conn: sqlite3.Connection) -> set[str]:
    """Commitments that are recurring series (alias basis recurring_series)."""
    from olo.calendar_commitments import SERIES_BASIS
    return {r[0] for r in conn.execute(
        "SELECT commitment_id FROM commitment_aliases WHERE basis=?", (SERIES_BASIS,))}


def occurrence_links(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    """Occurrence commitment -> (series key, original start as Google gave it)."""
    from olo.calendar_commitments import OCCURRENCE_BASIS
    out: dict[str, tuple[str, str]] = {}
    for alias, cid in conn.execute(
            "SELECT alias, commitment_id FROM commitment_aliases WHERE basis=?", (OCCURRENCE_BASIS,)):
        key, _, original = alias[len("series:"):].rpartition("@")
        out[cid] = (key, original)
    return out


def _slot_key(raw: Optional[str]) -> Optional[str]:
    """One original slot, comparable across offsets: its UTC instant, or the date."""
    from olo.recurrence import occurrence_instant
    if not raw:
        return None
    instant = occurrence_instant(raw)
    return instant.isoformat() if instant else raw[:10]


def _event_ids(key: str) -> tuple[str, str]:
    """(calendar id, event id) of a provider key ``gcal:<calendar>:<event>``."""
    from olo.ledger import PROVIDER_KEY_PREFIX
    calendar_id, _, event_id = key[len(PROVIDER_KEY_PREFIX):].rpartition(":")
    return calendar_id, event_id


def _organiser(doc: dict) -> str:
    organizer = doc.get("organizer") if isinstance(doc.get("organizer"), dict) else {}
    if organizer.get("self"):
        return "business"
    return "customer" if organizer.get("email") else "unknown"


def _own_commitments(conn: sqlite3.Connection, key: str, contact_id: str) -> dict[str, tuple[str, str]]:
    """slot key -> (occurrence commitment, original start) for this customer."""
    from olo.calendar_commitments import OCCURRENCE_BASIS
    out: dict[str, tuple[str, str]] = {}
    prefix = f"series:{key}@"
    for alias, cid in conn.execute(
            "SELECT a.alias, a.commitment_id FROM commitment_aliases a"
            " JOIN commitments c ON c.id = a.commitment_id"
            " WHERE a.basis=? AND c.contact_id=? AND substr(a.alias, 1, ?)=?",
            (OCCURRENCE_BASIS, contact_id, len(prefix), prefix)):
        original = alias[len(prefix):]
        slot = _slot_key(original)
        if slot:
            out[slot] = (cid, original)
    return out


def _revisions(conn: sqlite3.Connection, key: str, contact_id: str) -> dict[str, dict]:
    """slot key -> the latest Google revision of that occurrence (payload)."""
    from olo.calendar_commitments import CALENDAR_EVENT_KINDS
    from olo.ledger import utc_instant
    calendar_id, event_id = _event_ids(key)
    marks = ",".join("?" * len(CALENDAR_EVENT_KINDS))
    latest: dict[str, dict] = {}
    for (raw,) in conn.execute(
            "SELECT s.payload FROM signals s JOIN signal_resolution sr"
            "  ON sr.signal_id = s.external_id AND sr.source = s.source"
            f" WHERE sr.contact_id=? AND s.kind IN ({marks})"
            "   AND json_extract(s.payload, '$.recurring_event_id')=?"
            "   AND json_extract(s.payload, '$.calendar_id')=? ORDER BY s.id",
            (contact_id, *sorted(CALENDAR_EVENT_KINDS), event_id, calendar_id)):
        p = json.loads(raw) if isinstance(raw, str) else (raw or {})
        slot = _slot_key(p.get("original_start"))
        if slot is None:
            continue
        held = latest.get(slot)
        mine, theirs = utc_instant(p.get("updated")), utc_instant((held or {}).get("updated"))
        if held is None or (mine is not None and (theirs is None or mine >= theirs)):
            latest[slot] = p
    return latest


def _from_commitment(conn: sqlite3.Connection, cid: str) -> dict:
    from olo.ledger import STATUS_SCHEDULED, WITHDRAWN_STATUSES, get_current_state
    st = get_current_state(conn, cid) or {}
    entry = {"commitment_id": cid, "via": "occurrence"}
    if st.get("status") == STATUS_SCHEDULED:
        return {**entry, "status": IN_FORCE, "date": st.get("scheduled_date"),
                "start": st.get("scheduled_start"), "version": st.get("version")}
    if st.get("status") in WITHDRAWN_STATUSES:
        return {**entry, "status": PENDING, "ledger_status": st["status"], "date": None,
                "start": None, "version": st.get("version"),
                "previous_slot": {"date": st.get("withdrawn_date"),
                                  "start": st.get("withdrawn_start"), "in_force": False},
                "request": {"date": st.get("revision_date"), "start": st.get("revision_start"),
                            "by": "customer", "via": "calendar", "confirmed": False}}
    return {**entry, "status": CANCELLED, "date": None, "start": None,
            "by": st.get("actor_role"), "version": st.get("version")}


def _from_revision(p: dict) -> dict:
    me = next((a for a in p.get("attendees") or [] if isinstance(a, dict) and a.get("self")), {})
    if p.get("status") == "cancelled":
        return {"status": CANCELLED, "date": None, "start": None, "via": "calendar",
                "note": "cancelled in Google Calendar (its attendee response is not read)"}
    if not p.get("organizer_self") and me.get("response_status") == "declined":
        return {"status": CANCELLED, "date": None, "start": None, "via": "calendar",
                "by": "business", "note": "declined by the business"}
    return {"status": UNSETTLED, "date": None, "start": None, "via": "calendar",
            "calendar_slot": p.get("start") or None,
            "note": "Google holds a changed revision of this occurrence that the ledger has "
                    "not applied; it is not in force until the ledger decides it"}


def _in_window(entry: dict, slot: str, lo: datetime, hi: datetime) -> bool:
    from olo.recurrence import occurrence_instant

    def inside(raw: Optional[str]) -> bool:
        if not raw:
            return False
        instant = occurrence_instant(raw)
        if instant is not None:
            return lo <= instant < hi
        return lo.date().isoformat() <= raw[:10] < hi.date().isoformat()
    request = (entry.get("request") or {})
    return inside(slot) or inside(entry.get("start") or entry.get("date")) or inside(
        request.get("start") or request.get("date"))


def _coverage(state: dict, rule, truncated: bool) -> tuple[str, str]:
    from olo.ledger import STATUS_CANCELLED, STATUS_SCHEDULED
    if state.get("status") == STATUS_CANCELLED:
        return "not_in_force", "the series is cancelled: none of its occurrences is in force"
    if state.get("status") != STATUS_SCHEDULED:
        return "not_in_force", ("the customer changed the series and the business has not "
                                "accepted the change: none of its occurrences is in force")
    if rule is None:
        return "unknown_rule", ("the accepted revision of the series cannot be read: its "
                                "occurrences cannot be determined")
    if rule.error:
        return "unsupported_rule", f"{rule.error}: its occurrences cannot be determined"
    if truncated:
        return "truncated", "more occurrences fall in the window than are listed"
    return "complete", ""


def series_view(conn: sqlite3.Connection, cid: str, state: dict, contact_id: str,
                now: datetime, days: int) -> dict:
    """The series commitment *cid* (ledger *state*) and its occurrences in
    ``[now, now + days)`` (see the module docstring)."""
    from olo.calendar_commitments import acceptance_in_force, version_document
    from olo.ledger import STATUS_SCHEDULED, get_all_versions
    from olo.recurrence import read_series, window
    lo, hi = window(now, days)
    key = state.get("business_key") or ""
    doc = version_document(conn, state.get("notes") or "")
    rule = read_series(doc) if doc is not None else None
    usable = rule is not None and not rule.error
    in_force = state.get("status") == STATUS_SCHEDULED
    expanded, truncated = rule.between(lo, hi) if usable and in_force else ([], False)
    coverage, note = _coverage(state, rule, truncated)
    accepted = acceptance_in_force(get_all_versions(conn, cid))

    own = _own_commitments(conn, key, contact_id)
    revisions = _revisions(conn, key, contact_id) if in_force else {}
    by_rule = {_slot_key(o.start or o.date): o for o in expanded}
    entries = []
    for slot in sorted(set(by_rule) | set(own) | set(revisions)):
        # The rule's own form of the slot when it has one (offsets differ
        # between Google's originalStartTime and the expansion).
        original = (by_rule[slot].start or by_rule[slot].date if slot in by_rule else
                    own[slot][1] if slot in own else revisions[slot].get("original_start"))
        in_rule = slot in by_rule or (usable and rule.includes(original))
        if slot in own:
            entry = _from_commitment(conn, own[slot][0])
            if usable and not in_rule:
                entry["note"] = ("outside the series' current rule (the series was edited); "
                                 "this occurrence's own calendar record decides it")
        elif slot in revisions and in_rule:
            entry = _from_revision(revisions[slot])
        elif slot in by_rule:
            o = by_rule[slot]
            entry = {"status": IN_FORCE, "date": o.date, "start": o.start, "via": "series"}
        else:
            continue          # a revision of a date the current rule no longer has
        entry = {"original_start": original, "original_date": (original or "")[:10],
                 "in_force": entry["status"] == IN_FORCE, **entry}
        if _in_window(entry, original, lo, hi):
            entries.append(entry)

    first = rule.first if rule is not None else None
    last = rule.last() if usable else None
    return {
        "series_id": _event_ids(key)[1],
        "key": key,
        "organiser": _organiser(doc or {}),
        "rule": list(rule.lines) if rule is not None else [],
        "time_zone": rule.time_zone if rule is not None else "",
        "first_start": (first.start or first.date) if first else None,
        "last_start": (last.start or last.date) if last else None,
        "ends": rule.ends() if rule is not None else {},
        "acceptance": {"in_force": in_force, "status": state.get("status"),
                       "version": state.get("version"),
                       "accepted_at": accepted["occurred_at"] if accepted else None,
                       "evidence": state.get("source_doc_id")},
        "window": {"from": lo.isoformat(), "to": hi.isoformat(), "days": days},
        "coverage": coverage,
        **({"coverage_note": note} if note else {}),
        "occurrences": entries,
    }
