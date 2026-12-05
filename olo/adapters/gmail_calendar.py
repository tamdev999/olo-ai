"""Olo — calendar invitations in Gmail messages: their parts and iCalendar UIDs.

A Google Calendar invitation (or its update or cancellation) carries the event
as a ``text/calendar`` part and the same calendar as an ``invite.ics``
(``application/ics``) attachment.  The event's ``UID`` is its iCalendar
identity, Google Calendar's ``iCalUID``: the one authoritative link between an
email and a calendar event (olo.commitments.apply_invitation_aware).

Gmail returns a part's bytes inline (``body.data``) or only as an
``attachmentId``.  Google Calendar's own invitations name both calendar parts
``invite.ics`` and return them by ``attachmentId`` alone (live Google,
2026-11-30), and the canonical message document never keeps inline bytes of a
part with a filename (olo.adapters.gmail_full), so the UID needs the part
itself.  ``calendar_signal`` reads it, narrowly:

* only the message's own calendar parts (``text/calendar``,
  ``application/ics`` or a ``*.ics`` filename, inside multipart containers;
  never inside an attached ``message/rfc822``); no other attachment is read;
* nothing, when a calendar part the message document keeps inline (text
  without a filename) already holds an event;
* at most ``MAX_PARTS`` calendar parts, ``text/calendar`` before ``.ics``,
  at most ``MAX_FETCHES`` attachment
  requests (``users.messages.attachments.get``, gmail.readonly: no new scope),
  and the first valid calendar holding an event ends the search (Google's
  ``.ics`` repeats it);
* a part declared larger than ``MAX_PART_BYTES`` is never requested, and
  returned bytes over it are discarded;
* a 404 or other refusal (4xx), and bytes that are not base64 or not
  iCalendar, become that part's recorded status: the email's own signals are
  untouched.  Rate limits, a missing scope, server and network errors
  propagate, so the batch fails and its checkpoint never passes the message.

What it read is one ``email.calendar`` signal per message (``ics:<message
id>``): each calendar part's provenance (part id, type, filename, declared
size, status, sha256, the meeting UIDs it names) in ``calendar_parts``, and
each valid calendar's exact bytes as an immutable blob.  It is evidence for
the email's UID, not a document: no commitment, extraction or projection
reads it, and the email's ``email.content`` signal and message document stay
byte-identical.  olo.signal_content adds its UIDs to the email's
(``PreparedSignal.ical_uids``, origins in ``ical_sources``).

Only a single meeting's UID links (``meeting_uids``): a series and all its
occurrences share one UID (olo.calendar_commitments), so a VEVENT carrying
RRULE, RDATE or RECURRENCE-ID names a series and links nothing.

Messages stored before this existed are read again only on purpose:
``replay`` (``hermes olo replay-invitations``) takes the source lease, fetches
each stored invitation again, verifies it is the stored message, and ingests
its ``email.calendar`` signal through the same path, as its own recorded run.

No side effects at import time.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Optional

from olo.signals import ContentBlob, NormalizedSignal

__all__ = [
    "CALENDAR_KIND",
    "MAX_FETCHES",
    "MAX_PARTS",
    "MAX_PART_BYTES",
    "CalendarEvent",
    "ReplayReport",
    "calendar_parts",
    "calendar_signal",
    "meeting_uids",
    "parse_calendar",
    "replay",
]

CALENDAR_KIND = "email.calendar"
CALENDAR_MEDIA_TYPE = "text/calendar"
MAX_FETCHES = 2                 # attachment requests per message
MAX_PART_BYTES = 256 * 1024     # Google's invitations are about 1 KiB
MAX_PARTS = 8                   # calendar parts considered per message
MAX_UIDS = 20                   # UIDs recorded per part (the bytes keep them all)
_MAX_UID_CHARS = 1024

_CALENDAR_TYPES = ("text/calendar", "application/ics")
_FOLD_RE = re.compile(r"\r?\n[ \t]")
_EVENT = ["VCALENDAR", "VEVENT"]
_RECURRENCE = frozenset({"RRULE", "RDATE", "RECURRENCE-ID"})


# ── iCalendar ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CalendarEvent:
    uid: str
    recurring: bool     # RRULE / RDATE (a series) or RECURRENCE-ID (an occurrence)


def parse_calendar(raw: bytes) -> Optional[tuple[CalendarEvent, ...]]:
    """The UID-bearing VEVENTs of iCalendar bytes; None when they are not iCalendar.

    Valid means: unfolded (RFC 5545 §3.1), the first line ``BEGIN:VCALENDAR``,
    every line a ``name:value`` property, and every BEGIN closed by its END.
    Only a VEVENT's own UID counts (a nested VALARM's does not).
    """
    text = raw.decode("utf-8", errors="replace").lstrip("﻿")
    lines = [line for line in _FOLD_RE.sub("", text).splitlines() if line.strip()]
    if not lines or lines[0].strip().upper() != "BEGIN:VCALENDAR":
        return None
    stack: list[str] = []
    events: list[CalendarEvent] = []
    uid, recurring = "", False
    for line in lines:
        name, sep, value = line.partition(":")
        if not sep:
            return None
        prop, value = name.split(";", 1)[0].strip().upper(), value.strip()
        if prop == "BEGIN":
            stack.append(value.upper())
            uid, recurring = ("", False) if stack == _EVENT else (uid, recurring)
        elif prop == "END":
            if not stack or stack[-1] != value.upper():
                return None
            if stack == _EVENT and uid:
                events.append(CalendarEvent(uid, recurring))
            stack.pop()
            if not stack:
                break
        elif stack == _EVENT:
            if prop == "UID":
                uid = value
            elif prop in _RECURRENCE:
                recurring = True
    return None if stack else tuple(events)


def meeting_uids(events: tuple[CalendarEvent, ...]) -> tuple[str, ...]:
    """The UIDs that identify one meeting each (recurring ones name a series)."""
    return tuple(sorted({e.uid for e in events
                         if not e.recurring and len(e.uid) <= _MAX_UID_CHARS}))


# ── MIME parts ────────────────────────────────────────────────────────────────

def _is_calendar(part: Mapping) -> bool:
    mime = (part.get("mimeType") or "").lower()
    return mime in _CALENDAR_TYPES or (part.get("filename") or "").lower().endswith(".ics")


def calendar_parts(payload: Mapping) -> list[Mapping]:
    """The message's own calendar parts, in document order (attached messages excluded)."""
    found: list[Mapping] = []

    def walk(part: Mapping) -> None:
        if (part.get("mimeType") or "").lower().startswith("multipart/"):
            for child in part.get("parts") or []:
                if isinstance(child, Mapping):
                    walk(child)
        elif _is_calendar(part):
            found.append(part)

    walk(payload)
    return found


