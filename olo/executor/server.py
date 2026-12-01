"""The executor process: one business, one OS identity, one Unix socket.

Run as the executor's own OS user (never root, never the business's user),
from a root-owned copy of this package with ``python -I`` (``install.py``).
It refuses to start unless its store, outbox and credential directories are
its own and closed to group and others, and its socket directory is closed
to others.

Per connection: the peer's uid comes from the kernel (``SO_PEERCRED``) and
must be one of the business's configured uids; then one request is parsed
(``protocol.parse``) and handled.  The executor itself checks everything an
execution depends on: the operator's passphrase against its own verifier,
the approval's expiry and single use, the action hash, the business, and the
ledger fingerprint it is given immediately before executing against the one
the operator approved.  A client's word that something was approved counts
for nothing.
"""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import sqlite3
import stat
import struct
import sys
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from olo.executor import protocol, store
from olo.executor.outbox import LocalOutbox


@dataclass(frozen=True)
class Config:
    business_id: str
    allowed_uids: frozenset[int]
    socket: Path
    store: Path
    outbox: Optional[Path]
    credential: Optional[Path]
    approval_ttl: timedelta

    @classmethod
    def load(cls, path: Path) -> Config:
        raw = json.loads(path.read_text(encoding="utf-8"))
        ttl = int(raw.get("approval_ttl_seconds", 900))
        if not 1 <= ttl <= 3600:
            raise ValueError("approval_ttl_seconds must be 1..3600")
        uids = raw["allowed_uids"]
        if not uids or not all(isinstance(u, int) and u > 0 for u in uids):
            raise ValueError("allowed_uids must list the business's non-root uids")
        return cls(
            business_id=protocol._text(
                raw["business_id"], "business_id", protocol._BUSINESS
            ),
            allowed_uids=frozenset(uids),
            socket=Path(raw["socket"]),
            store=Path(raw["store"]),
            outbox=Path(raw["outbox"]) if raw.get("outbox") else None,
            credential=Path(raw["credential"]) if raw.get("credential") else None,
            approval_ttl=timedelta(seconds=ttl),
        )


def self_check(cfg: Config) -> list[str]:
    """Why this process must not serve, or [] when it may."""
    me = os.geteuid()
    found = []
    if me == 0:
        found.append(
            "running as root: the executor needs its own unprivileged identity"
        )
    if me in cfg.allowed_uids:
        found.append(
            "running as a client uid: the executor must be a distinct identity"
        )
    private = [("store directory", cfg.store.parent)]
    if cfg.outbox:
        private.append(("outbox", cfg.outbox))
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
    sock_dir = cfg.socket.parent.stat()
    if sock_dir.st_uid != me or sock_dir.st_mode & 0o007:
        found.append(
            f"socket directory {cfg.socket.parent} must be owned by uid {me} and closed to others"
        )
    return found


