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
operator's passphrase is checked against the executor's own verifier (an
operator enrolled to be authenticated by its OS user has none: the peer uid
alone), the approval names the exact action hash and expires, and each request executes
at most once.  A client's word about the ledger or an approval counts for
nothing.
"""

from __future__ import annotations

import functools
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
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from olo.draft_action import (
    DraftRefused,
    Mailbox,
    customer_email,
    draft_proposal,
    ledger_basis,
    ledger_context,
    reply_drift,
)
from olo.executor import protocol, store
from olo.executor.outbox import (
    Effect,
    LocalOutbox,
    NotWritten,
    OutboxConflict,
    OutcomeUnknown,
    digest,
)

BUSINESS, OPERATOR = "business", "operator"
Reply = dict[str, Any]
#: Creates a remote provider may refuse definitely (nothing made) before the approval is spent:
#: a refusal is never retried on its own, and a create whose outcome is unknown never at all.
MAX_CREATE_ATTEMPTS = 3
#: States of a request that made a draft or may have: another for the same commitment and
#: ledger state is never made (audit B1).
_MAY_HOLD_DRAFT = (
    "executed",
    "claimed",
    "reconciliation_required",
    "closed_unresolved",
)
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
            protocol.Close,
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


@dataclass(frozen=True)
class Deferred:
    """Provider I/O a request needs, run off the socket loop: *job* touches no store; *finish*
    records its result in a transaction of its own and gives the reply.  *failed* is the
    result recorded if the job itself raises: what a crash at that point would leave
    (audit B5)."""

    request_id: str
    job: Callable[[], Any]
    finish: Callable[[Any], Reply]
    failed: Any

    def run(self) -> Any:
        """The job's result, or *failed* when it raised (logged)."""
        try:
            return self.job()
        except Exception:
            logger.exception("olo executor: a draft writer job failed")
            return self.failed


