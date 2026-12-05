"""The executor's Gmail draft writer: the approved reply as a draft in the business's mailbox.

Selected by ``draft_writer: gmail`` with the executor's own ``gmail.compose`` grant (see
docs/olo/m4/ACTION_BOUNDARY.md §9); verified offline against ``tests/olo/fake_gmail.py`` and
live on the accept test executor (docs/olo/m4/EXTRACTION_ACTIVATION.md §7.12).  The executor (``olo.executor.server``) is the only
caller and runs it off its socket loop; the business agent has no route to it and no
credential.

Four Gmail API calls and nothing else (``_ROUTES``); none sends mail::

    GET  /gmail/v1/users/me/profile          the credential's mailbox: must be the business's
    POST /gmail/v1/users/me/drafts           users.drafts.create, {"message": {"raw", "threadId"?}}
    GET  /gmail/v1/users/me/drafts           users.drafts.list, paged, never with a query
    GET  /gmail/v1/users/me/drafts/{id}      users.drafts.get, format=metadata or raw

The draft is one ``text/plain; charset="utf-8"`` part of exactly the approved body, ``To``
the approved recipient alone, with the approved subject, and for a reply in the customer's
thread the approved ``In-Reply-To`` and ``References`` (and ``threadId`` in the request).
Its ``Message-ID`` is an opaque hash of the request id and action hash at the business's own
domain, as any mail client writes one.  Gmail replaces it with its own (seen live,
docs/olo/m4/EXTRACTION_ACTIVATION.md §7.12), so it identifies a draft only at a provider that
keeps it.  No other header of Olo's is added, so a draft a person sends from Gmail carries no
internal identifier (independent audit G7).

Verification is semantic, not byte-for-byte (audit G3): Gmail re-serialises what it stores
(it adds ``From``, ``Date``, may re-encode the body or fold headers).  A draft counts only
when its decoded recipient (domain compared case-insensitively), subject, threading
headers and body (line ends normalised, trailing line breaks not counted) are the
approved ones, with no other recipient and the business's mailbox as sender.

Remote ambiguity.  Gmail has no idempotency key: a create whose answer was lost may have
made a draft.  ``create`` raises ``NotWritten`` only where Google documents the request as
not processed (no connection, the credential or mailbox check failing before the request,
or HTTP 400, 401, 403 or 429); everything else that is not a draft id (408, other 4xx, 5xx,
no or garbled answer) is ``OutcomeUnknown`` (audit G6).  ``find`` reads a draft id the
provider gave earlier directly; without one it lists drafts (no search query: Gmail's
index is not documented to cover headers, and lags) and reads each one, within a time and
request budget, skipping ids listed twice and stopping on a repeated page token (audit G5).
The request's draft is the one draft that is exactly the approved action (in the customer's
thread, for a reply) and is not recorded for another request, or that carries its
Message-ID; two such drafts are ``invalid``, never a choice.  Not found is never proof of
not made (``absence_is_final`` is False); a spent budget is ``unknown``, never ``absent``
(audit G2).

Standard library only: the executor runs from a root-owned copy with ``python -I``.
"""

from __future__ import annotations

import base64
import binascii
import email.header
import email.policy
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
import urllib.parse
from datetime import UTC, datetime
from email.parser import BytesParser
from pathlib import Path
from typing import Any, Optional

from olo.executor.outbox import Effect, NotWritten, OutcomeUnknown, digest