def _decode(data: str) -> Optional[bytes]:
    try:
        return base64.b64decode(data + "=" * (-len(data) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None


def _kept_inline(part: Mapping) -> bool:
    """True when the message document keeps the part's bytes (gmail_full._strip_body_data)."""
    return ((part.get("mimeType") or "").lower().startswith("text/")
            and not part.get("filename") and bool((part.get("body") or {}).get("data")))


def _inline_events(part: Mapping) -> tuple[CalendarEvent, ...]:
    raw = _decode((part.get("body") or {}).get("data") or "")
    return (parse_calendar(raw) or ()) if raw is not None else ()


# ── Fetch ─────────────────────────────────────────────────────────────────────

def _fetch(client, message_id: str, attachment_id: str) -> tuple[str, Optional[bytes]]:
    """(status, bytes) of one attachment; refusals are statuses, other errors raise."""
    from olo.google.http import GoogleRequestRefused
    try:
        result = client.get_attachment(message_id, attachment_id)
    except GoogleRequestRefused as exc:
        return f"refused ({exc.status})", None
    data = (result or {}).get("data")
    if not isinstance(data, str):
        return "unavailable", None
    if len(data) > (MAX_PART_BYTES * 4) // 3 + 4:
        return "oversized", None
    raw = _decode(data)
    if raw is None:
        return "invalid", None
    return ("oversized", None) if len(raw) > MAX_PART_BYTES else ("fetched", raw)


def _occurred_at(raw_msg: Mapping) -> datetime:
    try:
        return datetime.fromtimestamp(int(raw_msg.get("internalDate", "0")) / 1000.0, tz=UTC)
    except (ValueError, TypeError):
        return datetime.now(UTC)


def calendar_signal(source: str, client, raw_msg: Mapping) -> Optional[NormalizedSignal]:
    """The ``email.calendar`` signal of a ``format=full`` message, or None.

    None when the message has no calendar part the message document lacks
    (no calendar at all, or an inline one already holding an event).
    """
    parts = calendar_parts(raw_msg.get("payload") or {})
    if any(_kept_inline(p) and _inline_events(p) for p in parts):
        return None
    wanted = sorted((p for p in parts if not _kept_inline(p)),
                    key=lambda p: (p.get("mimeType") or "").lower() != "text/calendar")
    if not wanted:
        return None
    beyond, wanted = len(wanted) - MAX_PARTS, wanted[:MAX_PARTS]
    msg_id = str(raw_msg.get("id", ""))
    records: list[dict] = []
    blobs: dict[str, ContentBlob] = {}
    fetches, found = 0, False
    for part in wanted:
        body = part.get("body") or {}
        rec: dict = {"part_id": str(part.get("partId", "")),
                     "mime_type": (part.get("mimeType") or "").lower(),
                     "filename": (part.get("filename") or "")[:255],
                     "size": int(body.get("size") or 0)}
        raw: Optional[bytes] = None
        if found:
            status = "not_needed"
        elif body.get("data"):
            raw = _decode(body["data"])
            status = "inline" if raw is not None else "invalid"
            if raw is not None and len(raw) > MAX_PART_BYTES:
                raw, status = None, "oversized"
        elif not body.get("attachmentId"):
            status = "no_content"
        elif rec["size"] > MAX_PART_BYTES:
            status = "oversized"
        elif fetches >= MAX_FETCHES:
            status = "not_fetched"
        else:
            fetches += 1
            status, raw = _fetch(client, msg_id, str(body["attachmentId"]))
        if raw is not None:
            events = parse_calendar(raw)
            if events is None:
                status = "invalid"
            else:
                sha = hashlib.sha256(raw).hexdigest()
                blobs[sha] = ContentBlob(sha256=sha, media_type=CALENDAR_MEDIA_TYPE, data=raw)
                rec.update(sha256=sha, bytes=len(raw),
                           uids=list(meeting_uids(events))[:MAX_UIDS])
                found = bool(events)
        rec["status"] = status
        records.append(rec)
    payload = {
        "message_id": msg_id,
        "thread_id": str(raw_msg.get("threadId", "")),
        "calendar_parts": records,
        **({"parts_beyond_limit": beyond} if beyond > 0 else {}),
        "content_refs": [{"sha256": b.sha256, "media_type": b.media_type,
                          "size": len(b.data), "role": "calendar_part"} for b in blobs.values()],
    }
    return NormalizedSignal(source=source, external_id=f"ics:{msg_id}", kind=CALENDAR_KIND,
                            occurred_at=_occurred_at(raw_msg), subject=None, payload=payload,
                            blobs=tuple(blobs.values()))


# ── Replay of stored invitations ──────────────────────────────────────────────

@dataclass
class ReplayReport:
    run_id: str = ""
    candidates: list[str] = field(default_factory=list)    # message ids
    ingested: dict[str, list[str]] = field(default_factory=dict)  # message id -> part statuses
    skipped: dict[str, str] = field(default_factory=dict)   # message id -> reason
    inserted: int = 0
    duplicates: int = 0
    #: (message id, uid) linked to the email's commitment; signals re-queued
    linked: list = field(default_factory=list)
    requeued: list[str] = field(default_factory=list)


def _signature(raw_msg: Mapping) -> list:
    """What must not differ between the stored message and a fresh fetch of it.

    attachmentIds are left out: Gmail issues new ones on every fetch.
    """
    payload = raw_msg.get("payload") or {}
    mid = next((h.get("value") for h in payload.get("headers") or []
                if (h.get("name") or "").lower() == "message-id"), "")
    return [raw_msg.get("id"), raw_msg.get("threadId"), str(raw_msg.get("internalDate")), mid,
            [(p.get("partId"), (p.get("mimeType") or "").lower(), p.get("filename") or "",
              (p.get("body") or {}).get("size")) for p in calendar_parts(payload)]]


def _needs_parts(doc: Mapping) -> bool:
    """A stored message document with calendar parts whose bytes it lacks."""
    parts = calendar_parts(doc.get("payload") or {})
    if any(_kept_inline(p) and _inline_events(p) for p in parts):
        return False
    return any(not _kept_inline(p) for p in parts)


def _candidates(conn: sqlite3.Connection, source: str) -> list[tuple[str, Mapping]]:
    from olo.signal_content import load_content
    from olo.blobs import get_blob_raw
    rows = conn.execute(
        "SELECT s.payload FROM signals s WHERE s.source=? AND s.kind='email.content'"
        "   AND NOT EXISTS (SELECT 1 FROM signals c WHERE c.source=s.source"
        "     AND c.external_id = 'ics:' || json_extract(s.payload, '$.message_id'))"
        " ORDER BY s.id", (source,)).fetchall()
    out = []
    for row in rows:
        payload = json.loads(row[0])
        loaded = load_content(payload, lambda sha: get_blob_raw(source, sha, conn))
        if loaded.status == "ok":
            doc = json.loads(loaded.raw.decode("utf-8"))
            if _needs_parts(doc):
                out.append((str(payload.get("message_id")), doc))
    return out


def replay(conn: sqlite3.Connection, source: str, client, *, owner: str,
           clock: Callable[[], datetime], max_messages: int, dry_run: bool = False
           ) -> ReplayReport:
    """Fetch the calendar parts of stored invitations that lack them (see module doc).

    Holds the source lease for its own ingest run; the checkpoint never moves.
    A message that is gone (404) or no longer matches the stored one (id,
    thread, date, Message-ID, its calendar parts' ids, types, names and
    sizes) is skipped with the reason, never stored.  ``dry_run`` lists the
    candidates from olo.db alone, without any Google request.
    """
    from olo.store import (acquire_run, ensure_signal_resolution, finish_run,
                           get_checkpoint, ingest_batch)
    from olo.signals import format_utc

    report = ReplayReport()
    found = _candidates(conn, source)[:max_messages]
    report.candidates = [mid for mid, _ in found]
    if dry_run:
        return report
    if not found:
        _link(conn, source, clock, report)       # recovery of an interrupted replay
        return report
    report.run_id = acquire_run(source, owner, conn, clock)
    status, error = "failed", None
    try:
        signals: list[NormalizedSignal] = []
        for mid, doc in found:
            fresh = client.get_message_full(mid)
            if not fresh:
                report.skipped[mid] = "gone from the mailbox"
                continue
            if _signature(fresh) != _signature(doc):
                report.skipped[mid] = "no longer the stored message"
                continue
            sig = calendar_signal(source, client, fresh)
            if sig is None:
                report.skipped[mid] = "no calendar part to read"
                continue
            signals.append(sig)
            report.ingested[mid] = [p["status"] for p in sig.payload["calendar_parts"]]
        if signals:
            detail = {"messages": sorted(report.ingested), "skipped": report.skipped}
            report.inserted, report.duplicates, _ = ingest_batch(
                source, report.run_id, tuple(signals), None, get_checkpoint(source, conn),
                conn, clock, pending_audit_events=({"actor": f"replay:{source}",
                                                    "action": "gmail.calendar_replay",
                                                    "detail": detail},))
            conn.execute("BEGIN IMMEDIATE")
            ensure_signal_resolution(conn, signals, source, format_utc(clock()))
            conn.execute("COMMIT")
        status = "succeeded"
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"[:500]
        raise
    finally:
        finish_run(source, report.run_id, status, conn, clock, error=error)
    _link(conn, source, clock, report)
    return report


def _link(conn: sqlite3.Connection, source: str, clock: Callable[[], datetime],
          report: ReplayReport) -> None:
    """Settle or re-queue what the stored calendar parts make linkable
    (olo.requeue.link_replayed_invitations)."""
    from olo.requeue import link_replayed_invitations
    from olo.signals import format_utc
    done = link_replayed_invitations(conn, source, format_utc(clock()))
    report.linked, report.requeued = done["linked"], done["requeued"]
