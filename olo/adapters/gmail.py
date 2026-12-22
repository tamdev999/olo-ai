"""Olo AI — Gmail adapter (metadata-only or full-content depending on scope).

§5: sync algorithm, signal mapping, §5.0 empty-page rule.
I5: empty history[] with nextPageToken raises SourceError at cap.
I7: alias pattern enforcement.
P1: change-entry filter uses _CHANGE_SKIP_LABELS={DRAFT,CHAT} not _SKIP_LABELS.
B3 (M2b): full-content email.content signals when gmail.readonly scope is present;
  batch byte budget; backfill phases (bootstrap / resume / gap).
Registered as "gmail"; per-account source = "gmail_<alias>".

No side effects at import time.
"""
from __future__ import annotations

import email.header
import email.utils
import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone, UTC
from typing import TYPE_CHECKING, Optional

from olo.adapters import (
    AdapterConfigError,
    FetchBatch,
    MonitorAdapter,
    SourceError,
)
from olo.signals import NormalizedSignal

if TYPE_CHECKING:
    from olo.waits.retrieval import Answer, Retriever

# ── Constants ─────────────────────────────────────────────────────────────────
_SYSTEM_LABELS = frozenset({
    "INBOX", "UNREAD", "STARRED", "IMPORTANT",
    "SENT", "TRASH", "SPAM", "DRAFT", "CHAT",
})
_SKIP_LABELS = frozenset({"DRAFT", "SPAM", "TRASH", "CHAT"})
# Label moves that can bring a never-captured message into scope: out of
# SPAM / TRASH / DRAFT, or into INBOX / SENT (post-audit batch 2).
_RESCUE_FROM = frozenset({"SPAM", "TRASH", "DRAFT"})
_RESCUE_TO = frozenset({"INBOX", "SENT"})
# P1: change entries (messagesDeleted, labelsAdded, labelsRemoved) skip only
# DRAFT and CHAT per spec §5.2.  Trashing or spamming a message still produces
# a signal; permanently deleting a trashed message still produces email.deleted.
_CHANGE_SKIP_LABELS = frozenset({"DRAFT", "CHAT"})
_CHANGE_SIGNAL_LABELS = frozenset({
    "INBOX", "UNREAD", "STARRED", "IMPORTANT", "SENT", "TRASH", "SPAM",
})
_METADATA_HEADERS = [
    "From", "To", "Cc", "Subject", "Date",
    "Message-ID", "In-Reply-To",
]
_MAX_ADDRESSES = 50
_MAX_HEADER_CHARS = 998
_MAX_SUBJECT_CHARS = 256
_MAX_EMPTY_PAGES = 20

# I7: alias pattern
_ALIAS_RE = re.compile(r"^[a-z0-9]{1,16}$")


# ── Signal subject from RFC 2047 header ──────────────────────────────────────

def _decode_header_value(raw: str) -> Optional[str]:
    """RFC 2047 decode, whitespace-collapse, truncate to 256 chars."""
    if not raw:
        return None
    try:
        parts = email.header.decode_header(raw)
        decoded = str(email.header.make_header(parts))
    except Exception:
        decoded = raw
    collapsed = re.sub(r"\s+", " ", decoded).strip()
    if not collapsed:
        return None
    return collapsed[:_MAX_SUBJECT_CHARS]


def _parse_addresses(raw: str) -> list[dict]:
    if not raw:
        return []
    raw = raw[:_MAX_HEADER_CHARS]
    pairs = email.utils.getaddresses([raw])
    result = []
    for name, addr in pairs[:_MAX_ADDRESSES]:
        result.append({"name": name.strip(), "email": addr.strip().lower()})
    return result


def _extract_headers(payload_headers: list[dict]) -> dict:
    hmap: dict[str, str] = {}
    for h in payload_headers:
        name = h.get("name", "").strip().lower()
        value = h.get("value", "")
        hmap[name] = value
    return {
        "from": _parse_addresses(hmap.get("from", "")),
        "to": _parse_addresses(hmap.get("to", "")),
        "cc": _parse_addresses(hmap.get("cc", "")),
        # F5b: cap non-address header strings at _MAX_HEADER_CHARS (998)
        "subject": hmap.get("subject", "")[:_MAX_HEADER_CHARS],
        "date": hmap.get("date", "")[:_MAX_HEADER_CHARS],
        "message_id_header": hmap.get("message-id", "")[:_MAX_HEADER_CHARS],
        "in_reply_to": hmap.get("in-reply-to", "")[:_MAX_HEADER_CHARS],
    }