API = "https://gmail.googleapis.com"
SCOPE = "https://www.googleapis.com/auth/gmail.compose"
#: Drafts listed per page, and pages at most, when looking for a request's draft.  Each listed
#: draft is read once more, so a lookup's call budget (``LOOKUP_CALLS``) bounds how many
#: drafts it can examine: a mailbox with more is ``unknown``, never "absent".
PAGE = 25
MAX_PAGES = 10
#: One create (with its checks and read-back), and one lookup: wall-clock seconds and calls.
#: Both together stay under the operator client's 30 s.  The deadline is enforced on each
#: call as a whole, however slowly an answer trickles in (audit B4).
CREATE_SECONDS, CREATE_CALLS = 12.0, 6
LOOKUP_SECONDS, LOOKUP_CALLS = 15.0, 60
CALL_TIMEOUT = 8.0
#: Seconds between the calls of one operation: at most 10 calls a second, about 50 Gmail quota
#: units (a drafts.list or drafts.get costs 5), a fifth of Gmail's per-user rate (audit B4).
#: The per-user quota is shared with everything else that uses the mailbox (ingestion
#: included): a 429 is then a definite refusal for a create, and ``unknown`` for a lookup.
MIN_INTERVAL = 0.1
MAX_RESPONSE = 4 * 1024 * 1024
#: drafts.create answers Google documents as "not processed": nothing was created.
DEFINITE_REFUSALS = frozenset({400, 401, 403, 429})

#: (method, route) -> path under /gmail/v1/users/me/.  Nothing else can be called.
_ROUTES = {
    ("GET", "profile"): "profile",
    ("POST", "drafts"): "drafts",
    ("GET", "drafts"): "drafts",
    ("GET", "draft"): "drafts/{id}",
}
_DRAFT_ID = re.compile(r"[A-Za-z0-9_-]{1,256}")
_LOOPBACK = re.compile(r"http://127\.0\.0\.1:([0-9]{1,5})")


def loopback_api(api: str) -> bool:
    """A loopback fake's address (offline tests only; the executor accepts one only from its
    explicit ``test_only_gmail_api`` setting)."""
    m = _LOOPBACK.fullmatch(api)
    return bool(m) and 1 <= int(m.group(1)) <= 65535


class _Unsent(Exception):
    """No byte of the request left this host."""


class _NoAnswer(Exception):
    """The request may have reached the provider; no complete answer came back."""


class _Unclear(Exception):
    """What the mailbox holds could not be read now."""


class _Budget:
    """What one operation may spend: a wall-clock deadline and a number of calls, at most one
    call every ``MIN_INTERVAL`` seconds."""

    def __init__(self, seconds: float, calls: int) -> None:
        self.deadline, self.calls = time.monotonic() + seconds, calls
        self.last = float("-inf")

    def spend(self) -> float:
        """One call, paced: its socket timeout (never past the deadline), or _Unsent when
        spent."""
        pause = max(0.0, self.last + MIN_INTERVAL - time.monotonic())
        if self.calls <= 0 or self.left() - pause < 0.5:
            raise _Unsent("this operation's time or request budget is spent")
        time.sleep(pause)
        self.calls -= 1
        self.last = time.monotonic()
        return min(CALL_TIMEOUT, self.left())

    def left(self) -> float:
        return self.deadline - time.monotonic()


def _cut(sock: Optional[socket.socket]) -> None:
    """End a call that ran past its operation's deadline: its reads fail at once."""
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # already closed


# ── the credential's path ────────────────────────────────────────────────────


def credential_problems(credential: Path, me: int) -> list[str]:
    """Why *credential* could be swapped or read by someone other than the executor (uid *me*),
    or [].  The path is walked as written, one component at a time with ``lstat``: no link is
    followed or resolved (audit G8, B11).  No component may be a symbolic link; every directory
    above the credential's own belongs to root or the executor and is writable by no one else
    (a sticky directory excepted); its directory and the file itself belong to the executor
    and are closed to group and others.  The credential is read only once this is []."""
    if not credential.is_absolute() or ".." in credential.parts:
        return [f"the credential path {credential} must be absolute, without '..'"]
    found: list[str] = []
    current = Path(credential.anchor)
    for depth, part in enumerate(credential.parts):
        current = current / part if depth else current
        try:
            st = os.lstat(current)
        except OSError as exc:
            return found + [f"{current} cannot be examined ({exc.strerror})"]
        if stat.S_ISLNK(st.st_mode):
            return found + [f"{current}, on the credential's path, is a symbolic link"]
        if current == credential:
            if not stat.S_ISREG(st.st_mode) or st.st_uid != me or st.st_mode & 0o077:
                found.append(
                    f"the credential {current} must be a regular file of uid {me}, closed"
                    " to group and others"
                )
        elif not stat.S_ISDIR(st.st_mode):
            found.append(f"{current}, on the credential's path, is not a directory")
        elif current == credential.parent:
            if st.st_uid != me or st.st_mode & 0o077:
                found.append(
                    f"the credential directory {current} must belong to uid {me}, closed to"
                    " group and others"
                )
        else:
            if st.st_uid not in (0, me):
                found.append(
                    f"{current}, above the credential, belongs to uid {st.st_uid}"
                )
            if st.st_mode & 0o022 and not st.st_mode & stat.S_ISVTX:
                found.append(
                    f"{current}, above the credential, is writable by group or others"
                )
    return found


