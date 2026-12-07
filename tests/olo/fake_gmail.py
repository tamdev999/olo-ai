"""A strict, offline fake of the Gmail API's draft operations, served on 127.0.0.1.

Shaped like the real API (https://developers.google.com/gmail/api/reference/rest/v1/
users.drafts) and no more capable:

- ``GET users/me/profile``; ``POST users/me/drafts`` (``{"message": {"raw", "threadId"?}}``
  only, base64url RFC 822); ``GET users/me/drafts`` (``maxResults`` 1..500, an opaque
  ``pageToken``, ``includeSpamTrash``; ``drafts`` omitted when there are none);
  ``GET users/me/drafts/{id}`` (``format`` minimal, full, raw or metadata, ``metadataHeaders``
  with metadata only).  Bearer tokens only; 401 for an unknown token, 403 for one without a
  Gmail draft scope.  ``messages.get`` and ``threads.get`` need a read scope, as Google's
  reference says: a ``gmail.compose`` token is refused them with 403.
- No search: a ``q`` is refused (the writer must not depend on Gmail search, whose index
  is not documented to cover headers and lags).  Nothing sends unless a test sets
  ``allow_send``: any ``.../send`` call is recorded in ``sends`` and refused, and any other
  route is a 404.  With ``allow_send``, ``POST users/me/messages/send`` (``{"raw",
  "threadId"}``) sends, threading as a draft does; ``GET users/me/messages/{id}`` (``format``
  raw or minimal) and ``GET users/me/threads/{id}`` (``format=minimal``: the sent messages of
  the thread, with their labels) read what was sent.
- Threads as Gmail documents them: a draft joins the ``threadId`` it names only when its
  ``In-Reply-To`` names a message of that thread, it carries ``References`` and its subject
  matches; otherwise it starts a new thread.
- What is stored is re-serialised the way a provider may (``normalize``, on by default):
  ``From`` with a display name and ``Date`` are added, recipient domains lower-cased, the
  body re-encoded quoted-printable with CRLF line ends and a final line break.  With
  ``rewrite_message_id`` the provider's own Message-ID replaces the client's (whether Gmail
  keeps a client's is not verified offline).

Faults a test sets: ``fail`` (the next matching call: an HTTP error before or after the
change, a dropped connection before or after it, a malformed 200); ``hide`` (new drafts
unseen for a number of list calls); ``paging`` ("dup_ids": every page repeats the previous
page's last draft; "empty_loop": empty pages with fresh tokens forever; "repeat_token": the
same token forever); ``quota`` (calls left before 429 RESOURCE_EXHAUSTED); ``hold`` (seconds
each call of an op waits before it is served, unless ``release`` is set); ``misthread`` (a
create lands in a new thread whatever it asks).  ``put``, ``edit``, ``strip``, ``send`` and
``delete`` change the mailbox as a person in Gmail would.
"""

from __future__ import annotations

import base64
import binascii
import email.policy
import email.utils
import json
import re
import secrets
import sys
import threading
from dataclasses import dataclass, field
from email.message import EmailMessage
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
READONLY = "https://www.googleapis.com/auth/gmail.readonly"
#: The scopes Google documents for the sender's calls: ``gmail.compose`` sends but never reads a
#: message or thread (live, 2026-12-06: 403 "insufficient authentication scopes").
_OP_SCOPES = {
    "send": _DRAFT_SCOPES | {"https://www.googleapis.com/auth/gmail.send"},
    "message": (_DRAFT_SCOPES - {COMPOSE}) | {READONLY},
    "thread": (_DRAFT_SCOPES - {COMPOSE}) | {READONLY},
}
_BASE = "/gmail/v1/users/me/"
_PREFIX = re.compile(r"^\s*((re|fwd?)\s*:\s*)+", re.IGNORECASE)
_ADDRESS_HEADERS = ("to", "cc", "bcc")


def _hex_id() -> str:
    return secrets.token_hex(8)


def base_subject(subject: str) -> str:
    return " ".join(_PREFIX.sub("", subject).split()).casefold()