class _MailboxContent:
    """This mailbox asked again for one message's content (olo.waits.GmailContent).  Its
    credentials are read only when it is asked: one that cannot connect has not answered (A15)."""

    def __init__(self, adapter: GmailAdapter) -> None:
        self._adapter = adapter

    def content(self, message_id: str) -> Answer:
        from olo.waits.retrieval import GmailContent
        return GmailContent(self._adapter.source, self._adapter._get_client()).content(message_id)


# ── Gmail adapter ─────────────────────────────────────────────────────────────

class GmailAdapter(MonitorAdapter):
    """Read-only Gmail metadata adapter.

    Options: account=<alias> (required; no others).
    source = "gmail_<alias>" (instance attribute, V7).
    """

    source: str = "gmail_unknown"

    def __init__(
        self, options: Mapping[str, str], *, client: Optional["GoogleClient"] = None
    ) -> None:
        alias = options.get("account", "").strip()
        if not alias:
            raise AdapterConfigError(
                "gmail adapter requires option account=<alias>"
            )
        # I7: enforce alias pattern
        if not _ALIAS_RE.match(alias):
            raise AdapterConfigError(
                f"gmail adapter: invalid account alias {alias!r}; "
                f"must match ^[a-z0-9]{{1,16}}$"
            )
        extra = set(options) - {"account"}
        if extra:
            raise AdapterConfigError(
                f"gmail adapter does not accept options: {sorted(extra)}"
            )
        self._alias = alias
        self.source = f"gmail_{alias}"
        self._client: Optional["GoogleClient"] = client

    def retriever(self) -> Retriever:
        return _MailboxContent(self)

    def _get_client(self) -> "GoogleClient":
        if self._client is None:
            from olo.google.credentials import load_credentials
            from olo.google.http import GoogleClient
            creds = load_credentials(self._alias)
            if not creds.has_gmail_scope():
                raise AdapterConfigError(
                    f"account {self._alias!r} has no gmail scope; "
                    f"run: hermes olo google connect --account {self._alias}"
                )
            # Fix 4: reject legacy credentials that lack gmail.readonly.
            # Legacy accounts (gmail.metadata only) cannot produce email.content
            # blobs. Fail early with a clear message rather than silently producing
            # incomplete data or a 403 on format=full.
            if not creds.has_gmail_readonly_scope():
                raise AdapterConfigError(
                    f"account {self._alias!r} has legacy (gmail.metadata) credentials "
                    f"and cannot produce full email content. "
                    f"Upgrade with: hermes olo google connect --account {self._alias} "
                    f"--client-secret-file <path> --upgrade"
                )
            self._client = GoogleClient(creds)
        return self._client

    # ── §5.2 sync algorithm ───────────────────────────────────────────────────

    def fetch(self, cursor: str | None, *, limit: int) -> FetchBatch:
        """Return up to *limit* signals; never returns empty with has_more=True.

        B3: when cursor is a JSON dict with "phase":"backfill", delegates to
        the backfill path. Otherwise (cursor=None or plain historyId string)
        uses the incremental/bootstrap path.

        Full-content contract: each INBOX message produces email.received +
        email.content (2 signals).  limit=1 can never safely accommodate a
        single full-content record — reject it immediately so callers get a
        clear error rather than a silent AdapterContractError from the runner.
        """
        if limit < 2:
            # Check if full-content mode is active (gmail.readonly scope).
            # In full-content mode each INBOX message produces email.received +
            # email.content (2 signals), so limit=1 can never safely accommodate
            # a single record.  In metadata-only mode limit=1 is fine.
            try:
                _client = self._get_client()
                is_full_content = _client._creds.has_gmail_readonly_scope()
            except Exception:
                is_full_content = False

            if is_full_content:
                raise AdapterConfigError(
                    f"GmailAdapter (full-content) requires limit ≥ 2, got {limit}. "
                    "Each message produces email.received + email.content (2 signals); "
                    "a limit of 1 cannot accommodate a single full-content record."
                )

        client = self._get_client()

        # B3: check for backfill cursor
        if cursor is not None:
            try:
                parsed = json.loads(cursor)
                if isinstance(parsed, dict) and parsed.get("phase") == "backfill":
                    return self._backfill_page(client, parsed, limit)
            except (json.JSONDecodeError, ValueError):
                pass  # treat as plain historyId string

        if cursor is None:
            return self._bootstrap(client)
        return self._incremental(client, cursor, limit)

    def _bootstrap(self, client: "GoogleClient") -> FetchBatch:
        """§5.2 step 1: get profile historyId, return empty batch."""
        profile = client.get_json("gmail", "/users/me/profile", [])
        history_id = str(profile.get("historyId", ""))
        if not history_id:
            raise SourceError("gmail profile returned no historyId")
        return FetchBatch(signals=(), next_cursor=history_id, has_more=False)

    def _backfill_page(
        self,
        client: "GoogleClient",
        cursor_dict: dict,
        limit: int,
    ) -> FetchBatch:
        """B3: one page of backfill via messages.list.

        Emits email.content only (no email.received/sent — avoids conflicts).
        When done (no next page token), cursor transitions to the plain numeric
        resume_history_id so incremental sync continues from there.

        Fix 5: emits a backfill.completed audit event when done=True, recording
        the mode, resume_history_id, and (for gap mode) the previous_cursor and
        restart_point that were stored in the cursor dict.
        """
        from olo.adapters.gmail_full import run_backfill_batch

        after_epoch = cursor_dict.get("after", 0)
        page_token = cursor_dict.get("page_token")
        resume_history_id = cursor_dict.get("resume_history_id", "")
        mode = cursor_dict.get("mode", "bootstrap")

        # Build a minimal connection for the batch (no run_id in this context)
        signals, next_pt, done = run_backfill_batch(
            source=self.source,
            client=client,
            conn=None,  # no DB context here; store handles blobs in ingest_batch
            run_id="",
            after_epoch=int(after_epoch),
            page_token=page_token,
            resume_history_id=resume_history_id,
            mode=mode,
            limit=limit,
        )

        if done:
            # Backfill complete — transition to incremental from resume_history_id.
            # Return has_more=False so the runner commits this cursor and exits
            # cleanly.  The next scheduled run will start incremental sync from
            # resume_history_id (H0).
            next_cursor = resume_history_id
            has_more = False

            # Carry backfill.completed as a pending audit event so it is committed
            # atomically with the checkpoint inside ingest_batch.  This guarantees:
            # - Failed commit → no phantom audit event.
            # - Successful retry → exactly one audit event (committed with batch).
            audit_detail: dict = {
                "source": self.source,
                "mode": mode,
                "resume_history_id": resume_history_id,
            }
            if mode == "gap":
                for _k in ("previous_cursor", "restart_point"):
                    if _k in cursor_dict:
                        audit_detail[_k] = cursor_dict[_k]
            pending_audit: tuple[dict, ...] = ({
                "actor": "adapter:gmail",
                "action": "backfill.completed",
                "detail": audit_detail,
            },)
        else:
            # More backfill pages
            next_cursor_dict = dict(cursor_dict)
            next_cursor_dict["page_token"] = next_pt
            next_cursor = json.dumps(next_cursor_dict)
            has_more = True
            pending_audit = ()

        if not signals:
            return FetchBatch(
                signals=(), next_cursor=next_cursor, has_more=False,
                pending_audit_events=pending_audit,
            )

        return FetchBatch(
            signals=tuple(signals),
            next_cursor=next_cursor,
            has_more=has_more,
            pending_audit_events=pending_audit,
        )

    def _incremental(
        self,
        client: "GoogleClient",
        cursor: str,
        limit: int,
    ) -> FetchBatch:
        """§5.2 step 2 + H1 fix: incremental sync from cursor.

        H1 fix: startHistoryId is constant for ALL requests within one fetch().
        A pageToken is only ever sent with the exact startHistoryId that
        produced it; advancing the startHistoryId mid-pagination would invalidate
        the token and cause records to be skipped or a 400 on strict servers.

        Gap auto-detection (Fix 2): when history.list raises GmailHistoryExpired
        (404/400 — history pruned by Google), _incremental detects the gap,
        captures the current mailbox historyId (H0) from the profile endpoint,
        emits a gmail.history_gap audit event with the previous cursor, H0, and
        recovery window, then returns a backfill cursor in gap mode so the next
        fetch performs a full messages.list scan.

        Contract:
        - start_history_id is set once from cursor and never changes.
        - page_token is local to one fetch() call; never persisted.
        - Every history.list request uses startHistoryId=start_history_id plus
          pageToken when set.
        - progress_id tracks the last consumed record id (for the signal-less
          cap exit cursor). It is never fed back into the request params.
        - Empty history[] + token: count toward _MAX_EMPTY_PAGES, set
          page_token = token, continue.
        - Records present: process them (record-whole rules unchanged). After a
          signal-less page with a token, set progress_id = records[-1]["id"]
          and page_token = token.
        - Empty history[] without token: return ((), response historyId, False).
          Only this case may advance to the mailbox historyId.
        - Cap reached while tokens keep arriving: raise SourceError.
        """
        from olo.google.http import GmailHistoryExpired

        # H1: start_history_id is constant for all requests in this fetch()
        start_history_id = cursor
        empty_page_count = 0
        progress_id = cursor     # tracks last consumed record id; never in requests
        page_token: str | None = None
        all_signals: list[NormalizedSignal] = []
        final_has_more = False
        final_cursor = cursor
        mailbox_history_id = cursor  # updated each response

        while True:
            # ── Build request params ──────────────────────────────────────────
            # H1: always use start_history_id (the committed cursor), never progress_id
            params: list[tuple[str, str]] = [
                ("startHistoryId", start_history_id),
                ("historyTypes", "messageAdded"),
                ("historyTypes", "messageDeleted"),
                ("historyTypes", "labelAdded"),
                ("historyTypes", "labelRemoved"),
                ("maxResults", str(min(limit, 500))),
            ]
            if page_token is not None:
                params.append(("pageToken", page_token))

            try:
                resp = client.get_json("gmail", "/users/me/history", params)
            except GmailHistoryExpired:
                # Fix 2: history pruned — transition to gap backfill mode.
                # Capture current mailbox historyId (H0) for the recovery window.
                return self._handle_history_gap(client, cursor)

            mailbox_history_id = str(resp.get("historyId", start_history_id))
            records = resp.get("history", [])
            next_page_token = resp.get("nextPageToken")

            # ── Empty page ────────────────────────────────────────────────────
            if not records:
                if not next_page_token:
                    # Terminal empty page: advance cursor to mailbox historyId.
                    return FetchBatch(
                        signals=(),
                        next_cursor=mailbox_history_id,
                        has_more=False,
                    )
                # Empty page with token: count, set token, loop.
                empty_page_count += 1
                if empty_page_count >= _MAX_EMPTY_PAGES:
                    raise SourceError(
                        "gmail: too many consecutive empty history pages with "
                        "nextPageToken — sync appears blocked; "
                        "run 'hermes olo checkpoint reset' to restart"
                    )
                page_token = next_page_token
                continue

            # ── Records present ───────────────────────────────────────────────
            batch_signals, last_included_id, records_remain = self._process_records(
                client, records, limit - len(all_signals), progress_id
            )

            if batch_signals:
                all_signals.extend(batch_signals)
                final_cursor = last_included_id
                final_has_more = records_remain or (next_page_token is not None)
                break
            else:
                # §5.0: signal-less page — advance progress_id, NOT start_history_id.
                # page_token is valid for start_history_id; do not change start_history_id.
                empty_page_count += 1
                progress_id = str(records[-1].get("id", progress_id))
                if not next_page_token:
                    return FetchBatch(
                        signals=(),
                        next_cursor=mailbox_history_id,
                        has_more=False,
                    )
                if empty_page_count >= _MAX_EMPTY_PAGES:
                    # Safe exit: every record up to progress_id was fully
                    # processed (produced no signals); cursor advances.
                    return FetchBatch(
                        signals=(),
                        next_cursor=progress_id,
                        has_more=False,
                    )
                page_token = next_page_token
                continue

        if not all_signals:
            return FetchBatch(
                signals=(),
                next_cursor=mailbox_history_id,
                has_more=False,
            )

        # Enforce the limit contract: never return more than limit signals.
        # _process_records defers whole records at boundaries so this should
        # never truncate in practice, but guard explicitly to satisfy the
        # runner's AdapterContractError check and provide a clear failure mode.
        if len(all_signals) > limit:
            raise SourceError(
                f"gmail incremental produced {len(all_signals)} signals "
                f"but limit={limit}; this is a bug — please report with "
                f"cursor={final_cursor!r}"
            )

        return FetchBatch(
            signals=tuple(all_signals),
            next_cursor=final_cursor,
            has_more=final_has_more,
        )

    # Fix 2: 48 MiB incremental byte budget (mirrors run_backfill_batch).
    # Prevents the 64 MiB ingest_batch hard-stop when many large messages
    # arrive in a single incremental fetch.
    _INCREMENTAL_BLOB_BUDGET_BYTES: int = 48 * 1024 * 1024

    def _handle_history_gap(
        self,
        client: "GoogleClient",
        previous_cursor: str,
    ) -> FetchBatch:
        """Handle an expired history (GmailHistoryExpired from history.list).

        1. Fetches current mailbox historyId H0 from the profile endpoint.
        2. Carries a gmail.history_gap audit event as pending_audit_events so
           it is committed atomically with the gap cursor inside ingest_batch.
           Atomicity guarantee:
           - Failed ingest_batch commit → no phantom audit event.
           - Successful retry → exactly one gmail.history_gap audit.
        3. Returns a gap-mode backfill cursor (has_more=False, signals=()) so
           the runner commits the cursor and exits cleanly.

        The checkpoint is NOT advanced past the gap until backfill completes
        (backfill done=True transitions the cursor to H0 for incremental sync).
        """
        # 1. Capture current mailbox historyId
        try:
            profile = client.get_json("gmail", "/users/me/profile", [])
            H0 = str(profile.get("historyId", ""))
        except Exception:
            H0 = ""

        if not H0 or not H0.isdigit():
            # Cannot determine H0 — raise so the runner records a failure
            # rather than setting a corrupt gap cursor.
            raise SourceError(
                f"gmail history expired at cursor {previous_cursor!r} and "
                "profile fetch failed — cannot determine restart position; "
                "run 'hermes olo checkpoint reset' then re-bootstrap"
            )

        # 2. Build gap audit event as pending — committed atomically with cursor.
        gap_audit_event: dict = {
            "actor": "adapter:gmail",
            "action": "gmail.history_gap",
            "detail": {
                "source": self.source,
                "previous_cursor": previous_cursor,
                "restart_point": H0,
                "recovery_window": {"from": previous_cursor, "to": H0},
            },
        }

        # 3. Return gap-mode backfill cursor (empty signals; has_more=False so the
        # runner commits this cursor and exits cleanly).  The next run will see
        # the backfill cursor and perform the full messages.list scan.
        gap_cursor = json.dumps({
            "phase": "backfill",
            "mode": "gap",
            "after": 0,
            "page_token": None,
            "resume_history_id": H0,
            "previous_cursor": previous_cursor,
            "restart_point": H0,
        })
        return FetchBatch(
            signals=(),
            next_cursor=gap_cursor,
            has_more=False,
            pending_audit_events=(gap_audit_event,),
        )

    def _process_records(
        self,
        client: "GoogleClient",
        records: list[dict],
        remaining: int,
        base_cursor: str,
    ) -> tuple[list[NormalizedSignal], str, bool]:
        """Process history records into signals.

        Returns (signals, last_included_record_id, records_remain).

        Signal-budget rules (Fix 1 + Fix 2):
        - Signal count budget: *remaining* reflects the caller's limit budget.
          If a record would exceed remaining AND prior signals already exist,
          defer it to the next fetch (cursor = last committed id).
          If the FIRST record alone exceeds *remaining* (e.g. a batch import
          with many messagesAdded), raise SourceError with a clear message so
          the operator knows to increase --limit.  This preserves the checkpoint
          (the cursor does not advance past the unprocessable record).
        - Byte budget: cumulative blob bytes across all signals in this call
          are capped at _INCREMENTAL_BLOB_BUDGET_BYTES (48 MiB).  When the
          budget is exceeded AND at least one record has already been committed,
          the current record is deferred (records_remain=True).  When the FIRST
          record alone exceeds the budget, it is included anyway (a single
          record must always make forward progress on the byte dimension).
        """
        signals: list[NormalizedSignal] = []
        last_id = base_cursor
        seen_message_ids: set[str] = set()
        batch_blob_bytes = 0

        for record in records:
            record_id = str(record.get("id", ""))
            if not record_id:
                continue

            record_signals = self._record_to_signals(
                client, record, seen_message_ids
            )

            # Measure blob bytes this record would add
            record_blob_bytes = sum(
                len(b.data)
                for s in record_signals
                for b in (s.blobs or ())
            )

            # Fix 2: byte-budget gate (only defer if we already have signals)
            over_byte_budget = (
                signals and
                batch_blob_bytes + record_blob_bytes > self._INCREMENTAL_BLOB_BUDGET_BYTES
            )
            if over_byte_budget:
                return signals, last_id, True

            # Signal-count gate
            if signals and len(signals) + len(record_signals) > remaining:
                # Prior signals already committed — defer this record
                return signals, last_id, True

            if not signals and len(record_signals) > remaining:
                # First record alone exceeds the limit budget.  This can happen
                # when a batch-import history entry has many messagesAdded.
                # Raise SourceError so the checkpoint is NOT advanced; the
                # operator must increase --limit to process this record.
                raise SourceError(
                    f"gmail history record {record_id!r} produces "
                    f"{len(record_signals)} signals but limit budget is "
                    f"{remaining}; increase --limit to at least "
                    f"{len(record_signals) + 1} to process this record"
                )

            if record_signals:
                signals.extend(record_signals)
                batch_blob_bytes += record_blob_bytes
            last_id = record_id

        return signals, last_id, False

    def _record_to_signals(
        self,
        client: "GoogleClient",
        record: dict,
        seen_ids: set[str],
    ) -> list[NormalizedSignal]:
        """Convert one history record to signals (new messages + change events).

        B3: when gmail.readonly scope is present, also fetches format=full
        and emits email.content alongside email.received/email.sent.
        """
        record_id = str(record.get("id", ""))
        now_utc = datetime.now(UTC)
        signals: list[NormalizedSignal] = []

        # B3: determine if full content is available
        full_content = False
        try:
            if client._creds.has_gmail_readonly_scope():
                full_content = True
        except Exception:
            pass

        for entry in record.get("messagesAdded", []):
            msg_stub = entry.get("message", {})
            msg_id = msg_stub.get("id", "")
            if not msg_id or msg_id in seen_ids:
                continue
            signals.extend(self._message_signals(client, msg_id, record_id, seen_ids, full_content))

        for entry in record.get("messagesDeleted", []):
            msg_stub = entry.get("message", {})
            msg_id = msg_stub.get("id", "")
            if not msg_id:
                continue
            # P1: change entries skip only DRAFT and CHAT (spec §5.2).
            # Deletions of TRASH or SPAM messages still produce email.deleted.
            msg_label_ids: list[str] = msg_stub.get("labelIds", [])
            if any(lbl in _CHANGE_SKIP_LABELS for lbl in msg_label_ids):
                continue
            ext_id = f"h{record_id}:{msg_id}:deleted"
            signals.append(NormalizedSignal(
                source=self.source,
                external_id=ext_id,
                kind="email.deleted",
                occurred_at=now_utc,
                subject=None,
                payload={
                    "message_id": msg_id,
                    "thread_id": msg_stub.get("threadId", ""),
                    "history_id": record_id,
                },
            ))

        for event_type, event_kind in [
            ("labelsAdded", "email.labels_added"),
            ("labelsRemoved", "email.labels_removed"),
        ]:
            for entry in record.get(event_type, []):
                msg_stub = entry.get("message", {})
                msg_id = msg_stub.get("id", "")
                # P1: change entries skip only DRAFT and CHAT (spec §5.2).
                # Label changes on TRASH or SPAM messages still produce signals.
                msg_label_ids = msg_stub.get("labelIds", [])
                if any(lbl in _CHANGE_SKIP_LABELS for lbl in msg_label_ids):
                    continue
                if not msg_id:
                    continue
                # Rescue: a message that arrived in SPAM / TRASH / as a DRAFT
                # was never captured; when it is moved out (or into INBOX /
                # SENT) and is no longer in a skipped label, capture it now.
                # Ingest de-duplicates by id, so a message captured before is
                # harmless; DRAFT and CHAT stay excluded (_SKIP_LABELS).
                moved = set(entry.get("labelIds", []))
                rescued = (moved & _RESCUE_FROM if event_type == "labelsRemoved"
                           else moved & _RESCUE_TO)
                if (rescued and msg_id not in seen_ids
                        and not any(lbl in _SKIP_LABELS for lbl in msg_label_ids)):
                    signals.extend(self._message_signals(
                        client, msg_id, record_id, seen_ids, full_content))
                changed_labels = [
                    lbl for lbl in entry.get("labelIds", [])
                    if lbl in _CHANGE_SIGNAL_LABELS
                ]
                if not changed_labels:
                    continue
                current_labels = [
                    lbl for lbl in msg_stub.get("labelIds", [])
                    if lbl in _CHANGE_SIGNAL_LABELS
                ]
                suffix = "added" if event_type == "labelsAdded" else "removed"
                ext_id = f"h{record_id}:{msg_id}:{suffix}"
                signals.append(NormalizedSignal(
                    source=self.source,
                    external_id=ext_id,
                    kind=event_kind,
                    occurred_at=now_utc,
                    subject=None,
                    payload={
                        "message_id": msg_id,
                        "thread_id": msg_stub.get("threadId", ""),
                        "history_id": record_id,
                        "labels": changed_labels,
                        "current_label_ids": current_labels,
                    },
                ))

        return signals

    def _message_signals(self, client: "GoogleClient", msg_id: str, record_id: str,
                         seen_ids: set[str], full_content: bool) -> list[NormalizedSignal]:
        """The metadata signal and, with gmail.readonly, the full-content
        signal (and, for a calendar invitation whose calendar parts the
        message document lacks, its ``email.calendar`` signal:
        olo.adapters.gmail_calendar) of one message — or nothing when it is
        gone (404) or sits in a skipped label.

        Only a 404 (deleted since the history entry) is skipped; any other
        SourceError (network, 403, 429) propagates and fails the batch, so the
        checkpoint never advances without the content blob.
        """
        msg = client.get_message_or_none(msg_id, _METADATA_HEADERS)
        if msg is None or any(lbl in _SKIP_LABELS for lbl in msg.get("labelIds", [])):
            return []
        sig = self._message_to_signal(msg, record_id)
        if sig is None:
            return []
        seen_ids.add(msg_id)
        out = [sig]
        if full_content:
            raw_full = client.get_message_full(msg_id)
            if raw_full:
                from olo.adapters.gmail_calendar import calendar_signal
                from olo.adapters.gmail_full import build_email_content_signal
                out.append(build_email_content_signal(self.source, raw_full, record_id))
                cal = calendar_signal(self.source, client, raw_full)
                if cal is not None:
                    out.append(cal)
            else:
                # Not found when its content was fetched (deleted between the two reads): the
                # recorded evidence that ends the wait for its content (olo.canonical, R3).
                out.append(NormalizedSignal(
                    source=self.source, external_id=f"u:{msg_id}",
                    kind="email.content_unavailable", occurred_at=sig.occurred_at,
                    subject=None, payload={"message_id": msg_id, "history_id": record_id,
                                           "reason": "not found when its content was fetched"}))
        return out

    def _message_to_signal(self, msg: Mapping, record_id: str) -> Optional[NormalizedSignal]:
        msg_id = msg.get("id", "")
        thread_id = msg.get("threadId", "")
        label_ids: list[str] = msg.get("labelIds", [])
        kind = "email.sent" if "SENT" in label_ids else "email.received"

        from olo.adapters.gmail_full import message_time
        occurred_at, stated = message_time(msg)

        payload_headers = msg.get("payload", {}).get("headers", [])
        hdrs = _extract_headers(payload_headers)
        subject = _decode_header_value(hdrs.get("subject", ""))

        payload: dict = {
            "message_id": msg_id,
            "thread_id": thread_id,
            "label_ids": label_ids,
            "size_estimate": msg.get("sizeEstimate", 0),
            "history_id": record_id,
            "headers": {
                "from": hdrs["from"],
                "to": hdrs["to"],
                "cc": hdrs["cc"],
                "subject": hdrs.get("subject", ""),
                "date": hdrs.get("date", ""),
                "message_id_header": hdrs.get("message_id_header", ""),
                "in_reply_to": hdrs.get("in_reply_to", ""),
            },
        }
        if not stated:
            payload["time_stated"] = False

        return NormalizedSignal(
            source=self.source,
            external_id=msg_id,
            kind=kind,
            occurred_at=occurred_at,
            subject=subject,
            payload=payload,
        )
