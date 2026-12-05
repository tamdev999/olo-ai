"""The executor's configuration and the checks it must pass before it serves.

``Config`` is ``executor.json``, parsed where it enters; ``self_check`` says why this process
must not serve (its identity, its private directories and credentials, its sockets, and a
ledger that only its owner can write); ``open_ledger`` is the read-only connection every
ledger fact comes from; ``writers`` builds the writer of each operation the config enables.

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


def _uids(raw: Any, what: str) -> frozenset[int]:
    if not raw or not all(isinstance(u, int) and u > 0 for u in raw):
        raise ValueError(f"{what} must list non-root uids")
    return frozenset(raw)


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
        )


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
    if cfg.credential and cfg.credential.exists():
        private += [
            ("credential directory", cfg.credential.parent),
            ("credential", cfg.credential),
        ]
        from olo.executor.google_api import credential_problems

        found += credential_problems(cfg.credential, me)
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


def _writer(cfg: Config) -> Optional[Any]:
    """The draft writer *cfg* selects: the local outbox unless Gmail is chosen explicitly."""
    if cfg.draft_writer == "gmail":
        from olo.executor.gmail_drafts import GmailDrafts

        return GmailDrafts(
            cfg.credential,
            cfg.gmail_account,
            source=cfg.gmail_source,
            api=cfg.gmail_api,
        )
    return LocalOutbox(cfg.outbox) if cfg.outbox else None
