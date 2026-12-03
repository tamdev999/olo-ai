"""The executor process: one business, one OS identity, two Unix sockets.

Run as the executor's own OS user (never root, never the business agent's or
the ledger owner's user), from a root-owned copy of the ``olo`` package with
``python -I`` (``install.py``).  It refuses to start unless its store, outbox
and credential directories are its own and closed to group and others, its
socket directories are closed to others, and the ledger it reads can be
written by neither the executor nor any of its clients.

Two sockets, two roles, told apart by which socket a connection arrived on
and checked against the uid the kernel supplies (``SO_PEERCRED``):

* the **business** socket, for the business agent's uid: ``propose``,
  ``status`` and ``pending``.  Proposing authorizes nothing.
* the **operator** socket, for the operators' uids: ``status``, ``pending``,
  ``approve``, ``reject`` and ``execute``.

Every ledger fact an action depends on is read here, from the ledger
(``olo.db``, owned by the ledger owner's identity and readable by the
executor's group, never writable by it or its clients).  The recipient,
customer, Gmail thread and fingerprint of a proposal, the context an
operator reviews, and the fingerprint rechecked at approval and immediately
before execution all come from that read, never from a client.  The
operator's passphrase is checked against the executor's own verifier, the
approval names the exact action hash and expires, and each request executes
at most once.  A client's word about the ledger or an approval counts for
nothing.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import select
import signal
import socket
import sqlite3
import stat
import struct
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from olo.draft_action import (
    DraftRefused,
    customer_email,
    draft_proposal,
    ledger_basis,
    ledger_context,
)
from olo.executor import protocol, store
from olo.executor.outbox import (
    Effect,
    LocalOutbox,
    NotWritten,
    OutboxConflict,
    OutcomeUnknown,
)

BUSINESS, OPERATOR = "business", "operator"
# Unconfigured: Python's last-resort handler writes to stderr, which systemd keeps.
logger = logging.getLogger(__name__)

#: What each socket accepts.
_ROLE_OPS: dict[str, frozenset[type]] = {
    BUSINESS: frozenset({protocol.Propose, protocol.Status, protocol.Pending}),
    OPERATOR: frozenset(
        {
            protocol.Status,
            protocol.Pending,
            protocol.Approve,
            protocol.Reject,
            protocol.Execute,
            protocol.Reconcile,
        }
    ),
}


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
    gmail_account: str = ""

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
        api = account = ""
        if writer not in ("local", "gmail"):
            raise ValueError("draft_writer must be local or gmail")
        if writer == "gmail":
            from olo.executor.gmail_drafts import API, api_allowed

            api = gmail.get("api", API)
            if not raw.get("credential") or not api_allowed(api):
                raise ValueError(
                    "the gmail draft writer needs the executor's credential and Google's API"
                )
            account = protocol._text(
                gmail.get("account"), "gmail.account", protocol._EMAIL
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

        return GmailDrafts(cfg.credential, cfg.gmail_account, api=cfg.gmail_api)
    return LocalOutbox(cfg.outbox) if cfg.outbox else None


class Executor:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.db = store.connect(cfg.store)
        self.writer = _writer(cfg)
        self._handlers: dict[type, Callable[[Any, int], dict[str, Any]]] = {
            protocol.Propose: self._propose,
            protocol.Approve: self._approve,
            protocol.Reject: self._reject,
            protocol.Execute: self._execute,
            protocol.Reconcile: self._reconcile_request,
            protocol.Status: self._status,
            protocol.Pending: self._pending,
        }

    # ── the ledger, read now ─────────────────────────────────────────────
    def _read(self, fn: Callable[[sqlite3.Connection], Any]) -> Any:
        conn = open_ledger(self.cfg.ledger)
        try:
            return fn(conn)
        except sqlite3.Error as exc:
            raise LedgerUnavailable(f"the ledger cannot be read now: {exc}") from None
        finally:
            conn.close()

    def _drift(self, action: dict[str, Any]) -> Optional[str]:
        """Why the ledger no longer supports *action* (read now), or None when it does: the
        commitment's fingerprint must be the one proposed, and the recipient still the
        customer's one verified address."""

        def check(conn: sqlite3.Connection) -> Optional[str]:
            try:
                if ledger_basis(conn, action["commitment_id"]) != action["basis"]:
                    return ""
                if customer_email(conn, action["contact_id"]) != action["recipient"]:
                    return " (the customer's verified address changed)"
            except DraftRefused as exc:
                return f" ({exc})"
            return None

        return self._read(check)

    def _context(self, action: dict[str, Any]) -> dict[str, Any]:
        """What the operator is shown about the action's commitment, read from the ledger now
        (``context`` None: the commitment is gone, or ``ledger_error`` says why it was not read)."""

        def context(conn: sqlite3.Connection) -> Optional[dict[str, Any]]:
            try:
                return ledger_context(conn, action["commitment_id"])
            except DraftRefused:
                return None

        try:
            ctx = self._read(context)
        except LedgerUnavailable as exc:
            return {"context": None, "ledger_current": False, "ledger_error": str(exc)}
        return {
            "context": ctx,
            "ledger_current": ctx is not None
            and ctx["basis"] == action["basis"]
            and ctx["recipient"] == action["recipient"],
        }

    # ── one request ──────────────────────────────────────────────────────
    def handle(self, frame: bytes, peer_uid: int, role: str) -> dict[str, Any]:
        uids = self.cfg.allowed_uids if role == BUSINESS else self.cfg.operator_uids
        # A refusal the business side (or any peer) can repeat at will is logged once a minute.
        log = (
            store.refusal_event
            if role == BUSINESS or peer_uid not in uids
            else store.event
        )
        if peer_uid not in uids:
            log(self.db, "peer_refused", peer_uid=peer_uid, detail=role)
            return {
                "ok": False,
                "code": "peer_refused",
                "error": "peer not authorised for this business",
            }
        try:
            req = protocol.parse(frame)
        except protocol.ProtocolError as exc:
            log(self.db, "request_refused", peer_uid=peer_uid, detail=str(exc))
            return {"ok": False, "code": "bad_request", "error": f"refused: {exc}"}
        if type(req) not in _ROLE_OPS[role]:
            log(
                self.db,
                "request_refused",
                peer_uid=peer_uid,
                detail=f"{type(req).__name__.lower()} on the {role} socket",
            )
            return {
                "ok": False,
                "code": "not_permitted",
                "error": f"refused: {type(req).__name__.lower()} is not accepted from the {role}",
            }
        if req.business_id != self.cfg.business_id:
            log(
                self.db,
                "cross_business_refused",
                peer_uid=peer_uid,
                detail=req.business_id,
            )
            return {
                "ok": False,
                "code": "other_business",
                "error": "this executor serves another business",
            }
        self.db.execute("BEGIN IMMEDIATE")
        try:
            out = self._handlers[type(req)](req, peer_uid)
            self.db.execute("COMMIT")
        except LedgerUnavailable as exc:
            self.db.execute("ROLLBACK")
            store.event(
                self.db, "ledger_unavailable", peer_uid=peer_uid, detail=str(exc)
            )
            return {
                "ok": False,
                "code": "ledger_unavailable",
                "error": f"refused: {exc}",
            }
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return out

    def _refuse(
        self,
        request_id: str,
        peer_uid: int,
        code: str,
        why: str,
        *,
        final_from: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        if final_from:
            store.set_state(
                self.db,
                request_id,
                "refused",
                expect=final_from,
                result=f"refused: {why}",
            )
        store.event(
            self.db, "refused", request_id=request_id, peer_uid=peer_uid, detail=why
        )
        return {
            "ok": False,
            "code": code,
            "error": f"refused: {why}",
            "request_id": request_id,
        }

    def _operator(
        self, request_id: str, operator: str, passphrase: str, peer_uid: int
    ) -> Optional[dict[str, Any]]:
        """None when *operator*, deciding from *peer_uid*, may decide for this business, else
        the refusal."""
        if store.verify_operator(
            self.db, self.cfg.business_id, operator, passphrase, peer_uid=peer_uid
        ):
            return None
        store.event(
            self.db,
            "approval_denied",
            request_id=request_id,
            actor=operator,
            peer_uid=peer_uid,
        )
        return {
            "ok": False,
            "code": "denied",
            "error": "refused: operator not authorised",
            "request_id": request_id,
        }

    @staticmethod
    def _closed(row: sqlite3.Row) -> str:
        return f"state {row['state']}" + (f"; {row['result']}" if row["result"] else "")

    def _propose(self, req: protocol.Propose, peer_uid: int) -> dict[str, Any]:
        replaces = (
            self.db.execute(
                "SELECT 1 FROM requests WHERE state='proposed'"
                " AND json_extract(action_json, '$.commitment_id')=? LIMIT 1",
                (req.commitment_id,),
            ).fetchone()
            is not None
        )
        limit = store.proposal_limit(self.db, replaces=replaces)
        if limit:
            store.refusal_event(
                self.db, "proposal_limit", peer_uid=peer_uid, detail=limit
            )
            return {
                "ok": False,
                "code": "too_many_proposals",
                "error": f"refused: {limit}",
            }

        def proposal(conn: sqlite3.Connection) -> dict[str, Any]:
            return draft_proposal(
                conn, req.commitment_id, subject=req.subject, body=req.body
            )

        try:
            fields = self._read(proposal)
            if fields["business_id"] != self.cfg.business_id:
                raise DraftRefused("the ledger is bound to another business")
            draft = protocol.draft(fields)
        except (DraftRefused, protocol.ProtocolError) as exc:
            store.refusal_event(
                self.db, "request_refused", peer_uid=peer_uid, detail=f"ledger: {exc}"
            )
            return {"ok": False, "code": "ledger_refused", "error": f"refused: {exc}"}
        request_id = "req_" + secrets.token_hex(16)
        action = draft.action(request_id)
        digest = draft.action_hash(request_id)
        now = store._iso(store.now_utc())
        # A revision replaces what the operator has not approved yet: an approval is only ever
        # for the one revision it names.
        earlier = [
            r["request_id"]
            for r in self.db.execute(
                "SELECT request_id FROM requests WHERE state='proposed'"
                " AND json_extract(action_json, '$.commitment_id')=?",
                (draft.commitment_id,),
            )
        ]
        self.db.execute(
            "INSERT INTO requests (request_id, business_id, action_json, action_hash, basis, state,"
            " created_at, updated_at) VALUES (?,?,?,?,?,'proposed',?,?)",
            (
                request_id,
                draft.business_id,
                protocol.canonical_json(action),
                digest,
                draft.basis,
                now,
                now,
            ),
        )
        store.event(self.db, "proposed", request_id=request_id, peer_uid=peer_uid)
        for old in earlier:
            store.set_state(
                self.db,
                old,
                "superseded",
                expect=("proposed",),
                result=f"superseded by {request_id}",
            )
            store.event(
                self.db,
                "superseded",
                request_id=old,
                peer_uid=peer_uid,
                detail=request_id,
            )
        return {
            "ok": True,
            "request_id": request_id,
            "action_hash": digest,
            "action": action,
            "superseded": earlier,
        }

    def _approve(self, req: protocol.Approve, peer_uid: int) -> dict[str, Any]:
        row = store.get(self.db, req.request_id)
        if row is None:
            return self._refuse(
                req.request_id, peer_uid, "no_such_request", "no such request"
            )
        denied = self._operator(req.request_id, req.operator, req.passphrase, peer_uid)
        if denied:
            return denied
        if row["state"] != "proposed":
            return self._refuse(
                req.request_id,
                peer_uid,
                "not_awaiting_approval",
                f"not awaiting approval ({self._closed(row)})",
            )
        if req.action_hash != row["action_hash"]:
            return self._refuse(
                req.request_id,
                peer_uid,
                "different_action",
                "approval names a different action",
            )
        drift = self._drift(json.loads(row["action_json"]))
        if drift is not None:
            return self._refuse(
                req.request_id,
                peer_uid,
                "stale",
                f"ledger changed since the proposal{drift}",
                final_from=("proposed",),
            )
        at, until = store.approval_window(self.cfg.approval_ttl)
        store.set_state(
            self.db,
            req.request_id,
            "approved",
            expect=("proposed",),
            approved_by=req.operator,
            approved_at=at,
            expires_at=until,
        )
        store.event(
            self.db,
            "approved",
            request_id=req.request_id,
            actor=req.operator,
            peer_uid=peer_uid,
            detail=row["action_hash"],
        )
        return {"ok": True, "request_id": req.request_id, "expires_at": until}

    def _reject(self, req: protocol.Reject, peer_uid: int) -> dict[str, Any]:
        row = store.get(self.db, req.request_id)
        if row is None:
            return self._refuse(
                req.request_id, peer_uid, "no_such_request", "no such request"
            )
        denied = self._operator(req.request_id, req.operator, req.passphrase, peer_uid)
        if denied:
            return denied
        if not store.set_state(
            self.db,
            req.request_id,
            "rejected",
            expect=("proposed", "approved"),
            result=f"rejected by {req.operator}: {req.reason}",
        ):
            return self._refuse(
                req.request_id,
                peer_uid,
                "not_open",
                f"cannot be rejected ({self._closed(row)})",
            )
        store.event(
            self.db,
            "rejected",
            request_id=req.request_id,
            actor=req.operator,
            peer_uid=peer_uid,
            detail=req.reason,
        )
        return {"ok": True, "request_id": req.request_id, "state": "rejected"}

    def _execute(self, req: protocol.Execute, peer_uid: int) -> dict[str, Any]:
        row = store.get(self.db, req.request_id)
        if row is None:
            return self._refuse(
                req.request_id, peer_uid, "no_such_request", "no such request"
            )
        if row["state"] == "executed":
            store.event(
                self.db,
                "duplicate_execute",
                request_id=req.request_id,
                peer_uid=peer_uid,
            )
            return {
                "ok": True,
                "request_id": req.request_id,
                "draft_id": row["result"],
                "duplicate": True,
                "recovered": False,
            }
        if row["state"] not in ("approved", "claimed"):
            code = (
                row["state"]
                if row["state"] == "reconciliation_required"
                else "not_approved"
            )
            return self._refuse(
                req.request_id, peer_uid, code, f"not approved ({self._closed(row)})"
            )
        if self.writer is None:
            return self._refuse(
                req.request_id,
                peer_uid,
                "no_writer",
                "no draft writer configured (gmail.compose not granted)",
            )
        # 'claimed' means a draft may already exist: what the writer holds is settled first,
        # and only a draft that definitely does not exist is subject to the approval and the
        # ledger again (audit V4).
        if row["state"] == "claimed":
            settled = self._reconcile(row, peer_uid)
            if settled is not None:
                return settled
        live = ("approved", "claimed")
        if store.expired(row):
            return self._refuse(
                req.request_id, peer_uid, "expired", "approval expired", final_from=live
            )
        action = json.loads(row["action_json"])
        drift = self._drift(action)
        if drift is not None:
            return self._refuse(
                req.request_id,
                peer_uid,
                "stale",
                f"ledger changed since approval{drift}",
                final_from=live,
            )
        cannot = self.writer.refusal(action)
        if cannot:
            return self._refuse(
                req.request_id, peer_uid, "cannot_write", cannot, final_from=live
            )
        if row["state"] == "approved":
            store.set_state(self.db, req.request_id, "claimed", expect=("approved",))
            store.event(
                self.db, "claimed", request_id=req.request_id, peer_uid=peer_uid
            )
        return self._write(req.request_id, action, peer_uid)

    def _write(
        self, request_id: str, action: dict[str, Any], peer_uid: int
    ) -> dict[str, Any]:
        """The one create for a claimed request.  Its dispatch is committed first, so a create
        that may have made a draft is never repeated before ``find`` shows what exists."""
        store.event(
            self.db,
            "dispatched",
            request_id=request_id,
            peer_uid=peer_uid,
            detail=self.writer.name,
        )
        self.db.execute("COMMIT")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            effect = self.writer.create(request_id, action)
        except OutboxConflict as exc:
            return self._unreconciled(request_id, peer_uid, str(exc))
        except OutcomeUnknown as exc:
            store.event(
                self.db,
                "outcome_unknown",
                request_id=request_id,
                peer_uid=peer_uid,
                detail=str(exc),
            )
            row = store.get(self.db, request_id)
            return self._reconcile(row, peer_uid) or self._unreconciled(
                request_id, peer_uid, str(exc)
            )
        except (NotWritten, OSError) as exc:
            why = (
                str(exc)
                if isinstance(exc, NotWritten)
                else (f"{type(exc).__name__}: {exc.strerror or exc}")
            )
            store.event(
                self.db,
                "not_created" if isinstance(exc, NotWritten) else "write_failed",
                request_id=request_id,
                peer_uid=peer_uid,
                detail=why,
            )
            return {
                "ok": False,
                "code": "write_failed",
                "error": f"the draft write did not complete ({why}). Executing again first"
                " reads what the writer holds: the approved draft, complete, is recorded;"
                " with none, one is written while the approval stands",
                "request_id": request_id,
            }
        if effect.state != "valid":
            return self._unreconciled(
                request_id, peer_uid, f"{effect.state}: {effect.why}"
            )
        return self._executed(
            request_id,
            peer_uid,
            effect.draft_id,
            "adopted" if effect.adopted else "created",
        )

    def _reconcile(
        self, row: sqlite3.Row, peer_uid: Optional[int]
    ) -> Optional[dict[str, Any]]:
        """Settle a 'claimed' request from what the writer holds: the reply, or None when no
        draft exists (a write may then be authorised).  At a remote provider, a request whose
        every create was definitely refused has none to look for."""
        if not self.writer.absence_is_final and not self._dispatch_open(
            row["request_id"]
        ):
            return None
        effect = self._effect(row)
        if effect.state == "valid":
            return self._executed(
                row["request_id"], peer_uid, effect.draft_id, "recovered"
            )
        if effect.state == "absent":
            return None
        return self._unreconciled(
            row["request_id"], peer_uid, f"{effect.state}: {effect.why}"
        )

    def _executed(
        self, request_id: str, peer_uid: Optional[int], draft_id: str, how: str
    ) -> dict[str, Any]:
        if not store.set_state(
            self.db, request_id, "executed", expect=("claimed",), result=draft_id
        ):
            # Another execution of this request recorded its outcome first.
            row = store.get(self.db, request_id)
            store.event(
                self.db, "duplicate_execute", request_id=request_id, peer_uid=peer_uid
            )
            return {
                "ok": row["state"] == "executed",
                "request_id": request_id,
                "code": row["state"],
                "error": self._closed(row),
                "draft_id": row["result"],
                "duplicate": True,
                "recovered": False,
            }
        store.event(
            self.db, "executed", request_id=request_id, peer_uid=peer_uid, detail=how
        )
        return {
            "ok": True,
            "request_id": request_id,
            "draft_id": draft_id,
            "duplicate": False,
            "recovered": how == "recovered",
        }

    def _unreconciled(
        self, request_id: str, peer_uid: Optional[int], why: str
    ) -> dict[str, Any]:
        """The outbox holds something that is not the approved draft, or cannot be read: whether
        the draft exists is not known, so nothing is written, adopted or refused."""
        store.set_state(
            self.db,
            request_id,
            "reconciliation_required",
            expect=("claimed",),
            result=f"reconciliation required: {why}",
        )
        store.event(
            self.db,
            "reconciliation_required",
            request_id=request_id,
            peer_uid=peer_uid,
            detail=why,
        )
        return {
            "ok": False,
            "code": "reconciliation_required",
            "error": f"refused: the outbox does not show this request's approved draft ({why});"
            " nothing was written. An operator must inspect the outbox",
            "request_id": request_id,
        }

    def _dispatch_open(self, request_id: str) -> Optional[str]:
        """When the last create of *request_id* that may have made a draft was sent, or None:
        every dispatch not answered by a definite ``not_created``."""
        rows = self.db.execute(
            "SELECT event, at FROM events WHERE request_id=?"
            " AND event IN ('dispatched', 'not_created') ORDER BY id",
            (request_id,),
        ).fetchall()
        sent = [r["at"] for r in rows if r["event"] == "dispatched"]
        closed = sum(r["event"] == "not_created" for r in rows)
        return sent[-1] if len(sent) > closed else None

    def _effect(self, row: sqlite3.Row) -> Effect:
        """What the writer holds for *row*, where none found after a create that may have made
        a draft is not taken as none made (a remote draft may not be visible yet)."""
        effect = self.writer.find(
            row["request_id"], row["action_hash"], json.loads(row["action_json"])
        )
        if (
            effect.state == "absent"
            and not self.writer.absence_is_final
            and self._dispatch_open(row["request_id"])
        ):
            return Effect(
                "unknown",
                why="a create was sent and its outcome is not known; no draft of this"
                " request is visible yet",
            )
        return effect

    def reconcile(self) -> dict[str, int]:
        """At start: remove a killed writer's temporary files and settle every 'claimed' request
        from the writer, writing nothing (a request with no draft stays 'claimed')."""
        if self.writer is None:
            return {}
        counts = {"swept": self.writer.sweep()}
        claimed = self.db.execute(
            "SELECT * FROM requests WHERE state='claimed'"
        ).fetchall()
        for row in claimed:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                reply = self._reconcile(row, None)
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            key = (
                "pending"
                if reply is None
                else ("recovered" if reply["ok"] else reply["code"])
            )
            counts[key] = counts.get(key, 0) + 1
        return counts

    def _status(self, req: protocol.Status, peer_uid: int) -> dict[str, Any]:
        row = store.get(self.db, req.request_id)
        if row is None:
            return {
                "ok": False,
                "code": "no_such_request",
                "error": "no such request",
                "request_id": req.request_id,
            }
        history = [
            dict(e)
            for e in self.db.execute(
                "SELECT at, event, actor, detail FROM events WHERE request_id=? ORDER BY id",
                (req.request_id,),
            )
        ]
        action = json.loads(row["action_json"])
        return {
            "ok": True,
            **store.public(row),
            "action": action,
            **self._context(action),
            "history": history,
            **self._evidence(row),
        }

    def _evidence(self, row: sqlite3.Row) -> dict[str, Any]:
        """What the writer holds now for a request whose outcome is open, read only."""
        if (
            row["state"] not in ("claimed", "reconciliation_required")
            or self.writer is None
        ):
            return {}
        effect = self._effect(row)
        return {
            "evidence": {
                "outbox": effect.state,
                "why": effect.why,
                "writer": self.writer.name,
            }
        }

    def _reconcile_request(
        self, req: protocol.Reconcile, peer_uid: int
    ) -> dict[str, Any]:
        """An operator's look at a request whose outcome could not be determined: the outbox is
        read again and only what it verifies is recorded.  The approved draft, complete:
        ``executed``.  Nothing under its name: ``refused`` (the approval does not carry
        over; a new proposal is needed), never a new write.  Anything else: unchanged."""
        row = store.get(self.db, req.request_id)
        if row is None:
            return self._refuse(
                req.request_id, peer_uid, "no_such_request", "no such request"
            )
        denied = self._operator(req.request_id, req.operator, req.passphrase, peer_uid)
        if denied:
            return denied
        if row["state"] != "reconciliation_required" or self.writer is None:
            return self._refuse(
                req.request_id,
                peer_uid,
                "not_unresolved",
                f"nothing to reconcile ({self._closed(row)})",
            )
        effect = self.writer.find(
            req.request_id, row["action_hash"], json.loads(row["action_json"])
        )
        sent = self._dispatch_open(req.request_id)
        if (
            effect.state == "absent"
            and sent
            and store.now_utc() < datetime.fromisoformat(sent) + self.writer.settle
        ):
            effect = Effect(
                "unknown",
                why=f"no draft visible yet; a create was sent at {sent} and one may still"
                f" appear: reconcile again after {self.writer.settle} has passed",
            )
        evidence = {
            "outbox": effect.state,
            "why": effect.why,
            "writer": self.writer.name,
        }
        by = f"reconciled by {req.operator}"
        if effect.state == "valid":
            store.set_state(
                self.db,
                req.request_id,
                "executed",
                expect=("reconciliation_required",),
                result=effect.draft_id,
            )
            store.event(
                self.db,
                "executed",
                request_id=req.request_id,
                actor=req.operator,
                peer_uid=peer_uid,
                detail=f"{by}: the approved draft, verified",
            )
            return {
                "ok": True,
                "request_id": req.request_id,
                "state": "executed",
                "draft_id": effect.draft_id,
                "evidence": evidence,
            }
        if effect.state == "absent":
            why = (
                f"{by}: no draft exists under this request; the approval does not carry"
                " over, a new proposal is needed"
            )
            store.set_state(
                self.db,
                req.request_id,
                "refused",
                expect=("reconciliation_required",),
                result=f"refused: {why}",
            )
            store.event(
                self.db,
                "refused",
                request_id=req.request_id,
                actor=req.operator,
                peer_uid=peer_uid,
                detail=why,
            )
            return {
                "ok": True,
                "request_id": req.request_id,
                "state": "refused",
                "evidence": evidence,
            }
        store.event(
            self.db,
            "reconcile_unresolved",
            request_id=req.request_id,
            actor=req.operator,
            peer_uid=peer_uid,
            detail=f"{effect.state}: {effect.why}",
        )
        return {
            "ok": False,
            "code": "unresolved",
            "request_id": req.request_id,
            "error": f"refused: the outbox still does not show this request's approved"
            f" draft ({effect.state}: {effect.why}); nothing was recorded",
            "evidence": evidence,
        }

    def _pending(self, req: protocol.Pending, peer_uid: int) -> dict[str, Any]:
        marks = ",".join("?" * len(store.OPEN_STATES))
        rows = self.db.execute(
            f"SELECT * FROM requests WHERE state IN ({marks}) ORDER BY created_at",
            store.OPEN_STATES,
        ).fetchall()
        out = []
        for r in rows:
            action = json.loads(r["action_json"])
            out.append({**store.public(r), "action": action, **self._context(action)})
        return {"ok": True, "requests": out}


def _peer_uid(conn: socket.socket) -> int:
    creds = conn.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
    )
    return struct.unpack("3i", creds)[1]


