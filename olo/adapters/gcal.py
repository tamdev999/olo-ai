"""Olo AI — Google Calendar adapter (read-only, all readable calendars).

§6 (M2): sync algorithm, signal mapping, §5.0 empty-page rule.
B4 (M2b): composite cursor v2, calendarList discovery, per-calendar paging,
  calendar.calendar.added/removed signals, 410 self-heal per calendar,
  v1 cursor migration, lookback_days 0–365.
B4-content (M2b): calendar.event.content signals with full event document blob
  (including description), emitted alongside calendar.event.changed/cancelled.
  Description is in the blob; it is NOT in the metadata payload (§6.3 privacy).

Registered as "gcal"; per-account source = "gcal_<alias>".

Opus audit fixes (M2b):
  - P0-A: no calendar starves.  Live Google acceptance (2026-11-27) showed the
    original one-calendar-per-run round-robin delayed every change by up to
    N runs and collapsed quick edits, so each run now syncs a full cycle over
    every calendar (cursor ``cycle``; see GcalAdapter._fetch_next).
  - P0-B: deleted calendars filtered from full-scan registration.
  - P1-D: deduplicate "primary"/email-id after v1 migration.
  - P1-E: optional calendars= option to restrict which calendars are synced.

No side effects at import time.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timedelta, UTC
from typing import Optional

from olo.adapters import (
    AdapterConfigError,
    FetchBatch,
    MonitorAdapter,
    SourceError,
)
from olo.signals import NormalizedSignal

_MAX_EMPTY_PAGES = 20
# Fix 7: maximum consecutive event pages for a single calendar before it moves
# to the back of the current cycle, so one large paginated sync cannot starve
# the other calendars.
_MAX_CONSECUTIVE_CAL_PAGES = 10
_MAX_SUMMARY = 1024
_MAX_LOCATION = 1024
_MAX_ATTENDEES = 100
_MAX_RECURRENCE = 20
_SIGNAL_SUBJECT_MAX = 256
_MAX_CALENDARS = 50   # calendarList cap; warn if exceeded
# Signal-free steps one fetch() may take through a cycle (each step is one
# request and either finishes a calendar or a calendarList page).  Past it the
# fetch stops and the remaining calendars are reported pending.
_MAX_CYCLE_STEPS = 2 * _MAX_CALENDARS + 8

# Composite cursor schema version
_CURSOR_V2 = 2

# ── I7: alias pattern ─────────────────────────────────────────────────────────
_ALIAS_RE = re.compile(r"^[a-z0-9]{1,16}$")


#: Google's generated, read-only calendars (holidays, contacts' birthdays,
#: week numbers) live under this domain, e.g.
#: ``en.usa#holiday@group.v.calendar.google.com``.  They hold no customer
#: meeting, and their sync tokens expire on use, so every sync of one would be
#: a full re-sync (2026-12-04, EXTRACTION_ACTIVATION.md §7.5).
_SYSTEM_CALENDAR_DOMAIN = "@group.v.calendar.google.com"


# ── Helpers ───────────────────────────────────────────────────────────────────

def _is_system_calendar(cal_id: str) -> bool:
    """A Google-generated calendar, never synced: holidays, birthdays, week numbers."""
    return cal_id.startswith("#") or cal_id.lower().endswith(_SYSTEM_CALENDAR_DOMAIN)


def _rfc3339_to_dt(raw: str) -> datetime:
    """Parse an RFC3339 string to a timezone-aware UTC datetime."""
    s = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = datetime.now(UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _event_external_id(event_id: str, updated: str) -> str:
    """§6.3: sha256(event_id)[:40] + "_" + updated, capped at 256 chars."""
    id_hash = hashlib.sha256(event_id.encode()).hexdigest()[:40]
    ext = f"ev_{id_hash}_{updated}"
    return ext[:256]


def _truncate(s: Optional[str], n: int) -> Optional[str]:
    if s is None:
        return None
    collapsed = re.sub(r"\s+", " ", s).strip()
    return collapsed[:n] if collapsed else None


def _event_to_signal(
    event: dict, source: str, fetch_time: datetime, calendar_id: str
) -> NormalizedSignal:
    """Map a Calendar event dict to a NormalizedSignal with attached content blob.

    §6.3 (M2b): produces one calendar.event.changed or calendar.event.cancelled
    signal with:
      - Metadata payload: event_id, calendar_id, status, summary, location,
        start, end, attendees, recurrence  (description excluded per §6.3)
      - signal.blobs = (ContentBlob,)  — full event document including description
      - payload["content_refs"] = [{sha256, media_type, size, role="event_doc"}]

    One signal per event — no separate calendar.event.content signal is emitted.
    This keeps limit=1 valid and places the blob on the signal it belongs to.
    """
    from olo.adapters.gcal_full import build_event_blob, event_content_ref

    event_id = event.get("id", "")
    status = event.get("status", "confirmed")
    summary_raw = event.get("summary")
    updated_raw = event.get("updated", "")

    # occurred_at
    if updated_raw:
        try:
            occurred_at = _rfc3339_to_dt(updated_raw)
        except Exception:
            occurred_at = fetch_time
    else:
        occurred_at = fetch_time

    # external_id — include calendar_id hash so events on different calendars
    # don't collide even if Google reuses an event id across calendars.
    cal_hash = hashlib.sha256(calendar_id.encode()).hexdigest()[:8]
    base_ext = _event_external_id(event_id, updated_raw or fetch_time.isoformat())
    external_id = f"{base_ext}_{cal_hash}"[:256]

    # kind
    kind = "calendar.event.cancelled" if status == "cancelled" else "calendar.event.changed"

    # subject
    subject: Optional[str] = None
    if summary_raw:
        subject = _truncate(summary_raw, _SIGNAL_SUBJECT_MAX)

    # Content blob (includes description; must NOT appear in payload below)
    try:
        blob = build_event_blob(event, calendar_id)
        blobs: tuple = (blob,)
        content_refs_entry = [event_content_ref(blob)]
    except Exception:
        # If blob construction fails, emit metadata signal without blob
        blob = None
        blobs = ()
        content_refs_entry = []

    # Metadata payload (§6.3: description excluded; lives in the blob only)
    organizer = event.get("organizer", {})
    attendees_raw = event.get("attendees", [])[:_MAX_ATTENDEES]
    recurrence_raw = event.get("recurrence", [])[:_MAX_RECURRENCE]

    start = event.get("start", {})
    end = event.get("end", {})
    start_val = start.get("dateTime") or start.get("date") or ""
    end_val = end.get("dateTime") or end.get("date") or ""

    payload: dict = {
        "event_id": event_id,
        "calendar_id": calendar_id,
        "status": status,
        "summary": _truncate(summary_raw, _MAX_SUMMARY),
        "location": _truncate(event.get("location"), _MAX_LOCATION),
        "start": start_val,
        "end": end_val,
        "created": event.get("created", ""),
        "updated": updated_raw,
        "organizer_email": organizer.get("email", ""),
        "organizer_display_name": organizer.get("displayName", ""),
        "organizer_self": bool(organizer.get("self", False)),
        "attendees": [
            {
                "email": a.get("email", ""),
                "display_name": a.get("displayName", ""),
                "response_status": a.get("responseStatus", ""),
                "organizer": a.get("organizer", False),
                "self": a.get("self", False),
            }
            for a in attendees_raw
        ],
        "recurring_event_id": event.get("recurringEventId"),
        "recurrence": recurrence_raw,
        # Identity and ordering of this revision (post-audit batch 3): the
        # original slot of a moved or cancelled occurrence, Google's change
        # counter and the iCalendar UID shared by a series and its instances.
        "original_start": (event.get("originalStartTime") or {}).get("dateTime")
                          or (event.get("originalStartTime") or {}).get("date") or "",
        "sequence": event.get("sequence", 0),
        "ical_uid": event.get("iCalUID", ""),
        "html_link": None,  # §6.3: excluded
    }
    if content_refs_entry:
        payload["content_refs"] = content_refs_entry

    return NormalizedSignal(
        source=source,
        external_id=external_id,
        kind=kind,
        occurred_at=occurred_at,
        subject=subject,
        payload=payload,
        blobs=blobs,
    )


def _cal_list_external_id(cal_id: str, action: str) -> str:
    """External id for calendar.calendar.added / removed signals."""
    h = hashlib.sha256(cal_id.encode()).hexdigest()[:40]
    return f"cal_{action}_{h}"[:256]


def _calendar_to_signal(
    cal_item: dict,
    source: str,
    kind: str,
    fetch_time: datetime,
) -> NormalizedSignal:
    """Build a calendar.calendar.added / calendar.calendar.removed signal."""
    cal_id = cal_item.get("id", "")
    summary = _truncate(cal_item.get("summary"), _SIGNAL_SUBJECT_MAX)
    action = "added" if kind == "calendar.calendar.added" else "removed"
    return NormalizedSignal(
        source=source,
        external_id=_cal_list_external_id(cal_id, action),
        kind=kind,
        occurred_at=fetch_time,
        subject=summary,
        payload={
            "calendar_id": cal_id,
            "summary": _truncate(cal_item.get("summary"), _MAX_SUMMARY),
            "access_role": cal_item.get("accessRole", ""),
            "primary": bool(cal_item.get("primary", False)),
            "time_zone": cal_item.get("timeZone", ""),
            "color_id": cal_item.get("colorId", ""),
        },
    )


# ── Cursor helpers ────────────────────────────────────────────────────────────

def _migrate_v1_cursor(cursor: str) -> dict:
    """Migrate a M2 v1 cursor ({"phase":...}) to composite v2.

    Maps:
      {"phase":"full",...}       → v2 with cals={"primary":{"phase":"full",...}}
      {"phase":"incr",...}       → v2 with cals={"primary":{"phase":"incr",...}}
    list cursor is bootstrapped (None → calendarList full scan next tick).

    The literal key "primary" is a temporary placeholder; it will be replaced
    with the real email-based calendar ID when _fetch_calendar_list runs its
    full scan.  _fetch_calendar_list deduplicates on that scan by detecting
    this sentinel and removing it once the real ID is registered.
    """
    try:
        old = json.loads(cursor)
    except Exception:
        old = {}
    return {
        "v": _CURSOR_V2,
        "list": None,          # calendarList full scan on next fetch
        "cals": {"primary": old},
    }


def _is_v1_cursor(cursor_dict: dict) -> bool:
    """True if the dict looks like a v1 (pre-M2b) per-calendar cursor."""
    return "phase" in cursor_dict and "v" not in cursor_dict


# ── GcalAdapter ───────────────────────────────────────────────────────────────

class GcalAdapter(MonitorAdapter):
    """Read-only Google Calendar adapter (all readable calendars, incremental sync).

    Options: account=<alias> (required), lookback_days (0-365, default 7).
    source = "gcal_<alias>" (instance attribute, V7).

    Composite cursor schema (v2)::

        {
          "v": 2,
          "list": null | {"sync_token": "...", "page_token": null},
          "cals": {
            "<calendarId>": {"phase": "full|incr", "sync_token": "...", ...},
            ...
          }
        }

    v1 cursors ({"phase":...}) are automatically migrated.
    """

    source: str = "gcal_unknown"

    def __init__(
        self, options: Mapping[str, str], *, client: Optional["GoogleClient"] = None
    ) -> None:
        alias = options.get("account", "").strip()
        if not alias:
            raise AdapterConfigError("gcal adapter requires option account=<alias>")

        # I7: enforce alias pattern
        if not _ALIAS_RE.match(alias):
            raise AdapterConfigError(
                f"gcal adapter: invalid account alias {alias!r}; "
                f"must match ^[a-z0-9]{{1,16}}$"
            )

        raw_lb = options.get("lookback_days", "7")
        try:
            lookback = int(raw_lb)
        except (ValueError, TypeError) as exc:
            raise AdapterConfigError(
                f"gcal option lookback_days must be an integer, got {raw_lb!r}"
            ) from exc
        # B4: expanded to 0–365
        if not (0 <= lookback <= 365):
            raise AdapterConfigError(
                f"gcal option lookback_days must be 0–365, got {lookback}"
            )

        # P1-E: optional calendars= filter — comma-separated calendar IDs
        raw_cals = options.get("calendars", "").strip()
        if raw_cals:
            cal_filter: Optional[frozenset[str]] = frozenset(
                c.strip() for c in raw_cals.split(",") if c.strip()
            )
        else:
            cal_filter = None   # None = all calendars

        extra = set(options) - {"account", "lookback_days", "calendars"}
        if extra:
            raise AdapterConfigError(
                f"gcal adapter does not accept options: {sorted(extra)}"
            )

        self._alias = alias
        self._lookback_days = lookback
        self._cal_filter = cal_filter  # frozenset of allowed IDs, or None for all
        self.source = f"gcal_{alias}"
        self._client: Optional["GoogleClient"] = client

    def _get_client(self) -> "GoogleClient":
        if self._client is None:
            from olo.google.credentials import load_credentials
            from olo.google.http import GoogleClient
            creds = load_credentials(self._alias)
            if not creds.has_calendar_scope():
                raise AdapterConfigError(
                    f"account {self._alias!r} has no calendar scope; "
                    f"run: hermes olo google connect --account {self._alias}"
                )
            # Fix 4: require full_v1 scope profile for multi-calendar discovery.
            # Legacy credentials lack calendar.calendarlist.readonly and cannot
            # discover secondary calendars. Fail early with a clear upgrade message.
            from olo.google.credentials import CALENDAR_LIST_SCOPE
            if CALENDAR_LIST_SCOPE not in creds.granted_scopes:
                raise AdapterConfigError(
                    f"account {self._alias!r} has legacy calendar credentials and "
                    f"cannot discover all readable calendars. "
                    f"Upgrade with: hermes olo google connect --account {self._alias} "
                    f"--client-secret-file <path> --upgrade"
                )
            self._client = GoogleClient(creds)
        return self._client

    # ── §6.2 sync algorithm ───────────────────────────────────────────────────

    def fetch(self, cursor: str | None, *, limit: int) -> FetchBatch:
        """Return signals from at most one signal-bearing page per call.

        B4: cursor is a JSON composite v2 dict; v1 cursors are migrated.
        Each fetch() does at most one of:
          (a) one page of calendarList.list (emits calendar.calendar.* signals), or
          (b) one page of events for one calendar (emits calendar.event.* signals).

        Never returns empty with has_more=True.
        """
        if limit < 1:
            raise AdapterConfigError(f"fetch limit must be ≥ 1, got {limit}")

        client = self._get_client()
        fetch_time = datetime.now(UTC)

        if cursor is None:
            # Fresh bootstrap: v2 cursor, calendarList sync first
            comp = {
                "v": _CURSOR_V2,
                "list": None,
                "cals": {},
            }
        else:
            try:
                comp = json.loads(cursor)
            except (json.JSONDecodeError, ValueError) as exc:
                raise SourceError(f"gcal: invalid cursor {cursor!r}: {exc}") from exc
            # v1 migration
            if _is_v1_cursor(comp):
                comp = _migrate_v1_cursor(cursor)

        return self._fetch_next(client, comp, limit, fetch_time)

    def _fetch_next(
        self,
        client: "GoogleClient",
        comp: dict,
        limit: int,
        fetch_time: datetime,
    ) -> FetchBatch:
        """Advance the current sync cycle until a page carries signals or the cycle ends.

        A *cycle* is one pass over every registered calendar, kept in the
        cursor as ``cycle`` (the calendar ids still to visit, in order):

        * A cycle starts with calendarList (full on bootstrap, incremental
          afterwards), then lists every registered calendar.
        * Each calendar is synced from its own cursor until Google hands back a
          ``nextSyncToken``, and then leaves the cycle.  Calendars added
          mid-cycle join at the end; removed ones are dropped.
        * A calendar that pages ``_MAX_CONSECUTIVE_CAL_PAGES`` times in a row
          moves to the back, so one large backlog cannot starve the others.

        The runner keeps calling while ``has_more`` holds, so one scheduled run
        normally covers every calendar.  A run cut short by its batch budget
        leaves ``cycle`` in the committed cursor, and the next run resumes it.
        ``FetchBatch.coverage`` reports what is still pending, so incomplete
        coverage is visible rather than reported as done.

        Incremental sync gives each changed event's state *at fetch time*.  An
        event edited twice between fetches shows only its final state: the
        ledger converges on that state, but the intermediate revision is never
        seen.  Full change history is not reconstructed.
        """
        comp = {k: v for k, v in comp.items() if k != "next_cal"}  # pre-cycle round-robin
        # A system calendar registered before the rule covered it stops being
        # synced; the signals it already produced stay in olo.db.
        cals = comp.get("cals") or {}
        if any(_is_system_calendar(c) for c in cals):
            comp["cals"] = {c: v for c, v in cals.items() if not _is_system_calendar(c)}
            if "cycle" in comp:
                comp["cycle"] = [c for c in comp["cycle"] or [] if not _is_system_calendar(c)]
        for _ in range(_MAX_CYCLE_STEPS):
            batch = self._cycle_step(client, comp, limit, fetch_time)
            if batch.signals or not batch.has_more:
                return batch
            comp = json.loads(batch.next_cursor)
        # Step bound reached without a signal page: stop here, keep the cycle.
        return self._cycle_batch((), comp, has_more=False)

    def _cycle_batch(self, signals: tuple, comp: dict, *, has_more: bool) -> FetchBatch:
        cals = comp.get("cals") or {}
        pending = [c for c in comp.get("cycle") or [] if c in cals]
        return FetchBatch(
            signals=signals,
            next_cursor=json.dumps(comp),
            has_more=has_more,
            coverage={"calendars": len(cals), "pending": len(pending),
                      "complete": not pending},
        )

    def _cycle_step(
        self,
        client: "GoogleClient",
        comp: dict,
        limit: int,
        fetch_time: datetime,
    ) -> FetchBatch:
        """One request's worth of the current cycle (see ``_fetch_next``)."""
        list_state = comp.get("list")
        cycle: list[str] = list(comp.get("cycle") or [])
        # calendarList has no usable sync token yet (bootstrap, a further page,
        # or a list sync that never completed): list again before events.
        list_pending = not isinstance(list_state, dict) or bool(list_state.get("page_token")) \
            or not list_state.get("sync_token") or bool(list_state.get("queued"))

        if list_pending or not cycle:
            # calendarList: bootstrap, a further page, or the start of a new cycle.
            starting = not cycle
            result = self._fetch_calendar_list(client, comp, limit, fetch_time)
            new_comp = json.loads(result.next_cursor)
            cals = new_comp.get("cals") or {}
            if starting:
                cycle = sorted(cals)
            else:
                cycle = [c for c in cycle if c in cals] + sorted(c for c in cals if c not in cycle)
            new_comp["cycle"] = cycle
            new_list = new_comp.get("list") or {}
            list_more = bool(new_list.get("page_token") or new_list.get("queued"))
            return self._cycle_batch(result.signals, new_comp, has_more=bool(cycle) or list_more)

        cal_id = cycle[0]
        cals = comp.get("cals") or {}
        if cal_id not in cals or not isinstance(cals[cal_id], dict):
            return self._cycle_batch((), {**comp, "cycle": cycle[1:]}, has_more=True)

        result = self._fetch_calendar_events(client, comp, cal_id, cals[cal_id], limit, fetch_time)
        new_comp = json.loads(result.next_cursor)
        state = (new_comp.get("cals") or {}).get(cal_id) or {}
        if state.get("phase") == "incr" and not state.get("page_token"):
            cycle = cycle[1:]                                   # calendar caught up
        elif not result.has_more:
            # The calendar yielded (an empty-page run): stop this fetch; the
            # cycle resumes it next time and coverage reports it pending.
            new_comp["cycle"] = cycle
            return self._cycle_batch(result.signals, new_comp, has_more=False)
        elif state.get("_pages", 0) >= _MAX_CONSECUTIVE_CAL_PAGES:
            new_comp["cals"][cal_id] = {**state, "_pages": 0}
            cycle = cycle[1:] + [cal_id]                        # fairness: back of the cycle
        new_comp["cycle"] = cycle
        return self._cycle_batch(result.signals, new_comp, has_more=bool(cycle))

    # ── calendarList sync ─────────────────────────────────────────────────────

    def _fetch_calendar_list(
        self,
        client: "GoogleClient",
        comp: dict,
        limit: int,
        fetch_time: datetime,
    ) -> FetchBatch:
        """One page of calendarList.list; emits calendar.calendar.* signals.

        On 410 (sync token expired), restarts calendarList full sync.
        """
        from olo.google.http import CalendarSyncTokenExpired

        list_state = comp.get("list")
        sync_token: Optional[str] = None
        page_token: Optional[str] = None

        if isinstance(list_state, dict):
            sync_token = list_state.get("sync_token")
            page_token = list_state.get("page_token")

        # Changes an earlier page held beyond that batch's limit (audit V10): emitted before
        # anything new is asked of Google; the cursor's tokens already point past their page.
        queued = list(list_state.get("queued") or []) if isinstance(list_state, dict) else []
        if queued:
            items, next_page_token, next_sync_token = queued, page_token, sync_token
        else:
            try:
                resp = self._do_calendar_list_request(client, sync_token, page_token)
            except CalendarSyncTokenExpired:
                # 410: restart calendarList full sync
                resp = self._do_calendar_list_request(client, None, None)
                sync_token = None
            items = resp.get("items") or []
            next_page_token = resp.get("nextPageToken")
            next_sync_token = resp.get("nextSyncToken")

        # Build signals for new/removed calendars
        # Compare discovered calendar IDs to existing cals_state
        old_cal_ids: set[str] = set((comp.get("cals") or {}).keys())

        signals: list[NormalizedSignal] = []
        rest: list[dict] = []

        if sync_token is not None:
            # Incremental calendarList update: items are changes only.  At most *limit*
            # signals; the page's later items wait in the cursor (``queued``), so none is
            # dropped and a calendar is registered only with the signal that announces it.
            for i, item in enumerate(items):
                cal_id = item.get("id", "")
                if not cal_id:
                    continue
                deleted = item.get("deleted", False)
                if _is_system_calendar(cal_id) and cal_id not in old_cal_ids:
                    continue                    # never announced, never registered
                kind = ("calendar.calendar.removed" if deleted and cal_id in old_cal_ids
                        else "calendar.calendar.added"
                        if not deleted and cal_id not in old_cal_ids else None)
                if kind is not None and len(signals) >= limit:
                    rest = items[i:]
                    break
                if kind is not None:
                    signals.append(_calendar_to_signal(item, self.source, kind, fetch_time))
            items = items[: len(items) - len(rest)]
        # On full sync (sync_token was None) we don't emit added signals for
        # the initial discovery; we just register the calendars.

        # Update cals_state with any new calendars (initialize their event cursor)
        new_comp_cals: dict = dict(comp.get("cals") or {})
        time_min = (fetch_time - timedelta(days=self._lookback_days)).isoformat()

        if sync_token is None:
            # Full calendarList sync: register all returned non-deleted calendars.
            # P0-B: skip items with deleted=True (deleted calendars in full scan).
            # P1-D: if the cursor has a migrated "primary" sentinel AND this scan
            #   returns the owner's real email-based ID, absorb the sentinel's incr
            #   cursor under the real ID and remove the "primary" placeholder to
            #   prevent duplicate tracking.
            primary_sentinel = new_comp_cals.pop("primary", None)  # remove sentinel
            for item in items:
                cal_id = item.get("id", "")
                if not cal_id:
                    continue
                # P0-B: skip deleted calendars on full scan
                if item.get("deleted", False):
                    continue
                # Fix 6: skip Google's generated calendars (holidays, birthdays).
                if _is_system_calendar(cal_id):
                    continue
                # P1-E: apply calendars= filter
                if self._cal_filter is not None and cal_id not in self._cal_filter:
                    continue
                if cal_id not in new_comp_cals:
                    # P1-D fix: only promote the migrated "primary" sentinel to the
                    # calendar that Google marks primary=True. If this item is a
                    # secondary calendar, do NOT absorb the sentinel here — keep it
                    # for when the actual primary calendar ID is encountered.
                    if (primary_sentinel is not None
                            and isinstance(primary_sentinel, dict)
                            and primary_sentinel.get("phase") == "incr"
                            and item.get("primary") is True):  # Fix 3: check primary=True
                        # Promote the migrated cursor under the real primary ID
                        new_comp_cals[cal_id] = primary_sentinel
                        primary_sentinel = None   # consumed
                    else:
                        new_comp_cals[cal_id] = {
                            "phase": "full",
                            "time_min": time_min,
                            "page_token": None,
                        }
            # If primary_sentinel was not consumed (account has no matching real ID
            # e.g. during a fake server test where "primary" IS a real ID), re-add it
            # so it isn't lost — but only when "primary" is not already in new_comp_cals.
            if primary_sentinel is not None and "primary" not in new_comp_cals:
                new_comp_cals["primary"] = primary_sentinel
        else:
            # Incremental: add new calendars, remove deleted ones
            for item in items:
                cal_id = item.get("id", "")
                if not cal_id:
                    continue
                deleted = item.get("deleted", False)
                if deleted:
                    new_comp_cals.pop(cal_id, None)
                elif _is_system_calendar(cal_id):
                    continue
                else:
                    # P1-E: apply calendars= filter
                    if self._cal_filter is not None and cal_id not in self._cal_filter:
                        continue
                    if cal_id not in new_comp_cals:
                        new_comp_cals[cal_id] = {
                            "phase": "full",
                            "time_min": time_min,
                            "page_token": None,
                        }

        # Update list cursor
        if next_sync_token:
            new_list = {"sync_token": next_sync_token, "page_token": None}
        elif next_page_token:
            new_list = {"sync_token": sync_token, "page_token": next_page_token}
        else:
            new_list = {"sync_token": sync_token, "page_token": None}
        if rest:
            new_list["queued"] = rest

        new_comp = {
            "v": _CURSOR_V2,
            "list": new_list,
            "cals": new_comp_cals,
        }

        # has_more: True if there are more calendarList pages, queued changes or calendar
        # events pending
        has_more = bool(next_page_token) or bool(rest) or any(
            isinstance(c, dict) and (c.get("phase") == "full" or c.get("page_token"))
            for c in new_comp_cals.values()
        )

        if signals:
            # Never more than *limit* (the runner refuses more, audit V10), never dropped:
            # what did not fit is ``queued`` above, its calendars not yet registered.
            return FetchBatch(
                signals=tuple(signals),
                next_cursor=json.dumps(new_comp),
                has_more=has_more,
            )

        # No calendar signals: has_more still tells runner to come back
        return FetchBatch(
            signals=(),
            next_cursor=json.dumps(new_comp),
            has_more=has_more,
        )

    def _do_calendar_list_request(
        self,
        client: "GoogleClient",
        sync_token: Optional[str],
        page_token: Optional[str],
    ) -> dict:
        """Call calendarList.list with sync or page token.

        Per Google API docs: when syncToken is present, only syncToken (and
        optionally pageToken) may be sent — all other filters are forbidden.
        """
        if sync_token:
            # Incremental: syncToken only (+ optional pageToken)
            params: list[tuple[str, str]] = [("syncToken", sync_token)]
            if page_token:
                params.append(("pageToken", page_token))
        else:
            # Full sync: filters allowed
            params = [
                ("maxResults", "250"),
                ("showDeleted", "true"),
                ("showHidden", "false"),
                ("minAccessRole", "reader"),
            ]
            if page_token:
                params.append(("pageToken", page_token))
        return client.get_json("calendar", "/users/me/calendarList", params)

    # ── Per-calendar events sync ──────────────────────────────────────────────

    def _fetch_calendar_events(
        self,
        client: "GoogleClient",
        comp: dict,
        cal_id: str,
        cal_cursor: dict,
        limit: int,
        fetch_time: datetime,
    ) -> FetchBatch:
        """One signal-bearing page of events for one calendar.

        Each event produces exactly 1 signal (calendar.event.changed or
        calendar.event.cancelled) with the full document blob attached via
        content_refs. limit=1 is therefore valid.

        On 410 (sync token expired), self-heals: restarts full sync for that
        calendar and continues (does not propagate the 410).
        """
        from olo.google.http import CalendarSyncTokenExpired, CalendarPageTokenInvalid

        empty_page_count = 0
        current_cal_cursor = dict(cal_cursor)

        while True:
            try:
                resp = self._do_request(client, current_cal_cursor, limit, cal_id)
            except CalendarSyncTokenExpired:
                # §6 self-heal: restart full sync for this calendar only
                time_min = (fetch_time - timedelta(days=self._lookback_days)).isoformat()
                current_cal_cursor = {
                    "phase": "full",
                    "time_min": time_min,
                    "page_token": None,
                }
                resp = self._do_request(client, current_cal_cursor, limit, cal_id)
            except CalendarPageTokenInvalid:
                # §6.2 step 4: retry once without the page token
                current_cal_cursor = dict(current_cal_cursor)
                current_cal_cursor["page_token"] = None
                resp = self._do_request(client, current_cal_cursor, limit, cal_id)

            events = resp.get("items", [])
            next_page_token = resp.get("nextPageToken")
            next_sync_token = resp.get("nextSyncToken")

            # C1 fix: reject over-sized pages
            if len(events) > limit:
                raise SourceError(
                    f"gcal page exceeds requested maxResults ({len(events)} > {limit})"
                )

            if events:
                signals = tuple(
                    _event_to_signal(ev, self.source, fetch_time, cal_id)
                    for ev in events
                )
                new_comp = self._update_comp(
                    comp, cal_id, next_sync_token, next_page_token, current_cal_cursor
                )
                # has_more: more pages for this calendar, or other calendars pending
                has_more = bool(next_page_token) or self._any_pending(
                    new_comp, exclude_cal=None
                )
                return FetchBatch(
                    signals=signals,
                    next_cursor=json.dumps(new_comp),
                    has_more=has_more,
                )

            # Empty page
            empty_page_count += 1

            if next_sync_token:
                new_comp = self._update_comp(
                    comp, cal_id, next_sync_token, None, current_cal_cursor
                )
                has_more = self._any_pending(new_comp, exclude_cal=None)
                return FetchBatch(
                    signals=(),
                    next_cursor=json.dumps(new_comp),
                    has_more=has_more,
                )

            if next_page_token:
                if empty_page_count >= _MAX_EMPTY_PAGES:
                    new_comp = self._update_comp(
                        comp, cal_id, None, next_page_token, current_cal_cursor
                    )
                    return FetchBatch(
                        signals=(),
                        next_cursor=json.dumps(new_comp),
                        has_more=False,
                    )
                current_cal_cursor = dict(current_cal_cursor)
                current_cal_cursor["page_token"] = next_page_token
                continue

            # Neither token — end of data for this calendar
            new_comp = self._update_comp(comp, cal_id, None, None, current_cal_cursor)
            has_more = self._any_pending(new_comp, exclude_cal=None)
            return FetchBatch(
                signals=(),
                next_cursor=json.dumps(new_comp),
                has_more=has_more,
            )

    def _update_comp(
        self,
        comp: dict,
        cal_id: str,
        next_sync_token: Optional[str],
        next_page_token: Optional[str],
        current_cal_cursor: dict,
    ) -> dict:
        """Return a new composite cursor with the updated state for cal_id.

        The caller (``_cycle_step``) re-attaches the cycle.
        """
        new_comp = {
            "v": _CURSOR_V2,
            "list": comp.get("list"),
            "cals": dict(comp.get("cals") or {}),
        }
        if next_sync_token:
            new_comp["cals"][cal_id] = {
                "phase": "incr",
                "sync_token": next_sync_token,
                "page_token": None,
                # Fix 7: reset consecutive page counter when calendar finishes pagination
            }
        elif next_page_token:
            new_comp["cals"][cal_id] = dict(current_cal_cursor)
            new_comp["cals"][cal_id]["page_token"] = next_page_token
            # Fix 7: increment consecutive page counter for this calendar
            new_comp["cals"][cal_id]["_pages"] = current_cal_cursor.get("_pages", 0) + 1
        else:
            # No token — no change, stay in current phase without page_token
            new_comp["cals"][cal_id] = dict(current_cal_cursor)
            new_comp["cals"][cal_id].pop("page_token", None)
        return new_comp

    def _any_pending(self, comp: dict, exclude_cal: Optional[str]) -> bool:
        """True if any calendar has pending work (phase=full or page_token set)."""
        for cal_id, cal_cursor in (comp.get("cals") or {}).items():
            if exclude_cal and cal_id == exclude_cal:
                continue
            if isinstance(cal_cursor, dict):
                if cal_cursor.get("page_token"):
                    return True
                if cal_cursor.get("phase") == "full":
                    return True
        return False

    def _do_request(
        self,
        client: "GoogleClient",
        phase: dict,
        limit: int,
        cal_id: str = "primary",
    ) -> dict:
        """Build params and call events.list for the given calendar.

        One signal per event (metadata + blob attached via content_refs),
        so maxResults = limit directly.
        """
        params: list[tuple[str, str]] = [
            ("singleEvents", "false"),
            ("showDeleted", "true"),
            ("maxResults", str(min(limit, 2500))),
        ]
        if phase.get("phase") == "full":
            params.append(("timeMin", phase["time_min"]))
        elif phase.get("phase") == "incr":
            params.append(("syncToken", phase["sync_token"]))
        if phase.get("page_token"):
            params.append(("pageToken", phase["page_token"]))

        # Build the correct path for the calendar
        if cal_id == "primary":
            path = "/calendars/primary/events"
        else:
            import urllib.parse
            encoded = urllib.parse.quote(cal_id, safe="")
            path = f"/calendars/{encoded}/events"

        return client.get_json("calendar", path, params)