@dataclass
class Draft:
    id: str
    message_id: str  # Gmail's id of the draft's current message
    thread_id: str
    raw: bytes
    hidden_for: int = 0  # list calls it stays invisible for


@dataclass
class Sent:
    id: str
    thread_id: str
    raw: bytes
    labels: list[str] = field(default_factory=lambda: ["SENT"])


@dataclass
class Thread:
    subject: str
    message_ids: set[str] = field(default_factory=set)  # RFC Message-IDs in the thread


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
    threads: dict[str, Thread] = field(default_factory=dict)
    tokens: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    sends: list[str] = field(default_factory=list)
    allow_send: bool = False
    sent: dict[str, Sent] = field(default_factory=dict)
    sent_by_person: list[bytes] = field(default_factory=list)
    #: drafts.create calls made with another mailbox's token (``users/me`` is that mailbox).
    foreign_creates: list[str] = field(default_factory=list)
    faults: list[Fault] = field(default_factory=list)
    hide_next: int = 0
    normalize: bool = True
    rewrite_message_id: bool = False
    misthread: bool = False
    paging: str = ""
    quota: Optional[int] = None
    hold: dict[str, float] = field(default_factory=dict)
    arrived: list[str] = field(default_factory=list)  # ops received, before any hold
    release: threading.Event = field(default_factory=threading.Event)
    pages: dict[str, int] = field(default_factory=dict)  # page token -> first index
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

    def add_thread(self, thread_id: str, subject: str, *message_ids: str) -> None:
        """A conversation already in the mailbox (the customer's email and its history)."""
        with self.lock:
            self.threads[thread_id] = Thread(subject, set(message_ids))

    def put(self, raw: bytes, thread_id: str = "") -> str:
        """A draft made some other way (a person, another client), as Gmail stores it."""
        with self.lock:
            return self._store(raw, thread_id).id

    def edit(self, draft_id: str, raw: bytes) -> None:
        """drafts.update from Gmail's editor: a new message (and message id) in the same draft."""
        with self.lock:
            d = self.drafts[draft_id]
            d.raw, d.message_id = self._serialised(raw), _hex_id()

    def strip(self, draft_id: str, *names: str) -> None:
        """An edit in a client that drops these headers (custom ones, or the Message-ID)."""
        with self.lock:
            msg = BytesParser(policy=email.policy.default).parsebytes(
                self.drafts[draft_id].raw
            )
            for name in names:
                del msg[name]
            d = self.drafts[draft_id]
            d.raw, d.message_id = msg.as_bytes(policy=email.policy.SMTP), _hex_id()

    def send(self, draft_id: str) -> None:
        """A person sends the draft from Gmail: it leaves Drafts."""
        with self.lock:
            self.sent_by_person.append(self.drafts.pop(draft_id).raw)

    def delete(self, draft_id: str) -> None:
        with self.lock:
            del self.drafts[draft_id]

    def creates(self) -> int:
        return sum(1 for c in self.calls if c == ("POST", _BASE + "drafts"))

    def count(self, method: str, prefix: str) -> int:
        return sum(
            1 for m, p in self.calls if m == method and p.startswith(_BASE + prefix)
        )

    def visible(self) -> list[Draft]:
        return [d for d in self.drafts.values() if not d.hidden_for]

    # ── the mailbox ──────────────────────────────────────────────────────
    def _serialised(self, raw: bytes) -> bytes:
        """*raw* as the provider stores it."""
        msg = BytesParser(policy=email.policy.default).parsebytes(raw)
        if not self.normalize or msg.is_multipart():
            return raw if msg["From"] else f"From: {self.account}\r\n".encode() + raw
        try:
            body = msg.get_content()
        except (LookupError, KeyError, UnicodeError):
            return f"From: {self.account}\r\n".encode() + raw
        head = []
        if not msg["From"]:
            head.append(("From", f"Business Owner <{self.account}>"))
        head.append(("Date", email.utils.formatdate(localtime=False)))
        for name, value in msg.items():
            low = name.lower()
            if low.startswith("content-") or low == "mime-version":
                continue
            if low == "message-id" and self.rewrite_message_id:
                value = f"<CA{secrets.token_hex(12)}@mail.gmail.com>"
            if low in _ADDRESS_HEADERS:
                value = ", ".join(
                    _lower_domain(a) for a in str(value).split(",") if a.strip()
                )
            head.append((name, str(value)))
        if not body.endswith("\n"):
            body += "\n"
        part = EmailMessage(policy=email.policy.SMTP)
        part.set_content(body, subtype="plain", charset="utf-8", cte="quoted-printable")
        folded = "".join(email.policy.SMTP.fold(k, v) for k, v in head)
        return folded.encode("utf-8") + part.as_bytes()

    def _store(self, raw: bytes, thread_id: str) -> Draft:
        stored, tid = self._threaded(raw, thread_id)
        d = Draft(
            "r-" + str(secrets.randbelow(10**19)).zfill(19),
            _hex_id(),
            tid,
            stored,
            self.hide_next,
        )
        self.drafts[d.id] = d
        return d

    def _sent(self, raw: bytes, thread_id: str) -> Sent:
        stored, tid = self._threaded(raw, thread_id)
        m = Sent(_hex_id(), tid, stored)
        self.sent[m.id] = m
        return m

    def _threaded(self, raw: bytes, thread_id: str) -> tuple[bytes, str]:
        """*raw* as stored, and the thread Gmail puts it in."""
        stored = self._serialised(raw)
        msg = BytesParser(policy=email.policy.default).parsebytes(stored)
        subject = str(msg["Subject"] or "")
        replying_to = str(msg["In-Reply-To"] or "").split()
        thread = self.threads.get(thread_id)
        threaded = (
            not self.misthread
            and thread is not None
            and len(replying_to) == 1
            and replying_to[0] in thread.message_ids
            and bool(msg["References"])
            and base_subject(subject) == base_subject(thread.subject)
        )
        tid = thread_id if threaded else _hex_id()
        self.threads.setdefault(tid, Thread(subject))
        if msg["Message-ID"]:
            self.threads[tid].message_ids.add(str(msg["Message-ID"]).strip())
        return stored, tid


