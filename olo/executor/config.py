"""The executor's configuration and the checks it must pass before it serves.

``Config`` is ``executor.json``, parsed where it enters; ``self_check`` says why this process
must not serve (its identity, its private directories and credentials, its sockets, and a
ledger that only its owner can write); ``open_ledger`` is the read-only connection every
ledger fact comes from; ``writers`` builds the writer of each operation the config enables:
a draft reply always (the local outbox, or Gmail), and a Calendar move only when
``calendar`` names the business calendar and the executor's own credential for it.

Stdlib only: the executor runs from a root-owned copy of the ``olo`` package with ``python -I``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

from olo.draft_action import Mailbox
from olo.executor import protocol
from olo.executor.outbox import LocalOutbox
from olo.executor.scheduling import SchedulingRules


def _uids(raw: Any, what: str) -> frozenset[int]:
    if not raw or not all(isinstance(u, int) and u > 0 for u in raw):
        raise ValueError(f"{what} must list non-root uids")
    return frozenset(raw)


@dataclass(frozen=True)
class CalendarWriter:
    """The Calendar move writer: the account whose consent the credential holds, the
    calendars it may move events on (the account's own by default), and its own credential,
    a separate file and a separate consent from the Gmail one (ACTION_BOUNDARY §10.4)."""

    account: str
    calendars: frozenset[str]
    credential: Path
    api: str

    @classmethod
    def load(cls, raw: dict[str, Any]) -> Optional[CalendarWriter]:
        cal = raw.get("calendar")
        if cal is None:
            if "test_only_calendar_api" in raw:
                raise ValueError(
                    "test_only_calendar_api is only for the calendar writer"
                )
            return None
        from olo.executor.calendar_move import API
        from olo.executor.google_api import loopback_api

        if not isinstance(cal, dict) or set(cal) - {
            "account",
            "calendars",
            "credential",
        }:
            raise ValueError("calendar takes account, calendars and credential only")
        account = protocol._text(
            cal.get("account"), "calendar.account", protocol._EMAIL
        )
        calendars = cal.get("calendars", [account])
        if not isinstance(calendars, list) or not calendars:
            raise ValueError(
                "calendar.calendars must list the calendars moves are made on"
            )
        for c in calendars:
            protocol._text(c, "calendar.calendars", protocol.CALENDAR_ID)
        credential = Path(
            protocol._text(cal.get("credential"), "calendar.credential", max_len=4096)
        )
        if not credential.is_absolute():
            raise ValueError("calendar.credential must be an absolute path")
        api = raw.get("test_only_calendar_api", API)
        if api != API and not loopback_api(api):
            raise ValueError("test_only_calendar_api must be http://127.0.0.1:<port>")
        return cls(account, frozenset(calendars), credential, api)


@dataclass(frozen=True)
class Config:
    business_id: str
    allowed_uids: frozenset[int]  # the business agent's identity: the business socket
    operator_uids: frozenset[int]  # the operators' identities: the operator socket
    socket: Path
    operator_socket: Path
    ledger: Path  # olo.db, owned by the ledger owner's identity, read-only here
    store: Path
    outbox: Optional[Path]
    credential: Optional[Path]
    approval_ttl: timedelta
    #: Where an approved draft goes: "local" (the outbox; the default) or "gmail" (a draft in
    #: ``gmail_account``, through the executor's own credential), chosen explicitly.
    draft_writer: str = "local"
    gmail_api: str = ""
    #: The business mailbox, for either writer: its address, and the ingestion source of its
    #: mail (``gmail_<alias>``).  A reply goes in a customer's Gmail thread only when their
    #: email came from that source, addressed To that address alone (audit G4, B8).
    gmail_account: str = ""
    gmail_source: str = ""
    #: A test executor (a development or demonstration mailbox), where a delegated operator's
    #: reach counts.  Never set for a business's production executor: there, only operators
    #: who are not delegated authorise anything outside the host.
    test_executor: bool = False
    #: The Calendar move writer, or None: no move is proposed, approved or made.
    calendar: Optional[CalendarWriter] = None
    #: Whether this executor sends the reply confirming a move, approved with it
    #: (ACTION_BOUNDARY §11).  Only with the Gmail writer and the Calendar writer.
    send_confirmations: bool = False
    #: The business's scheduling rules (``olo.executor.scheduling``), or None: Olo then chooses
    #: no slot for a customer who asked for a period, and an operator answers them.
    scheduling: Optional[SchedulingRules] = None

    @property
    def mailbox(self) -> Optional[Mailbox]:
        if self.gmail_account and self.gmail_source:
            return Mailbox(self.gmail_account, self.gmail_source)
        return None

    @classmethod
    def load(cls, path: Path) -> Config:
        raw = json.loads(path.read_text(encoding="utf-8"))
        ttl = int(raw.get("approval_ttl_seconds", 900))
        if not 1 <= ttl <= 3600:
            raise ValueError("approval_ttl_seconds must be 1..3600")
        allowed = _uids(raw["allowed_uids"], "allowed_uids")
        operators = _uids(raw["operator_uids"], "operator_uids")
        if allowed & operators:
            raise ValueError("an operator uid cannot also be the business agent's uid")
        writer = raw.get("draft_writer", "local")
        gmail = raw.get("gmail") or {}
        api = account = source = ""
        if writer not in ("local", "gmail"):
            raise ValueError("draft_writer must be local or gmail")
        if not isinstance(gmail, dict) or set(gmail) - {"account", "source"}:
            raise ValueError("gmail takes account and source only: the API is Google's")
        if gmail.get("account") or writer == "gmail":
            account = protocol._text(
                gmail.get("account"), "gmail.account", protocol._EMAIL
            )
        if gmail.get("source"):
            source = protocol._text(gmail["source"], "gmail.source", protocol._SOURCE)
        if writer == "gmail":
            from olo.executor.gmail_drafts import API
            from olo.executor.google_api import loopback_api

            # A fake Gmail for tests is named under its own key, and only on the loopback.
            api = raw.get("test_only_gmail_api", API)
            if api != API and not loopback_api(api):
                raise ValueError("test_only_gmail_api must be http://127.0.0.1:<port>")
            if not raw.get("credential"):
                raise ValueError(
                    "the gmail draft writer needs the executor's credential"
                )
        elif "test_only_gmail_api" in raw:
            raise ValueError("test_only_gmail_api is only for the gmail draft writer")
        test_executor = raw.get("test_executor", False)
        if not isinstance(test_executor, bool):
            raise ValueError("test_executor must be true or false")
        sends = raw.get("send_confirmations", False)
        if not isinstance(sends, bool):
            raise ValueError("send_confirmations must be true or false")
        calendar = CalendarWriter.load(raw)
        if sends and (writer != "gmail" or calendar is None or not source):
            raise ValueError(
                "send_confirmations needs the gmail draft writer, gmail.source and calendar"
            )
        return cls(
            business_id=protocol._text(
                raw["business_id"], "business_id", protocol._BUSINESS
            ),
            allowed_uids=allowed,
            operator_uids=operators,
            socket=Path(raw["socket"]),
            operator_socket=Path(raw["operator_socket"]),
            ledger=Path(raw["ledger"]),
            store=Path(raw["store"]),
            outbox=Path(raw["outbox"]) if raw.get("outbox") else None,
            credential=Path(raw["credential"]) if raw.get("credential") else None,
            approval_ttl=timedelta(seconds=ttl),
            draft_writer=writer,
            gmail_api=api,
            gmail_account=account,
            gmail_source=source,
            test_executor=test_executor,
            calendar=calendar,
            send_confirmations=sends,
            scheduling=_scheduling(raw, calendar),
        )


def _scheduling(
    raw: dict[str, Any], calendar: Optional[CalendarWriter]
) -> Optional[SchedulingRules]:
    """The ``scheduling`` rules, which only a Calendar writer applies; None when absent."""
    if "scheduling" not in raw:
        return None
    if calendar is None:
        raise ValueError("scheduling needs the calendar writer")
    return SchedulingRules.load(raw["scheduling"])


class LedgerUnavailable(RuntimeError):
    """The ledger could not be read now; nothing was decided."""


def open_ledger(path: Path) -> sqlite3.Connection:
    """A read-only connection to the ledger (the executor never writes it, and cannot)."""
    try:
        conn = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10
        )
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1 FROM olo_bindings LIMIT 1").fetchall()
    except sqlite3.Error as exc:
        raise LedgerUnavailable(f"the ledger cannot be read now: {exc}") from None
    return conn


def _ledger_problems(cfg: Config, me: int) -> list[str]:
    """Why the ledger cannot be trusted as the authority, or []: every component of its path must
    belong to root or the ledger's owner, a distinct identity, and be writable by no one else."""
    found = []
    ledger = cfg.ledger.resolve()
    try:
        owner = ledger.stat().st_uid
    except OSError as exc:
        return [f"ledger {ledger}: {exc.strerror or exc}"]
    if owner in (0, me) or owner in cfg.allowed_uids | cfg.operator_uids:
        found.append(
            f"ledger {ledger} must belong to the ledger owner's own identity (uid {owner})"
        )
    # The -wal and -shm files hold the newest ledger pages and their index: as protected as the
    # database itself.
    journal = [p for p in (Path(f"{ledger}-wal"), Path(f"{ledger}-shm")) if p.exists()]
    for p in [*journal, ledger, *ledger.parents]:
        st = p.stat()
        if st.st_uid not in (0, owner):
            found.append(
                f"{p} belongs to uid {st.st_uid}, not root or the ledger owner"
            )
        if st.st_mode & 0o022 and not (
            stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX
        ):
            found.append(f"{p} is writable by group or others")
    if not found:
        try:
            conn = open_ledger(cfg.ledger)
        except LedgerUnavailable as exc:
            return [str(exc)]
        row = conn.execute(
            "SELECT value FROM olo_bindings WHERE name='business_id'"
        ).fetchone()
        conn.close()
        if row is None or row[0] != cfg.business_id:
            found.append(f"ledger {cfg.ledger} is not bound to {cfg.business_id}")
    return found


def _credentials(cfg: Config) -> list[tuple[str, Path]]:
    """Each credential the executor holds, named as its checks report it: the Gmail one
    when it is there, and the Calendar writer's, which must be."""
    found = []
    if cfg.credential and cfg.credential.exists():
        found.append(("credential", cfg.credential))
    if cfg.calendar is not None:
        found.append(("calendar credential", cfg.calendar.credential))
    return found


def self_check(cfg: Config) -> list[str]:
    """Why this process must not serve, or [] when it may."""
    me = os.geteuid()
    found = []
    if me == 0:
        found.append(
            "running as root: the executor needs its own unprivileged identity"
        )
    if me in cfg.allowed_uids | cfg.operator_uids:
        found.append(
            "running as a client uid: the executor must be a distinct identity"
        )
    private = [("store directory", cfg.store.parent)]
    if cfg.outbox:
        private.append(("outbox", cfg.outbox))
    if cfg.draft_writer == "gmail" and not (cfg.credential and cfg.credential.exists()):
        found.append(
            f"the gmail draft writer needs the executor's credential {cfg.credential}"
        )
    for what, credential in _credentials(cfg):
        if not credential.exists():
            found.append(f"the calendar writer needs its {what} {credential}")
            continue
        from olo.executor.google_api import credential_problems

        private += [(f"{what} directory", credential.parent), (what, credential)]
        found += credential_problems(credential, me)
    for what, path in private:
        st = path.stat()
        if st.st_uid != me or st.st_mode & 0o077:
            found.append(
                f"{what} {path} must be owned by uid {me} and closed to group and others"
            )
    for sock in (cfg.socket, cfg.operator_socket):
        st = sock.parent.stat()
        if st.st_uid != me or st.st_mode & 0o007:
            found.append(
                f"socket directory {sock.parent} must be owned by uid {me} and closed to others"
            )
    if cfg.socket.parent == cfg.operator_socket.parent:
        found.append("the business and operator sockets need separate directories")
    return found + _ledger_problems(cfg, me)


def writers(cfg: Config) -> dict[str, Any]:
    """The writer of each operation *cfg* enables: a draft reply (the local outbox unless Gmail
    is chosen explicitly; none without an outbox), and a Calendar move only when configured."""
    found: dict[str, Any] = {}
    if cfg.draft_writer == "gmail":
        from olo.executor.gmail_drafts import GmailDrafts

        found[protocol.OPERATION] = GmailDrafts(
            cfg.credential,
            cfg.gmail_account,
            source=cfg.gmail_source,
            api=cfg.gmail_api,
        )
    elif cfg.outbox:
        found[protocol.OPERATION] = LocalOutbox(cfg.outbox)
    if cfg.send_confirmations:
        from olo.executor.gmail_send import GmailSends

        found[protocol.SEND_OPERATION] = GmailSends(
            cfg.credential,
            cfg.gmail_account,
            source=cfg.gmail_source,
            api=cfg.gmail_api,
        )
    if cfg.calendar is not None:
        from olo.executor.calendar_move import CalendarMoves

        found[protocol.MOVE_OPERATION] = CalendarMoves(
            cfg.calendar.credential,
            cfg.calendar.account,
            calendars=cfg.calendar.calendars,
            api=cfg.calendar.api,
        )
    return found
