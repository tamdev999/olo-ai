"""A strict, offline fake of the Gmail API's draft operations, served on 127.0.0.1.

Shaped like the real API (https://developers.google.com/gmail/api/reference/rest/v1/
users.drafts) and no more capable:

- ``GET users/me/profile``; ``POST users/me/drafts`` (``{"message": {"raw", "threadId"?}}``
  only, base64url RFC 822); ``GET users/me/drafts`` (``maxResults`` 1..500, ``pageToken``,
  ``includeSpamTrash``; ``drafts`` omitted when there are none); ``GET users/me/drafts/{id}``
  (``format`` minimal, full, raw or metadata).  Bearer tokens only; 401 for an unknown
  token, 403 for one without a Gmail draft scope.
- No search: a ``q`` is refused (the writer must not depend on Gmail search, whose index
  is not documented to cover custom headers and lags).  Nothing sends: any ``.../send``
  call is recorded in ``sends`` and refused, and any other route is a 404.
- Threads as Gmail documents them: a draft joins the ``threadId`` it names only when it
  carries ``In-Reply-To`` and ``References`` and its subject matches; otherwise a new thread.
- The stored draft gains ``From: <mailbox>``.  Unknown JSON fields, bad base64 and
  unparseable messages are 400s.

Faults a test queues (``fail``) apply to the next matching call: an HTTP error before or
after the draft is created, a dropped connection before or after it is created (a lost
answer), or a malformed 200.  ``hide`` keeps newly created drafts out of lists and reads for
a number of list calls (delayed visibility).  ``put``, ``edit`` and ``delete`` change the
mailbox as a person in Gmail would (an edit there drops Olo's headers unless kept).
"""

from __future__ import annotations

import base64
import binascii
import email.policy
import json
import secrets
import threading
from dataclasses import dataclass, field
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
_DRAFT_SCOPES = {
    COMPOSE,
    "https://www.googleapis.com/auth/gmail.modify",
    "https://mail.google.com/",
}
_BASE = "/gmail/v1/users/me/"


@dataclass
class Draft:
    id: str
    message_id: str
    thread_id: str
    raw: bytes
    hidden_for: int = 0  # list calls it stays invisible for


@dataclass
class Fault:
    op: str  # "create", "list", "get", "profile"
    kind: str  # "status", "drop", "malformed"
    status: int = 0
    created: bool = False  # create: whether the draft is made before the fault