class Executor:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.db = store.connect(cfg.store)
        self.outbox = LocalOutbox(cfg.outbox) if cfg.outbox else None
        self._handlers: dict[type, Callable[[Any, int], dict[str, Any]]] = {
            protocol.Propose: self._propose,
            protocol.Approve: self._approve,
            protocol.Reject: self._reject,
            protocol.Execute: self._execute,
            protocol.Status: self._status,
            protocol.Pending: self._pending,
        }

    # ── one request ──────────────────────────────────────────────────────
    def handle(self, frame: bytes, peer_uid: int) -> dict[str, Any]:
        if peer_uid not in self.cfg.allowed_uids:
            store.event(self.db, "peer_refused", peer_uid=peer_uid)
            return {
                "ok": False,
                "code": "peer_refused",
                "error": "peer not authorised for this business",
            }
        try:
            req = protocol.parse(frame)
        except protocol.ProtocolError as exc:
            store.event(self.db, "request_refused", peer_uid=peer_uid, detail=str(exc))
            return {"ok": False, "code": "bad_request", "error": f"refused: {exc}"}
        business = (
            req.draft.business_id
            if isinstance(req, protocol.Propose)
            else req.business_id
        )
        if business != self.cfg.business_id:
            store.event(
                self.db, "cross_business_refused", peer_uid=peer_uid, detail=business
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
        """None when *operator* may decide for this business, else the refusal."""
        if store.verify_operator(self.db, self.cfg.business_id, operator, passphrase):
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
        request_id = "req_" + secrets.token_hex(16)
        action = req.draft.action(request_id)
        digest = req.draft.action_hash(request_id)
        now = store._iso(store.now_utc())
        # A revision replaces what the operator has not approved yet: an approval is only ever
        # for the one revision it names.
        earlier = [
            r["request_id"]
            for r in self.db.execute(
                "SELECT request_id FROM requests WHERE state='proposed'"
                " AND json_extract(action_json, '$.commitment_id')=?",
                (req.draft.commitment_id,),
            )
        ]
        self.db.execute(
            "INSERT INTO requests (request_id, business_id, action_json, action_hash, basis, state,"
            " created_at, updated_at) VALUES (?,?,?,?,?,'proposed',?,?)",
            (
                request_id,
                req.draft.business_id,
                protocol.canonical_json(action),
                digest,
                req.draft.basis,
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
            }
        if row["state"] not in ("approved", "claimed"):
            return self._refuse(
                req.request_id,
                peer_uid,
                "not_approved",
                f"not approved ({self._closed(row)})",
            )
        live = ("approved", "claimed")
        if store.expired(row):
            return self._refuse(
                req.request_id, peer_uid, "expired", "approval expired", final_from=live
            )
        if req.basis != row["basis"]:
            return self._refuse(
                req.request_id,
                peer_uid,
                "stale",
                "ledger changed since approval",
                final_from=live,
            )
        if self.outbox is None:
            return self._refuse(
                req.request_id,
                peer_uid,
                "no_writer",
                "no draft writer configured (gmail.compose not granted)",
            )
        if row["state"] == "approved":
            store.set_state(self.db, req.request_id, "claimed", expect=("approved",))
            store.event(
                self.db, "claimed", request_id=req.request_id, peer_uid=peer_uid
            )
        # The claim is committed before the write, so an interruption leaves 'claimed' behind.
        self.db.execute("COMMIT")
        self.db.execute("BEGIN IMMEDIATE")
        draft_id = self.outbox.find(req.request_id)
        how = "adopted" if draft_id else "created"
        if draft_id is None:
            try:
                draft_id = self.outbox.create(
                    req.request_id, json.loads(row["action_json"])
                )
            except OSError as exc:
                store.event(
                    self.db,
                    "write_failed",
                    request_id=req.request_id,
                    peer_uid=peer_uid,
                    detail=f"{type(exc).__name__}: {exc.strerror or exc}",
                )
                return {
                    "ok": False,
                    "code": "write_failed",
                    "error": "the draft could not be written; the approval stands and"
                    " execution can be retried until it expires",
                    "request_id": req.request_id,
                }
        store.set_state(
            self.db, req.request_id, "executed", expect=("claimed",), result=draft_id
        )
        store.event(
            self.db,
            "executed",
            request_id=req.request_id,
            peer_uid=peer_uid,
            detail=how,
        )
        return {
            "ok": True,
            "request_id": req.request_id,
            "draft_id": draft_id,
            "duplicate": False,
        }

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
        return {
            "ok": True,
            **store.public(row),
            "action": json.loads(row["action_json"]),
            "history": history,
        }

    def _pending(self, req: protocol.Pending, peer_uid: int) -> dict[str, Any]:
        marks = ",".join("?" * len(store.OPEN_STATES))
        rows = self.db.execute(
            f"SELECT * FROM requests WHERE state IN ({marks}) ORDER BY created_at",
            store.OPEN_STATES,
        ).fetchall()
        return {
            "ok": True,
            "requests": [
                {**store.public(r), "action": json.loads(r["action_json"])}
                for r in rows
            ],
        }


def _peer_uid(conn: socket.socket) -> int:
    creds = conn.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
    )
    return struct.unpack("3i", creds)[1]


def _read_frame(conn: socket.socket) -> bytes:
    buf = b""
    while b"\n" not in buf and len(buf) <= protocol.MAX_FRAME:
        chunk = conn.recv(8192)
        if not chunk:
            break
        buf += chunk
    return buf.split(b"\n", 1)[0]


def serve(cfg: Config) -> None:
    executor = Executor(cfg)
    if cfg.socket.exists() and stat.S_ISSOCK(cfg.socket.lstat().st_mode):
        cfg.socket.unlink()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(cfg.socket))
    cfg.socket.chmod(
        0o666
    )  # who may connect is decided by the socket directory and SO_PEERCRED
    listener.listen(16)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"olo executor for {cfg.business_id} serving on {cfg.socket}", flush=True)
    while True:
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(10)
            try:
                reply = executor.handle(_read_frame(conn), _peer_uid(conn))
            except (OSError, TimeoutError):
                continue
            conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")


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