#: Seconds a connection may take to deliver its one request, per role, and connections each role
#: may hold open at once (audit V2): a business client that connects and stalls is dropped, and
#: never holds up the operator's socket, which is served by the same loop.
DEADLINE = {BUSINESS: 2.0, OPERATOR: 10.0}
MAX_CONNECTIONS = {BUSINESS: 8, OPERATOR: 8}
#: Seconds a reply may take to leave; a client that does not read it loses it, nothing else.
SEND_TIMEOUT = 2.0


@dataclass
class _Conn:
    sock: socket.socket
    role: str
    deadline: float
    buf: bytearray = field(default_factory=bytearray)


class Server:
    """One loop over both listening sockets and every open connection, none of them blocking.

    A request is handled only once its newline arrives; a connection that ends
    or times out first is closed with nothing done.  A frame over
    ``protocol.MAX_FRAME`` is refused.  Any failure on one connection (reset,
    broken pipe, timeout, an error while handling it) closes that connection
    only, and the executor goes on serving: an outcome a client did not
    receive is in the store, for ``status`` or a repeated ``execute``.
    """

    def __init__(self, executor: Executor, listeners: dict[socket.socket, str]) -> None:
        self.executor = executor
        self.listeners = listeners
        self.conns: dict[socket.socket, _Conn] = {}
        for listener in listeners:
            listener.setblocking(False)

    def run(self, stop: Callable[[], bool] = lambda: False) -> None:
        while not stop():
            self.step(0.5)

    def step(self, wait: float) -> None:
        now = time.monotonic()
        for c in [c for c in self.conns.values() if c.deadline <= now]:
            self._close(c)
        if self.conns:
            wait = min(
                wait, max(0.0, min(c.deadline for c in self.conns.values()) - now)
            )
        ready, _, _ = select.select([*self.listeners, *self.conns], [], [], wait)
        for sock in ready:
            if sock in self.listeners:
                self._accept(sock)
            elif sock in self.conns:
                self._receive(self.conns[sock])

    def _accept(self, listener: socket.socket) -> None:
        try:
            sock, _ = listener.accept()
        except OSError:
            return
        role = self.listeners[listener]
        if sum(c.role == role for c in self.conns.values()) >= MAX_CONNECTIONS[role]:
            sock.close()
            return
        sock.setblocking(False)
        self.conns[sock] = _Conn(sock, role, time.monotonic() + DEADLINE[role])

    def _receive(self, c: _Conn) -> None:
        try:
            chunk = c.sock.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            self._close(c)
            return
        if not chunk:  # the client ended before its newline: nothing is done
            self._close(c)
            return
        c.buf += chunk
        if b"\n" in c.buf:
            self._answer(c, bytes(c.buf.split(b"\n", 1)[0]))
        elif len(c.buf) > protocol.MAX_FRAME:
            self._answer(c, bytes(c.buf))  # refused as too large

    def _answer(self, c: _Conn, frame: bytes) -> None:
        del self.conns[c.sock]
        try:
            try:
                reply = self.executor.handle(frame, _peer_uid(c.sock), c.role)
            except Exception:
                # Contained to this one request: its open transaction rolled back.
                logger.exception("olo executor: a request failed; it goes on serving")
                reply = {
                    "ok": False,
                    "code": "internal_error",
                    "error": "the executor could not finish this request; `status` shows what"
                    " it recorded (an execution may be left claimed, and is reconciled first)",
                }
            c.sock.settimeout(SEND_TIMEOUT)
            c.sock.sendall(json.dumps(reply).encode("utf-8") + b"\n")
        except OSError:
            pass  # the client left or does not read: the outcome is in the store
        finally:
            c.sock.close()

    def _close(self, c: _Conn) -> None:
        self.conns.pop(c.sock, None)
        c.sock.close()


def _listen(path: Path) -> socket.socket:
    if path.exists() and stat.S_ISSOCK(path.lstat().st_mode):
        path.unlink()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    path.chmod(
        0o666
    )  # who may connect is decided by the socket directory and SO_PEERCRED
    listener.listen(16)
    return listener


def serve(cfg: Config) -> None:
    executor = Executor(cfg)
    settled = executor.reconcile()
    roles = {_listen(cfg.socket): BUSINESS, _listen(cfg.operator_socket): OPERATOR}
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(
        f"olo executor for {cfg.business_id} serving the business on {cfg.socket}"
        f" and the operator on {cfg.operator_socket}"
        + (f"; reconciled at start: {settled}" if any(settled.values()) else ""),
        flush=True,
    )
    Server(executor, roles).run()


def main(argv: Optional[list[str]] = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 1:
        print("usage: olo executor <config.json>", file=sys.stderr)
        return 2
    cfg = Config.load(Path(args[0]))
    problems = self_check(cfg)
    if problems:
        for p in problems:
            print(f"olo executor: {p}", file=sys.stderr)
        return 2
    serve(cfg)
    return 0