# ── the message ──────────────────────────────────────────────────────────────


def message_id(key: str, action_hash: str, account: str) -> str:
    """The draft's Message-ID: opaque, unique to the request and action, at the mailbox's
    domain (nothing in it names Olo, the request or the action)."""
    token = hashlib.sha256(f"{key}\n{action_hash}".encode()).hexdigest()[:40]
    return f"<{token}@{account.rsplit('@', 1)[1].lower()}>"


def _threading(action: dict[str, Any]) -> tuple[str, list[str]]:
    reply = action.get("reply") or {}
    if reply.get("mode") != "thread":
        return "", []
    return reply["in_reply_to"], list(reply["references"])


def message_bytes(
    key: str, action: dict[str, Any], action_hash: str, account: str
) -> bytes:
    """The draft as RFC 5322 bytes: exactly the approved recipient, subject, threading and body."""
    subject = email.header.Header(action["subject"], "utf-8", maxlinelen=76).encode(
        linesep="\r\n"
    )
    body = action["body"].replace("\n", "\r\n").encode("utf-8")
    encoded = base64.encodebytes(body).decode("ascii").replace("\n", "\r\n")
    in_reply_to, refs = _threading(action)
    head = [
        ("MIME-Version", "1.0"),
        ("Message-ID", message_id(key, action_hash, account)),
        ("To", action["recipient"]),
        ("Subject", subject),
    ]
    if (
        in_reply_to
    ):  # protocol.reply validated each token: no space, bracket or line break
        head += [("In-Reply-To", in_reply_to), ("References", "\r\n ".join(refs))]
    head += [
        ("Content-Type", 'text/plain; charset="utf-8"'),
        ("Content-Transfer-Encoding", "base64"),
    ]
    return ("".join(f"{k}: {v}\r\n" for k, v in head) + "\r\n" + encoded).encode(
        "ascii"
    )


def _same_address(found: str, approved: str) -> bool:
    """The local part exactly, the domain case-insensitively (RFC 5321 §2.4)."""
    f_local, _, f_domain = found.rpartition("@")
    a_local, _, a_domain = approved.rpartition("@")
    return f_local == a_local and f_domain.casefold() == a_domain.casefold()


#: Headers that send the draft, or the customer's answer to it, anywhere else (audit B7).  Olo
#: writes none of them, so a draft with one is not the approved draft.
_REDIRECTING = frozenset(
    {
        "reply-to",
        "mail-reply-to",
        "mail-followup-to",
        "disposition-notification-to",
        "return-receipt-to",
        "errors-to",
        "apparently-to",
    }
)


def _same_text(found: str, approved: str) -> bool:
    """The body as compared: line ends as CRLF or LF, and the final line break a MIME encoder
    adds to a text without one; every other character, trailing blank lines and whitespace
    included, counts (audit B7)."""
    f, a = found.replace("\r\n", "\n"), approved.replace("\r\n", "\n")
    return f == a or (f == a + "\n" and not a.endswith("\n"))