def _lower_domain(address: str) -> str:
    name, addr = email.utils.parseaddr(address.strip())
    local, _, domain = addr.rpartition("@")
    return email.utils.formataddr((name, f"{local}@{domain.lower()}"))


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
        route = self._route(method, url.path)
        with fake.lock:
            fake.arrived.append(route[0] if route else url.path)
        if route and fake.hold.get(route[0]):
            fake.release.wait(
                fake.hold[route[0]]
            )  # a slow provider; never under the lock
        with fake.lock:
            fake.calls.append((method, url.path))
            if url.path.endswith("/send"):
                fake.sends.append(url.path)
                if not (fake.allow_send and route and route[0] == "send"):
                    return self._error(
                        400, "FAILED_PRECONDITION", "this fake never sends"
                    )
            who = self._auth(fake, route[0] if route else "")
            if who is None:
                return None
            if route is None:
                return self._error(404, "NOT_FOUND", "Requested entity was not found.")
            op, draft_id = route
            if who != fake.account:
                return self._other_mailbox(who, op)
            if fake.quota is not None:
                if fake.quota <= 0:
                    return self._error(429, "RESOURCE_EXHAUSTED", "Quota exceeded")
                fake.quota -= 1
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

    def _auth(self, fake: FakeGmail, op: str) -> Optional[str]:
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
        if not entry[1] & _OP_SCOPES.get(op, _DRAFT_SCOPES):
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
        if (method, rest) == ("POST", "messages/send"):
            return "send", ""
        for prefix, op in (("messages/", "message"), ("threads/", "thread")):
            if (
                method == "GET"
                and rest.startswith(prefix)
                and "/" not in rest[len(prefix) :]
            ):
                return op, rest[len(prefix) :]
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
            "send": self._send_message,
            "message": self._message,
            "thread": self._thread,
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
        given = query.get("pageToken", [""])[0]
        if given and given not in fake.pages:
            return self._bad("Invalid pageToken")
        start = fake.pages.get(given, 0)
        if not given:  # visibility ages once per listing of the mailbox
            for d in fake.drafts.values():
                d.hidden_for = max(0, d.hidden_for - 1)
        visible = sorted(fake.visible(), key=lambda d: d.id)
        out: dict[str, Any] = {"resultSizeEstimate": len(visible)}
        if fake.paging == "empty_loop":
            nxt = "pt" + secrets.token_hex(6)
            fake.pages[nxt] = start
            return {**out, "nextPageToken": nxt}
        page = visible[start : start + size]
        if fake.paging == "dup_ids" and start:
            page = [visible[start - 1], *page]
        if page:
            out["drafts"] = [
                {"id": d.id, "message": {"id": d.message_id, "threadId": d.thread_id}}
                for d in page
            ]
        if start + size < len(visible) or fake.paging == "repeat_token":
            nxt = (
                "same" if fake.paging == "repeat_token" else "pt" + secrets.token_hex(6)
            )
            fake.pages[nxt] = start + size
            out["nextPageToken"] = nxt
        return out

    def _get(self, fake, draft_id, query, _body):
        if set(query) - {"format", "metadataHeaders"}:
            return self._bad("unsupported parameters")
        fmt = query.get("format", ["full"])[0]
        if fmt not in ("minimal", "full", "raw", "metadata"):
            return self._bad(f"Invalid value at 'format' ({fmt})")
        if "metadataHeaders" in query and fmt != "metadata":
            return self._bad("metadataHeaders is for format=metadata")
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
            wanted = {h.lower() for h in query.get("metadataHeaders", [])}
            msg["payload"] = {
                "headers": [
                    {"name": k, "value": v}
                    for k, v in parsed.items()
                    if not wanted or k.lower() in wanted
                ]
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

    def _send_message(self, fake, _id, query, body):
        if query or "json" not in (self.headers.get("Content-Type") or ""):
            return self._bad("messages.send takes a JSON Message")
        try:
            message = json.loads(body)
            unknown = set(message) - {"raw", "threadId"}
            raw = base64.urlsafe_b64decode(message["raw"] + "==")
        except (ValueError, KeyError, TypeError, binascii.Error):
            return self._bad("Invalid JSON payload received.")
        if unknown or not raw.strip() or b"\r\n\r\n" not in raw:
            return self._bad("Invalid message")
        m = fake._sent(raw, message.get("threadId", ""))
        return {"id": m.id, "threadId": m.thread_id, "labelIds": list(m.labels)}

    def _message(self, fake, message_id, query, _body):
        fmt = query.get("format", ["full"])[0]
        if set(query) - {"format"} or fmt not in ("minimal", "raw"):
            return self._bad("this fake reads messages as raw or minimal")
        m = fake.sent.get(message_id)
        if m is None:
            self._error(404, "NOT_FOUND", "Requested entity was not found.")
            return None
        out = {"id": m.id, "threadId": m.thread_id, "labelIds": list(m.labels)}
        if fmt == "raw":
            out["raw"] = base64.urlsafe_b64encode(m.raw).decode()
        return out

    def _thread(self, fake, thread_id, query, _body):
        if query.get("format") != ["minimal"] or set(query) != {"format"}:
            return self._bad("this fake reads threads as minimal only")
        if thread_id not in fake.threads:
            self._error(404, "NOT_FOUND", "Requested entity was not found.")
            return None
        ours = [m for m in fake.sent.values() if m.thread_id == thread_id]
        return {
            "id": thread_id,
            "messages": [
                {"id": m.id, "threadId": m.thread_id, "labelIds": list(m.labels)}
                for m in ours
            ],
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

    def handle_error(self, request, client_address) -> None:
        """A writer that hangs up at its deadline is expected; anything else is reported."""
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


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
        self.fake.release.set()
        self._server.shutdown()
        self._server.server_close()