@dataclass
class FakeGmail:
    account: str
    drafts: dict[str, Draft] = field(default_factory=dict)
    threads: dict[str, str] = field(default_factory=dict)  # thread id -> subject
    tokens: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    sends: list[str] = field(default_factory=list)
    #: drafts.create calls made with another mailbox's token (``users/me`` is that mailbox).
    foreign_creates: list[str] = field(default_factory=list)
    faults: list[Fault] = field(default_factory=list)
    hide_next: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    # ── test controls ────────────────────────────────────────────────────
    def token(self, account: Optional[str] = None, scopes=(COMPOSE,)) -> str:
        t = "fake-" + secrets.token_hex(
            8
        )  # not a credential: only this fake accepts it
        self.tokens[t] = (account or self.account, frozenset(scopes))
        return t

    def fail(
        self, op: str, kind: str, status: int = 0, *, created: bool = False
    ) -> None:
        self.faults.append(Fault(op, kind, status, created))

    def hide(self, list_calls: int) -> None:
        """Drafts created from now are not listed or read for *list_calls* list calls."""
        self.hide_next = list_calls

    def put(self, raw: bytes, thread_id: str = "") -> str:
        """A draft made some other way (a person, another client), as Gmail stores it."""
        with self.lock:
            return self._store(raw, thread_id).id

    def edit(self, draft_id: str, raw: bytes) -> None:
        """drafts.update from Gmail's editor: a new message in the same draft."""
        with self.lock:
            d = self.drafts[draft_id]
            d.raw, d.message_id = self._stamped(raw), secrets.token_hex(8)

    def delete(self, draft_id: str) -> None:
        with self.lock:
            del self.drafts[draft_id]

    def creates(self) -> int:
        return sum(1 for c in self.calls if c == ("POST", _BASE + "drafts"))

    def visible(self) -> list[Draft]:
        return [d for d in self.drafts.values() if not d.hidden_for]

    # ── the mailbox ──────────────────────────────────────────────────────
    def _stamped(self, raw: bytes) -> bytes:
        return f"From: {self.account}\r\n".encode() + raw

    def _store(self, raw: bytes, thread_id: str) -> Draft:
        msg = BytesParser(policy=email.policy.default).parsebytes(raw)
        subject = str(msg["Subject"] or "")
        threaded = (
            thread_id in self.threads
            and msg["In-Reply-To"]
            and msg["References"]
            and subject.removeprefix("Re: ")
            == self.threads[thread_id].removeprefix("Re: ")
        )
        tid = thread_id if threaded else secrets.token_hex(8)
        self.threads.setdefault(tid, subject)
        d = Draft(
            "r" + str(secrets.randbelow(10**19)).zfill(19),
            secrets.token_hex(8),
            tid,
            self._stamped(raw),
            self.hide_next,
        )
        self.drafts[d.id] = d
        return d


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    protocol_version = "HTTP/1.1"

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")

    def do_PUT(self) -> None:
        self._serve("PUT")

    def do_DELETE(self) -> None:
        self._serve("DELETE")

    def _serve(self, method: str) -> None:
        fake = self.server.fake
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        with fake.lock:
            fake.calls.append((method, url.path))
            if url.path.endswith("/send"):
                fake.sends.append(url.path)
                return self._error(400, "FAILED_PRECONDITION", "this fake never sends")
            who = self._auth(fake)
            if who is None:
                return None
            route = self._route(method, url.path)
            if route is None:
                return self._error(404, "NOT_FOUND", "Requested entity was not found.")
            op, draft_id = route
            if who != fake.account:
                return self._other_mailbox(who, op)
            fault = next((f for f in fake.faults if f.op == op), None)
            if fault:
                fake.faults.remove(fault)
            if fault and fault.kind == "drop" and not fault.created:
                return self._drop()
            if fault and fault.kind == "status" and not fault.created:
                return self._error(fault.status, "UNAVAILABLE", "injected")
            reply = self._dispatch(fake, op, draft_id, parse_qs(url.query), body)
            if reply is None:
                return None
            if fault and fault.kind == "drop":
                return self._drop()
            if fault and fault.kind == "status":
                return self._error(
                    fault.status, "INTERNAL", "injected after the change"
                )
            if fault and fault.kind == "malformed":
                return self._send(200, b"<html>not json</html>")
            return self._json(200, reply)

    def _auth(self, fake: FakeGmail) -> Optional[str]:
        header = self.headers.get("Authorization", "")
        entry = (
            fake.tokens.get(header.removeprefix("Bearer "))
            if header.startswith("Bearer ")
            else None
        )
        if entry is None:
            self._error(
                401,
                "UNAUTHENTICATED",
                "Request had invalid authentication credentials.",
            )
            return None
        if not entry[1] & _DRAFT_SCOPES:
            self._error(
                403,
                "PERMISSION_DENIED",
                "Request had insufficient authentication scopes.",
            )
            return None
        return entry[0]

    @staticmethod
    def _route(method: str, path: str) -> Optional[tuple[str, str]]:
        if not path.startswith(_BASE):
            return None
        rest = path[len(_BASE) :]
        if (method, rest) == ("GET", "profile"):
            return "profile", ""
        if rest == "drafts" and method in ("GET", "POST"):
            return ("list" if method == "GET" else "create"), ""
        if method == "GET" and rest.startswith("drafts/") and "/" not in rest[7:]:
            return "get", rest[7:]
        return None

    def _other_mailbox(self, who: str, op: str) -> None:
        """Another account's (empty) mailbox: ``users/me`` is whoever the token is for."""
        if op == "create":
            self.server.fake.foreign_creates.append(who)
        reply = {
            "profile": {
                "emailAddress": who,
                "messagesTotal": 0,
                "threadsTotal": 0,
                "historyId": "1",
            },
            "list": {"resultSizeEstimate": 0},
            "create": {"id": "r0", "message": {"id": "0", "threadId": "0"}},
        }.get(op)
        if reply is None:
            return self._error(404, "NOT_FOUND", "Requested entity was not found.")
        return self._json(200, reply)

    def _dispatch(self, fake, op, draft_id, query, body) -> Optional[dict[str, Any]]:
        return {
            "profile": self._profile,
            "list": self._list,
            "get": self._get,
            "create": self._create,
        }[op](fake, draft_id, query, body)

    def _profile(self, fake, _id, query, _body):
        if query:
            return self._bad("profile takes no parameters")
        return {
            "emailAddress": fake.account,
            "messagesTotal": 0,
            "threadsTotal": 0,
            "historyId": "1",
        }

    def _list(self, fake, _id, query, _body):
        allowed = {"maxResults", "pageToken", "includeSpamTrash"}
        if set(query) - allowed:
            return self._bad(f"unsupported parameters: {sorted(set(query) - allowed)}")
        size = int(query.get("maxResults", ["100"])[0])
        if not 1 <= size <= 500:
            return self._bad("maxResults must be 1..500")
        for d in fake.drafts.values():  # visibility ages per list call
            d.hidden_for = max(0, d.hidden_for - 1)
        visible = sorted(fake.visible(), key=lambda d: d.id)
        start = int(query.get("pageToken", ["0"])[0])
        page = visible[start : start + size]
        out: dict[str, Any] = {"resultSizeEstimate": len(visible)}
        if page:
            out["drafts"] = [
                {"id": d.id, "message": {"id": d.message_id, "threadId": d.thread_id}}
                for d in page
            ]
        if start + size < len(visible):
            out["nextPageToken"] = str(start + size)
        return out

    def _get(self, fake, draft_id, query, _body):
        if set(query) - {"format"}:
            return self._bad("unsupported parameters")
        fmt = query.get("format", ["full"])[0]
        if fmt not in ("minimal", "full", "raw", "metadata"):
            return self._bad(f"Invalid value at 'format' ({fmt})")
        d = fake.drafts.get(draft_id)
        if d is None or d.hidden_for:
            self._error(404, "NOT_FOUND", "Requested entity was not found.")
            return None
        msg: dict[str, Any] = {
            "id": d.message_id,
            "threadId": d.thread_id,
            "labelIds": ["DRAFT"],
        }
        if fmt == "raw":
            msg["raw"] = base64.urlsafe_b64encode(d.raw).decode()
        elif fmt in ("metadata", "full"):
            parsed = BytesParser(policy=email.policy.compat32).parsebytes(d.raw)
            msg["payload"] = {
                "headers": [{"name": k, "value": v} for k, v in parsed.items()]
            }
        return {"id": d.id, "message": msg}

    def _create(self, fake, _id, query, body):
        if query or "json" not in (self.headers.get("Content-Type") or ""):
            return self._bad("drafts.create takes a JSON Draft")
        try:
            draft = json.loads(body)
            message = draft["message"]
            unknown = (set(draft) - {"message"}) | (set(message) - {"raw", "threadId"})
            raw = base64.urlsafe_b64decode(message["raw"] + "==")
        except (ValueError, KeyError, TypeError, binascii.Error):
            return self._bad("Invalid JSON payload received.")
        if unknown:
            return self._bad(
                f"Invalid JSON payload received. Unknown name {sorted(unknown)}"
            )
        if not raw.strip() or b"\r\n\r\n" not in raw:
            return self._bad("Invalid draft: not an RFC 822 message")
        d = fake._store(raw, message.get("threadId", ""))
        return {
            "id": d.id,
            "message": {
                "id": d.message_id,
                "threadId": d.thread_id,
                "labelIds": ["DRAFT"],
            },
        }

    # ── answers ──────────────────────────────────────────────────────────
    def _bad(self, why: str) -> None:
        self._error(400, "INVALID_ARGUMENT", why)

    def _error(self, status: int, kind: str, message: str) -> None:
        self._json(
            status, {"error": {"code": status, "message": message, "status": kind}}
        )

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json.dumps(obj).encode())

    def _send(self, status: int, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=UTF-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _drop(self) -> None:
        """The connection ends with no answer (the client cannot know what happened)."""
        self.close_connection = True
        self.connection.close()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    fake: FakeGmail


class FakeGmailServer:
    """``with FakeGmailServer(account) as gmail:`` the fake on a loopback port."""

    def __init__(self, account: str) -> None:
        self.fake = FakeGmail(account)
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.fake = self.fake
        self.api = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> FakeGmail:
        self._thread.start()
        return self.fake

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