def _header_problem(msg: Any, account: str) -> str:
    """Why the draft's headers route it, or replies to it, other than as approved, or "".
    Provider headers (``Date``, a ``From`` display name, folding) do not matter."""
    names = {str(n).lower() for n in msg.keys()}
    odd = sorted(n for n in names if n in _REDIRECTING or n.startswith("resent-"))
    if odd:
        return f"the draft carries {', '.join(odd)}, which Olo never writes"
    for name in ("From", "Sender"):
        values = msg.get_all(name) or []
        if len(values) > 1:
            return f"the draft has {len(values)} {name} headers"
        addresses = [a.addr_spec for v in values for a in v.addresses]
        if any(not _same_address(a, account) for a in addresses):
            return "the draft is from another mailbox"
    return ""


def _tokens(msg: Any, name: str) -> list[str]:
    values = msg.get_all(name) or []
    return [t for v in values for t in str(v).split()]


def mismatch(raw: bytes, action: dict[str, Any], account: str) -> str:
    """Why the draft *raw* is not the approved *action*, or "".  Its Message-ID is not
    compared: Gmail writes its own."""
    msg = BytesParser(policy=email.policy.default).parsebytes(raw)
    if msg.is_multipart() or msg.get_content_type() != "text/plain":
        return f"the draft is {msg.get_content_type()}, not one text/plain part"
    for name in ("To", "Subject"):
        if len(msg.get_all(name) or []) != 1:
            return f"the draft does not have exactly one {name} header"
    if msg.get_all("Cc") or msg.get_all("Bcc"):
        return "the draft has other recipients (Cc or Bcc)"
    to = [a.addr_spec for a in msg["To"].addresses]
    if len(to) != 1 or not _same_address(to[0], action["recipient"]):
        return "the draft's recipients are not exactly the approved one"
    routed = _header_problem(msg, account)
    if routed:
        return routed
    if str(msg["Subject"]) != action["subject"]:
        return "the draft's subject is not the approved one"
    in_reply_to, refs = _threading(action)
    if _tokens(msg, "In-Reply-To") != ([in_reply_to] if in_reply_to else []):
        return "the draft's In-Reply-To is not the approved one"
    if _tokens(msg, "References") != refs:
        return "the draft's References are not the approved ones"
    try:
        body = msg.get_content()
    except (LookupError, UnicodeError, KeyError, AttributeError):
        return "the draft's body is not readable text"
    if not isinstance(body, str) or not _same_text(body, action["body"]):
        return "the draft's body is not the approved one"
    return ""


# ── the writer ───────────────────────────────────────────────────────────────