class Executor:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.db = store.connect(cfg.store)
        self.writer = _writer(cfg)
        #: The request whose provider I/O is running: one at a time (audit G2).
        self._busy = ""
        self._handlers: dict[type, Callable[[Any, int], dict[str, Any]]] = {
            protocol.Propose: self._propose,
            protocol.Approve: self._approve,
            protocol.Reject: self._reject,
            protocol.Execute: self._execute,
            protocol.Reconcile: self._reconcile_request,
            protocol.Close: self._close,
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
                moved = reply_drift(conn, action, mailbox=self.cfg.mailbox)
                if moved:
                    return f" ({moved})"
            except DraftRefused as exc:
                return f" ({exc})"
            return None

        return self._read(check)

    def _context(self, action: dict[str, Any]) -> dict[str, Any]:
        """What the operator is shown about the action's commitment, read from the ledger now
        (``context`` None: the commitment is gone, or ``ledger_error`` says why it was not read)."""

        def context(conn: sqlite3.Connection) -> tuple[Optional[dict[str, Any]], str]:
            try:
                ctx = ledger_context(conn, action["commitment_id"])
            except DraftRefused:
                return None, ""
            return ctx, reply_drift(conn, action, mailbox=self.cfg.mailbox) or ""

        try:
            ctx, moved = self._read(context)
        except LedgerUnavailable as exc:
            return {"context": None, "ledger_current": False, "ledger_error": str(exc)}
        # Current only when every check an approval makes holds now, the customer's email
        # the reply answers included (audit B10).
        return {
            "context": ctx,
            "source_drift": moved,
            "ledger_current": ctx is not None
            and ctx["basis"] == action["basis"]
            and ctx["recipient"] == action["recipient"]
            and not moved,
        }

    # ── one request ──────────────────────────────────────────────────────
    def handle(self, frame: bytes, peer_uid: int, role: str) -> Reply:
        """One request, to its reply; provider I/O it needs runs here, inline."""
        out = self.begin(frame, peer_uid, role)
        if isinstance(out, Deferred):
            return self.complete(out, out.run())
        return out

    def begin(self, frame: bytes, peer_uid: int, role: str) -> Reply | Deferred:
        """One request, to its reply or to the provider I/O it still needs (``Deferred``: run its
        job anywhere, then ``complete`` it here)."""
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
        try:
            return self._transaction(
                functools.partial(self._handlers[type(req)], req, peer_uid)
            )
        except LedgerUnavailable as exc:
            store.event(
                self.db, "ledger_unavailable", peer_uid=peer_uid, detail=str(exc)
            )
            return {
                "ok": False,
                "code": "ledger_unavailable",
                "error": f"refused: {exc}",
            }

    def complete(self, deferred: Deferred, result: Any) -> Reply:
        """Record what a deferred job found, and give the request's reply."""
        try:
            return self._transaction(functools.partial(deferred.finish, result))
        except LedgerUnavailable as exc:
            return {
                "ok": False,
                "code": "ledger_unavailable",
                "error": f"refused: {exc}",
            }
        finally:
            self._busy = ""

    def _transaction(self, fn: Callable[[], Any]) -> Any:
        busy = self._busy  # a handler that fails defers nothing
        self.db.execute("BEGIN IMMEDIATE")
        try:
            out = fn()
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            self._busy = busy
            raise
        return out

    def _defer(
        self,
        request_id: str,
        job: Callable[[], Any],
        finish: Callable[[Any], Reply],
        failed: Any,
    ) -> Deferred:
        self._busy = request_id
        return Deferred(request_id, job, finish, failed)

    def _busy_reply(self, request_id: str) -> Reply:
        return {
            "ok": False,
            "code": "writer_busy",
            "error": f"the draft writer is answering {self._busy} now; try again in a moment",
            "request_id": request_id,
        }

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

    def _beyond_reach(
        self, request_id: str, peer_uid: int, why: str, actor: str = ""
    ) -> dict[str, Any]:
        """An operator's decision the writer would carry outside this host, by an operator
        without the writer's grant here: refused, not final (another operator may decide)."""
        store.event(
            self.db,
            "refused",
            request_id=request_id,
            actor=actor,
            peer_uid=peer_uid,
            detail=why,
        )
        return {
            "ok": False,
            "code": "local_only",
            "error": f"refused: {why}",
            "request_id": request_id,
        }

    def _beyond(self, who: str, reach: list[store.Reach]) -> str:
        """Why *who* (an operator, or a uid's operators) may not authorise this writer's
        action, or ""."""
        grant, test = self.writer.grant, self.cfg.test_executor
        if any(r.allows(grant, test_executor=test) for r in reach):
            return ""
        if any(grant in r.grants for r in reach):
            return (
                f"{who} may authorise {grant} as a delegated operator, on a test executor"
                " only, and this executor is not one"
            )
        return f"{who} may not authorise {grant}: local drafts only"

    def _external_refusal(self, row: sqlite3.Row, peer_uid: int) -> str:
        """Why this execution may not reach the remote writer, or "": both the operator who
        approved it and the OS user executing it must hold the writer's grant here."""
        biz = self.cfg.business_id
        approver = row["approved_by"] or ""
        reach = store.operator_reach(self.db, biz, approver)
        return self._beyond(
            f"uid {peer_uid}'s operators", store.peer_reach(self.db, biz, peer_uid)
        ) or self._beyond(f"{approver}, who approved it,", [reach] if reach else [])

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
                conn,
                req.commitment_id,
                subject=req.subject,
                body=req.body,
                mailbox=self.cfg.mailbox,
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
        action_hash = draft.action_hash(request_id)
        cannot = self.writer.refusal(action) if self.writer is not None else ""
        if cannot:  # nothing an operator could approve here would be written (audit G8)
            store.refusal_event(
                self.db, "request_refused", peer_uid=peer_uid, detail=cannot
            )
            return {"ok": False, "code": "cannot_write", "error": f"refused: {cannot}"}
        # A draft for this commitment that exists, may exist or is approved is never joined by
        # a second (audit G1, B1).
        conflict = self._conflict(action, draft.basis, request_id)
        if conflict is not None:
            code, why = conflict
            store.refusal_event(
                self.db, "request_refused", peer_uid=peer_uid, detail=why
            )
            return {"ok": False, "code": code, "error": f"refused: {why}"}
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
                action_hash,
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
            "action_hash": action_hash,
            "action": action,
            "superseded": earlier,
            **self._earlier_view(draft.commitment_id, draft.basis, request_id),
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
        if self.writer is not None and self.writer.remote:
            reach = store.operator_reach(self.db, self.cfg.business_id, req.operator)
            beyond = self._beyond(req.operator, [reach] if reach else [])
            if beyond:
                return self._beyond_reach(
                    req.request_id, peer_uid, beyond, req.operator
                )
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
        action = json.loads(row["action_json"])
        drift = self._drift(action)
        if drift is not None:
            return self._refuse(
                req.request_id,
                peer_uid,
                "stale",
                f"ledger changed since the proposal{drift}",
                final_from=("proposed",),
            )
        conflict = self._conflict(action, row["basis"], req.request_id)
        if conflict is not None:
            return self._refuse(
                req.request_id, peer_uid, *conflict, final_from=("proposed",)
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

    def _execute(self, req: protocol.Execute, peer_uid: int) -> Reply:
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
                if row["state"] in ("reconciliation_required", "closed_unresolved")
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
        if self.writer.remote:
            beyond = self._external_refusal(row, peer_uid)
            if beyond:
                return self._beyond_reach(req.request_id, peer_uid, beyond)
        if self.writer.remote and self._busy:
            return self._busy_reply(req.request_id)
        # 'claimed' means a draft may already exist: what the writer holds is settled first,
        # and only a draft that definitely does not exist is subject to the approval and the
        # ledger again (audit V4).  At a remote provider, a create that may have made a draft
        # is only ever looked for, never sent again (audit G1, G6).
        if row["state"] == "claimed":
            if self.writer.remote and self._dispatch_open(req.request_id):
                return self._defer_lookup(row, self._settle_claimed, peer_uid)
            if not self.writer.remote:
                settled = self._reconcile_local(row, peer_uid)
                if settled is not None:
                    return settled
        return self._authorise_and_write(row, peer_uid)

    def _authorise_and_write(self, row: sqlite3.Row, peer_uid: int) -> Reply:
        """No draft of *row* can exist: the approval and the ledger are checked again, now."""
        request_id, live = row["request_id"], ("approved", "claimed")
        if store.expired(row):
            return self._refuse(
                request_id, peer_uid, "expired", "approval expired", final_from=live
            )
        action = json.loads(row["action_json"])
        drift = self._drift(action)
        if drift is not None:
            return self._refuse(
                request_id,
                peer_uid,
                "stale",
                f"ledger changed since approval{drift}",
                final_from=live,
            )
        cannot = self.writer.refusal(action)
        if cannot:
            return self._refuse(
                request_id, peer_uid, "cannot_write", cannot, final_from=live
            )
        conflict = self._conflict(action, row["basis"], request_id)
        if conflict is not None:
            return self._refuse(request_id, peer_uid, *conflict, final_from=live)
        if row["state"] == "approved":
            store.set_state(self.db, request_id, "claimed", expect=("approved",))
            store.event(self.db, "claimed", request_id=request_id, peer_uid=peer_uid)
        return self._write(request_id, action, peer_uid)

    def _write(self, request_id: str, action: dict[str, Any], peer_uid: int) -> Reply:
        """The one create for a claimed request.  Its dispatch is committed first, so a create
        that may have made a draft is never repeated before ``find`` shows what exists."""
        attempt = 1 + self._count(request_id, "dispatched")
        store.event(
            self.db,
            "dispatched",
            request_id=request_id,
            peer_uid=peer_uid,
            detail=f"{self.writer.name}, attempt {attempt}",
        )
        self.db.execute("COMMIT")
        self.db.execute("BEGIN IMMEDIATE")
        job = functools.partial(
            self._create, request_id, action, self._taken(request_id)
        )
        finish = functools.partial(self._record_create, request_id, peer_uid)
        # A create job that fails may have sent the create: its dispatch stays open, and only a
        # lookup follows (as after a crash).
        failed = ("write_failed", "the draft writer's job failed")
        if self.writer.remote:
            return self._defer(request_id, job, finish, failed)
        return finish(job())

    def _create(
        self, request_id: str, action: dict[str, Any], taken: frozenset[str]
    ) -> tuple[Any, ...]:
        """The writer's create and, when its outcome is unknown, one lookup.  Off the socket
        loop for a remote writer: no store access here (*taken*: ``_taken``, read before)."""
        writer = self.writer
        try:
            return ("effect", writer.create(request_id, action))
        except OutboxConflict as exc:
            return ("conflict", str(exc))
        except NotWritten as exc:
            return ("not_created", str(exc))
        except OutcomeUnknown as exc:
            return (
                "unknown",
                str(exc),
                self._find(request_id, digest(action), action, "", taken),
            )
        except OSError as exc:
            return ("write_failed", f"{type(exc).__name__}: {exc.strerror or exc}")
        except Exception as exc:  # a writer fault: the create may have been sent
            logger.exception("olo executor: the draft writer failed")
            return ("write_failed", type(exc).__name__)

    def _find(
        self,
        request_id: str,
        action_hash: str,
        action: dict[str, Any],
        draft_id: str,
        taken: frozenset[str],
    ) -> Effect:
        """The writer's lookup (off the socket loop for a remote writer); a fault is unknown."""
        try:
            return self.writer.find(
                request_id, action_hash, action, draft_id=draft_id, taken=taken
            )
        except Exception as exc:
            logger.exception("olo executor: the draft writer's lookup failed")
            return Effect("unknown", why=f"the lookup failed ({type(exc).__name__})")

    def _record_create(
        self, request_id: str, peer_uid: Optional[int], result: tuple[Any, ...]
    ) -> Reply:
        kind = result[0]
        if kind in ("effect", "unknown"):
            effect = result[1] if kind == "effect" else result[2]
            if kind == "unknown":
                store.event(
                    self.db,
                    "outcome_unknown",
                    request_id=request_id,
                    peer_uid=peer_uid,
                    detail=result[1],
                )
                self._looked_up(request_id, effect, peer_uid)
            self._remember(request_id, effect, peer_uid)
            if effect.state == "valid":
                how = "recovered" if kind == "unknown" else "created"
                how = "adopted" if effect.adopted else how
                return self._executed(request_id, peer_uid, effect.draft_id, how)
            return self._unreconciled(request_id, peer_uid, self._why(effect))
        if kind == "conflict":
            return self._unreconciled(request_id, peer_uid, result[1])
        if kind == "not_created":
            return self._not_created(request_id, peer_uid, result[1])
        store.event(
            self.db,
            "write_failed",
            request_id=request_id,
            peer_uid=peer_uid,
            detail=result[1],
        )
        then = (
            "anything else is left to an operator: a create that may have been sent is"
            " never sent again"
            if self.writer.remote
            else "with none, one is written while the approval stands"
        )
        return {
            "ok": False,
            "code": "write_failed",
            "error": f"the draft write did not complete ({result[1]}). Executing again first"
            f" reads what the writer holds: the approved draft, complete, is recorded; {then}",
            "request_id": request_id,
        }

    def _not_created(self, request_id: str, peer_uid: Optional[int], why: str) -> Reply:
        """A create the writer knows made nothing.  It may be tried again while the approval
        stands, ``MAX_CREATE_ATTEMPTS`` times in all (audit G6), never on its own."""
        store.event(
            self.db, "not_created", request_id=request_id, peer_uid=peer_uid, detail=why
        )
        attempts = self._count(request_id, "not_created")
        if attempts >= MAX_CREATE_ATTEMPTS:
            final = (
                f"the draft was refused {attempts} times ({why}); no draft was created, and"
                " a new proposal is needed"
            )
            store.set_state(
                self.db,
                request_id,
                "refused",
                expect=("claimed",),
                result=f"refused: {final}",
            )
            store.event(
                self.db,
                "refused",
                request_id=request_id,
                peer_uid=peer_uid,
                detail=final,
            )
            return {
                "ok": False,
                "code": "write_refused",
                "error": f"refused: {final}",
                "request_id": request_id,
            }
        left = MAX_CREATE_ATTEMPTS - attempts
        return {
            "ok": False,
            "code": "write_failed",
            "error": f"the draft was not created ({why}). It may be executed again {left} more"
            " time(s) while the approval stands",
            "request_id": request_id,
        }

    def _reconcile_local(
        self, row: sqlite3.Row, peer_uid: Optional[int]
    ) -> Optional[Reply]:
        """Settle a 'claimed' request from the local outbox, where absence is proof: the reply,
        or None when no draft exists (a write may then be authorised)."""
        effect = self.writer.find(
            row["request_id"], row["action_hash"], json.loads(row["action_json"])
        )
        if effect.state == "valid":
            return self._executed(
                row["request_id"], peer_uid, effect.draft_id, "recovered"
            )
        if effect.state == "absent" and self.writer.absence_is_final:
            self._absent(row["request_id"], peer_uid)
            return None
        return self._unreconciled(row["request_id"], peer_uid, self._why(effect))

    def _absent(
        self, request_id: str, peer_uid: Optional[int], actor: str = "", when: str = ""
    ) -> None:
        """The outbox, read directly, holds nothing under *request_id*, and the writer's
        absence is proof (``absence_is_final``: the local outbox, never Gmail): each of its
        creates still open made no draft, and is answered ``not_created`` (appended; its
        dispatch stays in the history).  Without this a request refused afterwards kept its
        commitment blocked for good (independent audit of batch 7)."""
        sent = self._count(request_id, "dispatched")
        for _ in range(sent - self._count(request_id, "not_created")):
            store.event(
                self.db,
                "not_created",
                request_id=request_id,
                actor=actor,
                peer_uid=peer_uid,
                detail=f"the {self.writer.name} outbox, read directly{when}, holds no draft"
                " under this request",
            )

    def _defer_lookup(
        self,
        row: sqlite3.Row,
        settle: Callable[[str, Optional[int], Effect], Reply],
        peer_uid: Optional[int],
    ) -> Deferred:
        request_id = row["request_id"]
        job = functools.partial(
            self._find,
            request_id,
            row["action_hash"],
            json.loads(row["action_json"]),
            self._known_draft(request_id),
            self._taken(request_id),
        )
        return self._defer(
            request_id,
            job,
            functools.partial(settle, request_id, peer_uid),
            Effect("unknown", why="the lookup failed"),
        )

    def _settle_claimed(
        self, request_id: str, peer_uid: Optional[int], effect: Effect
    ) -> Reply:
        """A claimed request whose create may have made a draft: the verified draft is
        recorded; anything else (none found included) is for an operator."""
        self._looked_up(request_id, effect, peer_uid)
        self._remember(request_id, effect, peer_uid)
        if effect.state == "valid":
            return self._executed(request_id, peer_uid, effect.draft_id, "recovered")
        return self._unreconciled(request_id, peer_uid, self._why(effect))

    def _why(self, effect: Effect) -> str:
        why = f"{effect.state}: {effect.why}" if effect.why else effect.state
        if effect.state == "absent" and not self.writer.absence_is_final:
            why += "; not found is not proof that no draft was made"
        return why

    def _executed(
        self, request_id: str, peer_uid: Optional[int], draft_id: str, how: str
    ) -> Reply:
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
    ) -> Reply:
        """The writer shows something that is not the approved draft, or nothing it can prove
        absent: whether the draft exists is not known, so nothing is written, adopted or
        refused."""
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
            "error": f"refused: the {self.writer.name} writer does not show this request's"
            f" approved draft ({why}); nothing more was written. An operator must reconcile it",
            "request_id": request_id,
        }

    # ── the remote outcome, kept apart from the state ────────────────────
    def _count(self, request_id: str, name: str) -> int:
        return self.db.execute(
            "SELECT COUNT(*) FROM events WHERE request_id=? AND event=?",
            (request_id, name),
        ).fetchone()[0]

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

    def _taken(self, request_id: str) -> frozenset[str]:
        """The drafts recorded for any other request: never this one's by content alone."""
        rows = self.db.execute(
            "SELECT result FROM requests WHERE request_id != ? AND state = 'executed'"
            " UNION SELECT detail FROM events WHERE request_id != ?"
            " AND event = 'draft_created'",
            (request_id, request_id),
        )
        return frozenset(r[0] for r in rows if r[0])

    def _known_draft(self, request_id: str) -> str:
        """The draft id the provider gave for this request, if it ever did."""
        row = self.db.execute(
            "SELECT detail FROM events WHERE request_id=? AND event='draft_created'"
            " ORDER BY id DESC LIMIT 1",
            (request_id,),
        ).fetchone()
        return row["detail"] if row else ""

    def _remember(
        self, request_id: str, effect: Effect, peer_uid: Optional[int]
    ) -> None:
        if (
            self.writer.remote
            and effect.draft_id
            and effect.draft_id != self._known_draft(request_id)
        ):
            store.event(
                self.db,
                "draft_created",
                request_id=request_id,
                peer_uid=peer_uid,
                detail=effect.draft_id,
            )

    def _looked_up(
        self,
        request_id: str,
        effect: Effect,
        peer_uid: Optional[int],
        actor: str = "",
    ) -> None:
        store.event(
            self.db,
            "looked_up",
            request_id=request_id,
            actor=actor,
            peer_uid=peer_uid,
            detail=json.dumps(
                {
                    "outbox": effect.state,
                    "why": effect.why,
                    "draft_id": effect.draft_id,
                    "writer": self.writer.name,
                }
            ),
        )

    def _remote(self, row: sqlite3.Row) -> dict[str, Any]:
        """What is known of the request's effect at the writer, from the journal alone."""
        request_id = row["request_id"]
        sent = self._count(request_id, "dispatched")
        refused = self._count(request_id, "not_created")
        known = self._known_draft(request_id)
        if row["state"] == "executed":
            return {"outcome": "created", "draft_id": row["result"], "verified": True}
        if known:
            return {
                "outcome": "created",
                "draft_id": known,
                "verified": False,
                "detail": "the provider made this draft; it does not match or cannot be"
                " read as the approved one now",
            }
        if sent == 0:
            return {"outcome": "none", "detail": "no create was sent"}
        if sent == refused:
            return {
                "outcome": "not_created",
                "detail": f"every create ({sent}) was refused before or by the provider",
            }
        return {
            "outcome": "unknown",
            "detail": f"a create was sent at {self._dispatch_open(request_id)} and its result"
            " is not known: a draft may exist",
        }

    def _earlier(self, commitment_id: str, request_id: str) -> list[dict[str, Any]]:
        """Every other request for this commitment that made a draft, may have made one, or is
        approved to make one, whatever its state now (audit B1): what the journal knows of each.
        ``was_unknown``: its outcome was unknown at some point, even if it is settled now."""
        out = []
        for r in self.db.execute(
            "SELECT * FROM requests WHERE json_extract(action_json, '$.commitment_id')=?"
            " AND request_id != ? ORDER BY created_at",
            (commitment_id, request_id),
        ):
            remote = self._remote(r)
            approved = r["state"] == "approved" and not store.expired(r)
            if not (
                approved
                or r["state"] in _MAY_HOLD_DRAFT
                or remote["outcome"] in ("unknown", "created")
            ):
                continue
            was_unknown = self.db.execute(
                "SELECT 1 FROM events WHERE request_id=? AND event IN"
                " ('outcome_unknown', 'reconciliation_required', 'closed_unresolved')"
                " LIMIT 1",
                (r["request_id"],),
            ).fetchone()
            out.append(
                {
                    "request_id": r["request_id"],
                    "state": r["state"],
                    "basis": r["basis"],
                    "outcome": remote["outcome"],
                    "draft_id": remote.get("draft_id", ""),
                    "verified": bool(remote.get("verified")),
                    "was_unknown": was_unknown is not None
                    or remote["outcome"] == "unknown",
                }
            )
        return out

    def _conflict(
        self, action: dict[str, Any], basis: str, request_id: str
    ) -> Optional[tuple[str, str]]:
        """Why a draft for *action* must not be made now, or None (audit B1): another request
        for its commitment is in flight, approved, or made (or may have made) a draft for the
        same ledger state.  Checked at proposal, approval and execution; nothing replaces a
        draft that exists or may exist (that is for a person, in the mailbox)."""
        for d in self._earlier(action["commitment_id"], request_id):
            rid, state = d["request_id"], d["state"]
            if state in ("claimed", "reconciliation_required"):
                return (
                    "outcome_unknown",
                    f"{rid} for this commitment is being executed or may already have made a"
                    " draft; an operator must settle or close it first",
                )
            if state == "approved":
                return (
                    "approval_pending",
                    f"{rid} for this commitment is approved and not executed yet; an operator"
                    " executes or rejects it first",
                )
            if d["basis"] != basis:
                continue  # a draft for an earlier state of the ledger: shown, not blocking
            if d["outcome"] == "created":
                return (
                    "draft_exists",
                    f"{rid} already made draft {d['draft_id']} for this commitment as the"
                    " ledger stands; a second draft is never made for the same request. Send,"
                    " edit or delete that one in the mailbox; a new message from the customer"
                    " allows a new reply",
                )
            return (
                "outcome_unknown",
                f"{rid} may already have made a draft for this commitment as the ledger"
                " stands (whether it did is not known); a second is never made. Reconcile"
                f" {rid}, or answer the customer in the mailbox yourself",
            )
        return None

    def _earlier_view(
        self, commitment_id: str, basis: str, request_id: str
    ) -> dict[str, Any]:
        """What the operator is shown of the other requests for this commitment
        (``same_ledger``: made for the ledger state this request was proposed on)."""
        earlier = self._earlier(commitment_id, request_id)
        return {
            "earlier_drafts": [
                {
                    **{k: v for k, v in d.items() if k != "basis"},
                    "same_ledger": d["basis"] == basis,
                }
                for d in earlier
            ],
            "earlier_unknown": [d["request_id"] for d in earlier if d["was_unknown"]],
        }

    # ── what an operator and the start do ────────────────────────────────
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
            if self.writer.remote and not self._dispatch_open(row["request_id"]):
                reply: Optional[Reply] = None
            elif self.writer.remote:
                lookup = self._defer_lookup(row, self._settle_claimed, None)
                reply = self.complete(lookup, lookup.run())
            else:
                reply = self._transaction(
                    functools.partial(self._reconcile_local, row, None)
                )
            key = (
                "pending"
                if reply is None
                else ("recovered" if reply["ok"] else reply["code"])
            )
            counts[key] = counts.get(key, 0) + 1
        if not self.writer.remote and self.writer.absence_is_final:
            # Refused with a create still open: one pass over the journal, not one per request.
            recorded = sum(
                self._transaction(functools.partial(self._recheck_refused, row))
                for row in self.db.execute(
                    "SELECT r.* FROM requests r JOIN (SELECT request_id FROM events"
                    " WHERE event IN ('dispatched', 'not_created') GROUP BY request_id"
                    " HAVING SUM(event = 'dispatched') > SUM(event = 'not_created'))"
                    " USING (request_id) WHERE r.state = 'refused'"
                ).fetchall()
            )
            if recorded:
                counts["absent_recorded"] = recorded
        return counts

    def _recheck_refused(self, row: sqlite3.Row) -> bool:
        """A store an earlier executor left (independent audit of batch 7): a local request
        refused after its outbox showed no draft, with no ``not_created`` recorded, so it kept
        its commitment blocked.  The outbox is read again now; only an absence seen now is
        recorded, and anything else there keeps the commitment blocked."""
        request_id = row["request_id"]
        if not self._dispatch_open(request_id):
            return False
        effect = self.writer.find(
            request_id, row["action_hash"], json.loads(row["action_json"])
        )
        if effect.state != "absent":
            return False
        self._absent(request_id, None, when=" at start")
        return True

    def _status(self, req: protocol.Status, peer_uid: int) -> Reply:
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
            "remote": self._remote(row),
            **self._earlier_view(action["commitment_id"], row["basis"], req.request_id),
            **self._evidence(row),
            # How this peer's own operators decide, so olo-operator asks for the right thing.
            "operator_auth": store.operator_auth(
                self.db, self.cfg.business_id, peer_uid
            ),
        }

    def _evidence(self, row: sqlite3.Row) -> dict[str, Any]:
        """What the writer holds for a request whose outcome is open: the local outbox read now;
        a remote writer's last lookup as recorded (``status`` never calls the provider, audit
        G2)."""
        if (
            row["state"]
            not in ("claimed", "reconciliation_required", "closed_unresolved")
            or self.writer is None
        ):
            return {}
        if not self.writer.remote:
            effect = self.writer.find(
                row["request_id"], row["action_hash"], json.loads(row["action_json"])
            )
            return {
                "evidence": {
                    "outbox": effect.state,
                    "why": effect.why,
                    "writer": self.writer.name,
                }
            }
        last = self.db.execute(
            "SELECT at, detail FROM events WHERE request_id=? AND event='looked_up'"
            " ORDER BY id DESC LIMIT 1",
            (row["request_id"],),
        ).fetchone()
        if last is None:
            return {}
        return {"evidence": {**json.loads(last["detail"]), "at": last["at"]}}

    def _reconcile_request(self, req: protocol.Reconcile, peer_uid: int) -> Reply:
        """An operator's look at a request whose outcome could not be determined: the writer is
        read again and only what it verifies is recorded.  The approved draft, complete:
        ``executed`` (also for a request closed earlier).  Nothing found: ``refused`` only
        where absence is proof (the local outbox); at a remote provider nothing is recorded,
        however long ago the create was (audit G1).  Never a new write."""
        row = store.get(self.db, req.request_id)
        if row is None:
            return self._refuse(
                req.request_id, peer_uid, "no_such_request", "no such request"
            )
        denied = self._operator(req.request_id, req.operator, req.passphrase, peer_uid)
        if denied:
            return denied
        if (
            row["state"] not in ("reconciliation_required", "closed_unresolved")
            or self.writer is None
        ):
            return self._refuse(
                req.request_id,
                peer_uid,
                "not_unresolved",
                f"nothing to reconcile ({self._closed(row)})",
            )
        settle = functools.partial(self._settle_reconcile, req.operator)
        if self.writer.remote:
            if self._busy:
                return self._busy_reply(req.request_id)
            return self._defer_lookup(row, settle, peer_uid)
        effect = self.writer.find(
            req.request_id, row["action_hash"], json.loads(row["action_json"])
        )
        return settle(req.request_id, peer_uid, effect)

    def _settle_reconcile(
        self, operator: str, request_id: str, peer_uid: Optional[int], effect: Effect
    ) -> Reply:
        row = store.get(self.db, request_id)
        was = row["state"]
        if was not in ("reconciliation_required", "closed_unresolved"):
            return self._refuse(
                request_id,
                peer_uid,
                "not_unresolved",
                f"nothing to reconcile ({self._closed(row)})",
            )
        self._looked_up(request_id, effect, peer_uid, actor=operator)
        self._remember(request_id, effect, peer_uid)
        evidence = {
            "outbox": effect.state,
            "why": effect.why,
            "writer": self.writer.name,
        }
        by = f"reconciled by {operator}"
        if effect.state == "valid":
            late = (
                "; found after the request was closed"
                if was != "reconciliation_required"
                else ""
            )
            store.set_state(
                self.db, request_id, "executed", expect=(was,), result=effect.draft_id
            )
            store.event(
                self.db,
                "executed",
                request_id=request_id,
                actor=operator,
                peer_uid=peer_uid,
                detail=f"{by}: the approved draft, verified{late}",
            )
            return {
                "ok": True,
                "request_id": request_id,
                "state": "executed",
                "draft_id": effect.draft_id,
                "evidence": evidence,
            }
        if (
            effect.state == "absent"
            and self.writer.absence_is_final
            and was == "reconciliation_required"
        ):
            why = (
                f"{by}: no draft exists under this request (the outbox is read directly);"
                " the approval does not carry over, a new proposal is needed"
            )
            self._absent(request_id, peer_uid, actor=operator)
            store.set_state(
                self.db,
                request_id,
                "refused",
                expect=(was,),
                result=f"refused: {why}",
            )
            store.event(
                self.db,
                "refused",
                request_id=request_id,
                actor=operator,
                peer_uid=peer_uid,
                detail=why,
            )
            return {
                "ok": True,
                "request_id": request_id,
                "state": "refused",
                "evidence": evidence,
            }
        store.event(
            self.db,
            "reconcile_unresolved",
            request_id=request_id,
            actor=operator,
            peer_uid=peer_uid,
            detail=self._why(effect),
        )
        return {
            "ok": False,
            "code": "unresolved",
            "request_id": request_id,
            "error": f"the {self.writer.name} writer still does not show this request's"
            f" approved draft ({self._why(effect)}); nothing was recorded",
            "evidence": evidence,
        }

    def _close(self, req: protocol.Close, peer_uid: int) -> Reply:
        """An operator ends an unresolved request: ``closed_unresolved``, which records that the
        remote outcome is unknown and never that no draft exists."""
        row = store.get(self.db, req.request_id)
        if row is None:
            return self._refuse(
                req.request_id, peer_uid, "no_such_request", "no such request"
            )
        denied = self._operator(req.request_id, req.operator, req.passphrase, peer_uid)
        if denied:
            return denied
        remote = self._remote(row)
        if not store.set_state(
            self.db,
            req.request_id,
            "closed_unresolved",
            expect=("reconciliation_required",),
            result=f"closed by {req.operator}: {req.reason}; {self._closing(row, remote)}",
        ):
            return self._refuse(
                req.request_id,
                peer_uid,
                "not_unresolved",
                f"only a request awaiting reconciliation can be closed ({self._closed(row)})",
            )
        store.event(
            self.db,
            "closed_unresolved",
            request_id=req.request_id,
            actor=req.operator,
            peer_uid=peer_uid,
            detail=req.reason,
        )
        return {
            "ok": True,
            "request_id": req.request_id,
            "state": "closed_unresolved",
            "remote": remote,
            "result": store.get(self.db, req.request_id)["result"],
        }

    def _closing(self, row: sqlite3.Row, remote: dict[str, Any]) -> str:
        """What a closed request's result keeps of its remote outcome and of why it was not
        settled (audit B2): a draft the provider made stays named, never "not known"."""
        if remote["outcome"] == "created":
            known = (
                f"the {self.writer.name} writer made draft {remote['draft_id']} for this request;"
                " it is not verified as the approved draft now"
            )
        elif remote["outcome"] in ("none", "not_created"):
            known = "no create made a draft (none was sent, or every one was refused)"
        else:
            known = "whether a draft exists is not known"
        return f"{known} (it was: {row['result']})" if row["result"] else known

    def _pending(self, req: protocol.Pending, peer_uid: int) -> Reply:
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


_INTERNAL_ERROR: Reply = {
    "ok": False,
    "code": "internal_error",
    "error": "the executor could not finish this request; `status` shows what"
    " it recorded (an execution may be left claimed, and is reconciled first)",
}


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

    A request that needs the remote provider (an operator's ``execute`` or
    ``reconcile``) hands that I/O to one worker thread, bounded by the
    writer's own budgets, and is answered when it ends; the loop meanwhile
    serves everyone else, and the store is only ever touched from the loop
    (audit G2).
    """

    def __init__(self, executor: Executor, listeners: dict[socket.socket, str]) -> None:
        self.executor = executor
        self.listeners = listeners
        self.conns: dict[socket.socket, _Conn] = {}
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="olo-writer")
        self.jobs: list[tuple[Future[Any], Deferred, socket.socket]] = []
        for listener in listeners:
            listener.setblocking(False)

    def run(self, stop: Callable[[], bool] = lambda: False) -> None:
        try:
            while not stop():
                self.step(0.5)
        finally:
            self.worker.shutdown(wait=True)
            self._finish_jobs()

    def step(self, wait: float) -> None:
        self._finish_jobs()
        if self.jobs:
            wait = min(wait, 0.05)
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
            out = self.executor.begin(frame, _peer_uid(c.sock), c.role)
        except Exception:
            # Contained to this one request: its open transaction rolled back.
            logger.exception("olo executor: a request failed; it goes on serving")
            out = _INTERNAL_ERROR
        if isinstance(out, Deferred):
            self.jobs.append((self.worker.submit(out.job), out, c.sock))
            return
        self._reply(c.sock, out)

    def _finish_jobs(self) -> None:
        """Record and answer every deferred job that has ended."""
        done = [j for j in self.jobs if j[0].done()]
        self.jobs = [j for j in self.jobs if j not in done]
        for future, deferred, sock in done:
            try:
                result = future.result()
            except BaseException:  # the job raised in the worker: its recorded fallback
                logger.exception("olo executor: a draft writer job failed")
                result = deferred.failed
            try:
                reply = self.executor.complete(deferred, result)
            except Exception:
                logger.exception("olo executor: a request failed; it goes on serving")
                reply = _INTERNAL_ERROR
            self._reply(sock, reply)

    @staticmethod
    def _reply(sock: socket.socket, reply: Reply) -> None:
        try:
            sock.settimeout(SEND_TIMEOUT)
            sock.sendall(json.dumps(reply).encode("utf-8") + b"\n")
        except OSError:
            pass  # the client left or does not read: the outcome is in the store
        finally:
            sock.close()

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