class GmailDrafts:
    """The Gmail draft writer of one business's executor."""

    name = "gmail"
    absence_is_final = False
    remote = True
    #: What an operator must be enrolled to authorise for this writer (``store.GRANTS``).
    grant = "gmail.draft"

    def __init__(
        self, credential: Path, account: str, *, source: str = "", api: str = API
    ) -> None:
        if api != API and not loopback_api(api):
            raise ValueError(f"the Gmail API must be {API}")
        self.credential, self.account, self.source = credential, account, source
        url = urllib.parse.urlsplit(api)
        self._https, self._host, self._port = (
            url.scheme == "https",
            url.hostname,
            url.port,
        )

    # ── the writer contract ──────────────────────────────────────────────
    def refusal(self, action: dict[str, Any]) -> str:
        reply = action.get("reply")
        if not isinstance(reply, dict):
            return (
                "this request was recorded before replies were bound to the customer's"
                " email; propose it again"
            )
        if reply.get("mode") != "thread":
            return ""
        if not self.source:
            return (
                "the executor does not know which ingested mailbox is the business's"
                " (gmail.source), so it cannot reply in the customer's thread"
            )
        if reply.get("source") != self.source:
            return (
                f"the customer's email came from mailbox source {reply.get('source')!r},"
                f" not this executor's ({self.source!r})"
            )
        return ""

    def sweep(self) -> int:
        return 0

    def create(self, key: str, action: dict[str, Any]) -> Effect:
        """``users.drafts.create`` once, then the created draft read back and checked."""
        budget = _Budget(CREATE_SECONDS, CREATE_CALLS)
        action_hash = digest(action)
        raw = base64.urlsafe_b64encode(
            message_bytes(key, action, action_hash, self.account)
        ).decode()
        message: dict[str, Any] = {"raw": raw}
        if action["reply"].get("mode") == "thread":
            message["threadId"] = action["reply"]["thread_id"]
        try:
            self._check_mailbox(budget)
            token = self._token()
        except _Unclear as exc:
            raise NotWritten(str(exc)) from None
        try:
            status, data = self._call(
                "POST", "drafts", token=token, budget=budget, body={"message": message}
            )
        except _Unsent as exc:
            raise NotWritten(str(exc)) from None
        except _NoAnswer as exc:
            raise OutcomeUnknown(f"drafts.create: {exc}") from None
        if status in DEFINITE_REFUSALS:
            raise NotWritten(f"Gmail refused the draft: {_error(status, data)}")
        draft_id = _draft_id(data) if 200 <= status < 300 else None
        if draft_id is None:
            raise OutcomeUnknown(f"drafts.create answered {_error(status, data)}")
        try:
            effect = self._verified(draft_id, action, budget)
        except _Unclear as exc:
            return Effect("unknown", f"gmail:{draft_id}", f"created; {exc}")
        if effect.state == "absent":
            return Effect("unknown", f"gmail:{draft_id}", "created; not readable yet")
        return effect

    def find(
        self,
        key: str,
        action_hash: str,
        action: Optional[dict[str, Any]] = None,
        *,
        draft_id: str = "",
        taken: frozenset[str] = frozenset(),
    ) -> Effect:
        """The request's draft, checked against the whole approved *action*: by the *draft_id*
        Gmail gave for it, else among the mailbox's drafts, where *taken* (``gmail:`` ids
        recorded for other requests) are never this request's by their content alone."""
        if action is None:
            return Effect("unknown", why="no approved action to check a draft against")
        budget = _Budget(LOOKUP_SECONDS, LOOKUP_CALLS)
        try:
            self._check_mailbox(budget)
            if draft_id:
                effect = self._verified(draft_id.removeprefix("gmail:"), action, budget)
                if effect.state != "absent":
                    return effect
                return Effect(
                    "gone",
                    draft_id,
                    f"Gmail made draft {draft_id} for this request and it is no longer in"
                    " Drafts: it was sent, deleted or replaced in Gmail",
                )
            wanted = message_id(key, action_hash, self.account)
            found, read = self._candidates(wanted, action, taken, budget)
            if not found:
                return Effect(
                    "absent",
                    why=f"none of the {read} drafts in the mailbox is this request's",
                )
            if len(found) > 1:
                return Effect(
                    "invalid",
                    why=f"{len(found)} drafts may be this request's: {', '.join(found)}",
                )
            [(found_id, data)] = found.items()
            return self._judged(found_id, data, action)
        except _Unclear as exc:
            return Effect("unknown", why=str(exc))

    # ── reading the mailbox ──────────────────────────────────────────────
    def _verified(
        self, draft_id: str, action: dict[str, Any], budget: _Budget
    ) -> Effect:
        data = self._raw(draft_id, budget)
        return (
            Effect("absent") if data is None else self._judged(draft_id, data, action)
        )

    def _raw(self, draft_id: str, budget: _Budget) -> Optional[tuple[bytes, Any]]:
        """Draft *draft_id* as stored (its RFC 822 bytes and thread), or None when it is gone."""
        data = self._get(
            ("GET", "draft"), budget, draft_id=draft_id, query=[("format", "raw")]
        )
        if data is None:
            return None
        try:
            return (
                base64.urlsafe_b64decode(data["message"]["raw"] + "=="),
                data["message"].get("threadId"),
            )
        except (KeyError, TypeError, AttributeError, ValueError, binascii.Error):
            raise _Unclear(f"draft {draft_id}: malformed drafts.get answer") from None

    def _judged(
        self, draft_id: str, data: tuple[bytes, Any], action: dict[str, Any]
    ) -> Effect:
        raw, thread = data
        reply = action.get("reply") or {}
        if reply.get("mode") == "thread" and thread != reply["thread_id"]:
            return Effect(
                "invalid",
                f"gmail:{draft_id}",
                f"Gmail put the draft in thread {thread}, not the customer's"
                f" {reply['thread_id']}",
            )
        why = mismatch(raw, action, self.account)
        if why:
            return Effect("invalid", f"gmail:{draft_id}", f"draft {draft_id}: {why}")
        return Effect("valid", draft_id=f"gmail:{draft_id}")

    def _candidates(
        self,
        wanted: str,
        action: dict[str, Any],
        taken: frozenset[str],
        budget: _Budget,
    ) -> tuple[dict[str, tuple[bytes, Any]], int]:
        """The drafts that may be the request's (every listed draft is read: no search), and
        how many were read: each carrying Message-ID *wanted*, and each that is exactly the
        approved *action* and not *taken*.  An id listed twice is read once; a page token seen
        before, more than ``MAX_PAGES`` pages or a spent budget is _Unclear, never "none"."""
        found: dict[str, tuple[bytes, Any]] = {}
        seen: set[str] = set()
        tokens: set[str] = set()
        token: Optional[str] = None
        for _ in range(MAX_PAGES):
            query = [("maxResults", str(PAGE))] + (
                [("pageToken", token)] if token else []
            )
            page = self._get(("GET", "drafts"), budget, query=query)
            listed = page.get("drafts", [])
            if not isinstance(listed, list):
                raise _Unclear("malformed drafts.list answer")
            for d in listed:
                draft_id = _draft_id(d)
                if draft_id is None:
                    raise _Unclear("malformed drafts.list answer")
                if draft_id not in seen:
                    seen.add(draft_id)
                    data = self._read(draft_id, budget, len(seen))
                    if data is not None and self._may_be(
                        draft_id, data, wanted, action, taken
                    ):
                        found[draft_id] = data
            token = page.get("nextPageToken")
            if not token:
                return found, len(seen)
            if not isinstance(token, str) or token in tokens:
                raise _Unclear(
                    "Gmail repeated a page token: the drafts cannot all be read"
                )
            tokens.add(token)
        raise _Unclear(f"more than {MAX_PAGES} pages of drafts: not all could be read")

    def _read(
        self, draft_id: str, budget: _Budget, n: int
    ) -> Optional[tuple[bytes, Any]]:
        try:
            return self._raw(draft_id, budget)  # None: deleted since it was listed
        except _Unclear as exc:
            raise _Unclear(f"{exc} (after reading {n - 1} drafts)") from None

    def _may_be(
        self,
        draft_id: str,
        data: tuple[bytes, Any],
        wanted: str,
        action: dict[str, Any],
        taken: frozenset[str],
    ) -> bool:
        msg = BytesParser(policy=email.policy.default).parsebytes(data[0])
        if wanted in _tokens(msg, "Message-ID"):
            return True
        return (
            f"gmail:{draft_id}" not in taken
            and self._judged(draft_id, data, action).state == "valid"
        )

    def _check_mailbox(self, budget: _Budget) -> None:
        data = self._get(("GET", "profile"), budget)
        address = data.get("emailAddress") if isinstance(data, dict) else None
        if not isinstance(address, str) or address.lower() != self.account.lower():
            raise _Unclear(
                "the executor's Gmail credential is not for the business's mailbox"
            )

    def _get(
        self, route: tuple[str, str], budget: _Budget, **kw: Any
    ) -> Optional[dict[str, Any]]:
        """A read's answer, None for a draft's 404, or _Unclear."""
        try:
            status, data = self._call(*route, token=self._token(), budget=budget, **kw)
        except (_Unsent, _NoAnswer) as exc:
            raise _Unclear(f"Gmail could not be read: {exc}") from None
        if status == 404 and route[1] == "draft":
            return None
        if not 200 <= status < 300 or not isinstance(data, dict):
            raise _Unclear(f"Gmail could not be read: {_error(status, data)}")
        return data

    def mailbox_of(self, token: str) -> str:
        """The address of the mailbox *token* opens (``users.getProfile``), or "" when it cannot
        be read: how a new grant is checked before the executor keeps it."""
        try:
            status, data = self._call(
                "GET", "profile", token=token, budget=_Budget(CREATE_SECONDS, 1)
            )
        except (_Unsent, _NoAnswer):
            return ""
        address = data.get("emailAddress") if isinstance(data, dict) else None
        return address if status == 200 and isinstance(address, str) else ""

    # ── the wire ─────────────────────────────────────────────────────────
    def _token(self) -> str:
        """The executor's own access token, if it is a compose-only grant for this mailbox,
        read only from a path no one else could have swapped (audit B11)."""
        untrusted = credential_problems(self.credential, os.geteuid())
        if untrusted:
            raise _Unclear(
                f"the executor's Gmail credential is not trusted: {untrusted[0]}"
            )
        try:
            cred = json.loads(self.credential.read_text(encoding="utf-8"))
            account, scopes, token = (
                cred["account"],
                cred["scopes"],
                cred["access_token"],
            )
            expires = datetime.fromisoformat(cred["expires_at"])
            expired = expires <= datetime.now(UTC)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _Unclear(
                f"the executor's Gmail credential cannot be read ({type(exc).__name__})"
            ) from None
        if not isinstance(account, str) or account.lower() != self.account.lower():
            raise _Unclear("the executor's Gmail credential is for another mailbox")
        if scopes != [SCOPE] or not isinstance(token, str) or not token:
            raise _Unclear(
                "the executor's Gmail credential is not a gmail.compose grant"
            )
        if expired:
            raise _Unclear(
                "the executor's Gmail access token has expired (gmail-refresh has not renewed it)"
            )
        return token

    def _call(
        self,
        method: str,
        route: str,
        *,
        token: str,
        budget: _Budget,
        draft_id: str = "",
        query: Optional[list[tuple[str, str]]] = None,
        body: Optional[dict[str, Any]] = None,
    ) -> tuple[int, Any]:
        path = _ROUTES.get((method, route))
        if path is None or (route == "draft" and not _DRAFT_ID.fullmatch(draft_id)):
            raise ValueError(f"not a Gmail call this writer makes: {method} {route}")
        target = "/gmail/v1/users/me/" + path.format(id=draft_id)
        if query:
            target += "?" + urllib.parse.urlencode(query)
        timeout = budget.spend()
        conn = (
            http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=timeout,
                context=ssl.create_default_context(),
            )
            if self._https
            else http.client.HTTPConnection(self._host, self._port, timeout=timeout)
        )
        try:
            conn.connect()
        except OSError as exc:
            conn.close()
            raise _Unsent(f"could not connect to Gmail: {type(exc).__name__}") from None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=UTF-8"
        # The socket timeout bounds each read; this bounds the call (audit B4).
        watchdog = threading.Timer(max(0.0, budget.left()), _cut, (conn.sock,))
        watchdog.daemon = True
        watchdog.start()
        try:
            conn.request(method, target, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise _NoAnswer(f"no answer ({type(exc).__name__})") from None
        finally:
            watchdog.cancel()
            conn.close()
        if len(raw) > MAX_RESPONSE:
            raise _NoAnswer("answer too large")
        try:
            return resp.status, json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return resp.status, None


def _draft_id(data: Any) -> Optional[str]:
    draft_id = data.get("id") if isinstance(data, dict) else None
    return (
        draft_id
        if isinstance(draft_id, str) and _DRAFT_ID.fullmatch(draft_id)
        else None
    )


def _error(status: int, data: Any) -> str:
    """An HTTP answer, briefly (Google's error status and message, never a token)."""
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return f"{status} {err.get('status', '')} {str(err.get('message', ''))[:200]}".strip()
    return f"{status} (no readable error)" if data is None else f"{status}"
