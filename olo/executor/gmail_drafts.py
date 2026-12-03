"""The executor's Gmail draft writer: the approved reply as a draft in the business's mailbox.

Offline-verified only (against ``tests/olo/fake_gmail.py``): Olo holds no ``gmail.compose``
grant, so no installed executor selects this writer (``draft_writer: gmail``; see
docs/olo/m4/ACTION_BOUNDARY.md §9).  The executor (``olo.executor.server``) remains the only caller; the business agent has
no route to it and no credential.

Four Gmail API calls and nothing else (``_ROUTES``); none sends mail::

    GET  /gmail/v1/users/me/profile          the credential's mailbox: must be the business's
    POST /gmail/v1/users/me/drafts           users.drafts.create, {"message": {"raw": ...}}
    GET  /gmail/v1/users/me/drafts           users.drafts.list, paged, never with a query
    GET  /gmail/v1/users/me/drafts/{id}      users.drafts.get, format=metadata or raw

The draft is one ``text/plain; charset="utf-8"`` part, base64, of exactly the approved
body (line ends as CRLF, so ``a`` and ``a\\n`` stay distinct), addressed ``To`` the
approved recipient alone, with the approved subject (RFC 2047) and two headers of
Olo's: ``X-Olo-Request-Id`` (the request id: the idempotency key) and
``X-Olo-Action-Hash``.  If someone sends the draft from Gmail, the customer sees them.

Remote ambiguity.  Gmail has no idempotency key: a create whose answer was lost may have
made a draft.  The executor records the dispatch before ``create`` and never retries a
dispatched create on its own.  ``find`` looks for the request's draft without any search
query (Gmail's search index is not documented to cover custom headers, and lags): it lists
every draft (``MAX_DRAFTS`` at most) and reads each one's headers, then reads the one that
carries the request id in full and checks it against the whole approved action
(recipient, subject, body, request id, action hash, single part, the mailbox).  None
found does not prove none was made (``absence_is_final`` is False): a draft may not be
listed yet, or may have been deleted or edited in Gmail, which drops Olo's headers.

Threads.  Gmail puts a draft in a thread only when the request names the ``threadId`` and
the message carries ``In-Reply-To``/``References`` naming the thread's messages and its
subject matches.  The ledger keeps the customer's Gmail thread id but not their message's
RFC 822 Message-ID, so a reply in the customer's thread cannot be made: ``refusal`` says so
for any action that names a thread, before anything is claimed or sent.

Standard library only: the executor runs from a root-owned copy with ``python -I``.
"""

from __future__ import annotations

import base64
import binascii
import email.header
import email.policy
import http.client
import json
import re
import ssl
import urllib.parse
from datetime import UTC, datetime, timedelta
from email.parser import BytesParser
from pathlib import Path
from typing import Any, Optional

from olo.executor.outbox import Effect, NotWritten, OutcomeUnknown, digest

API = "https://gmail.googleapis.com"
SCOPE = "https://www.googleapis.com/auth/gmail.compose"
REQUEST_HEADER = "X-Olo-Request-Id"
HASH_HEADER = "X-Olo-Action-Hash"
#: Drafts listed per page, and at most in all, when looking for a request's draft.
PAGE = 100
MAX_DRAFTS = 2000
MAX_RESPONSE = 4 * 1024 * 1024
TIMEOUT = 20.0

#: (method, route) -> path under /gmail/v1/users/me/.  Nothing else can be called.
_ROUTES = {
    ("GET", "profile"): "profile",
    ("POST", "drafts"): "drafts",
    ("GET", "drafts"): "drafts",
    ("GET", "draft"): "drafts/{id}",
}
_DRAFT_ID = re.compile(r"[A-Za-z0-9_-]{1,256}")
_LOOPBACK = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}")


def api_allowed(api: str) -> bool:
    """Google's endpoint, or a loopback fake (offline tests)."""
    return api == API or bool(_LOOPBACK.fullmatch(api))


class _Unsent(Exception):
    """No byte of the request left this host."""


class _NoAnswer(Exception):
    """The request may have reached the provider; no complete answer came back."""


class _Unclear(Exception):
    """What the mailbox holds could not be read now."""


def message_bytes(key: str, action: dict[str, Any], action_hash: str) -> bytes:
    """The draft as RFC 5322 bytes: exactly the approved recipient, subject and body."""
    subject = email.header.Header(action["subject"], "utf-8", maxlinelen=76).encode(
        linesep="\r\n"
    )
    body = action["body"].replace("\n", "\r\n").encode("utf-8")
    encoded = base64.encodebytes(body).decode("ascii").replace("\n", "\r\n")
    head = [
        ("MIME-Version", "1.0"),
        ("To", action["recipient"]),
        ("Subject", subject),
        (REQUEST_HEADER, key),
        (HASH_HEADER, action_hash),
        ("Content-Type", 'text/plain; charset="utf-8"'),
        ("Content-Transfer-Encoding", "base64"),
    ]
    return ("".join(f"{k}: {v}\r\n" for k, v in head) + "\r\n" + encoded).encode(
        "ascii"
    )


def mismatch(
    raw: bytes, key: str, action: dict[str, Any], action_hash: str, account: str
) -> str:
    """Why the draft *raw* is not the approved action's, or ""."""
    msg = BytesParser(policy=email.policy.default).parsebytes(raw)
    if msg.is_multipart() or msg.get_content_type() != "text/plain":
        return f"the draft is {msg.get_content_type()}, not one text/plain part"
    for name in ("To", "Subject", REQUEST_HEADER, HASH_HEADER):
        if len(msg.get_all(name) or []) != 1:
            return f"the draft does not have exactly one {name} header"
    if msg.get_all("Cc") or msg.get_all("Bcc"):
        return "the draft has other recipients (Cc or Bcc)"
    if str(msg[REQUEST_HEADER]).strip() != key:
        return "the draft names another request"
    if str(msg[HASH_HEADER]).strip() != action_hash:
        return "the draft names another action hash"
    to = [a.addr_spec for a in msg["To"].addresses]
    if to != [action["recipient"]]:
        return "the draft's recipient is not the approved one"
    senders = [
        a.addr_spec.lower() for a in (msg["From"].addresses if msg["From"] else ())
    ]
    if senders and senders != [account.lower()]:
        return "the draft is from another mailbox"
    if str(msg["Subject"]) != action["subject"]:
        return "the draft's subject is not the approved one"
    try:
        body = msg.get_payload(decode=True).decode("utf-8")
    except (AttributeError, UnicodeDecodeError):
        return "the draft's body is not UTF-8 text"
    if body.replace("\r\n", "\n") != action["body"]:
        return "the draft's body is not the approved one"
    return ""


class GmailDrafts:
    """The Gmail draft writer of one business's executor."""

    name = "gmail"
    absence_is_final = False
    #: After a dispatched create, how long an operator's reconcile keeps a continued absence
    #: open (the draft may not be listed yet) before it may be taken as final.
    settle = timedelta(minutes=15)

    def __init__(
        self,
        credential: Path,
        account: str,
        *,
        api: str = API,
        timeout: float = TIMEOUT,
    ) -> None:
        if not api_allowed(api):
            raise ValueError(f"the Gmail API must be {API} (or a loopback fake)")
        self.credential, self.account, self.timeout = credential, account, timeout
        url = urllib.parse.urlsplit(api)
        self._https, self._host, self._port = (
            url.scheme == "https",
            url.hostname,
            url.port,
        )

    # ── the writer contract ──────────────────────────────────────────────
    def refusal(self, action: dict[str, Any]) -> str:
        if action.get("thread_id"):
            return (
                "the Gmail writer cannot reply in the customer's thread yet: Gmail threads a"
                " draft only by the customer message's Message-ID, which the ledger does not"
                " keep; nothing was sent"
            )
        return ""

    def sweep(self) -> int:
        return 0

    def create(self, key: str, action: dict[str, Any]) -> Effect:
        """``users.drafts.create`` once, then the created draft read back and checked."""
        action_hash = digest(action)
        raw = base64.urlsafe_b64encode(message_bytes(key, action, action_hash)).decode()
        try:
            self._check_mailbox()
            token = self._token()
        except _Unclear as exc:
            raise NotWritten(str(exc)) from None
        try:
            status, data = self._call(
                "POST", "drafts", body={"message": {"raw": raw}}, token=token
            )
        except _Unsent as exc:
            raise NotWritten(str(exc)) from None
        except _NoAnswer as exc:
            raise OutcomeUnknown(f"drafts.create: {exc}") from None
        if 400 <= status < 500:
            raise NotWritten(f"Gmail refused the draft: {_error(status, data)}")
        draft_id = _draft_id(data) if 200 <= status < 300 else None
        if draft_id is None:
            raise OutcomeUnknown(f"drafts.create answered {_error(status, data)}")
        try:
            effect = self._verified(draft_id, key, action, action_hash)
        except _Unclear as exc:
            return Effect("unknown", why=f"draft {draft_id} was created; {exc}")
        if effect.state == "absent":
            return Effect(
                "unknown",
                why=f"draft {draft_id} was created and cannot be read back yet",
            )
        return effect

    def find(
        self, key: str, action_hash: str, action: Optional[dict[str, Any]] = None
    ) -> Effect:
        """The request's draft in the mailbox, checked against the whole approved *action*."""
        if action is None:
            return Effect("unknown", why="no approved action to check a draft against")
        try:
            self._check_mailbox()
            carrying = self._carrying(key)
            if not carrying:
                return Effect("absent")
            if len(carrying) > 1:
                return Effect(
                    "invalid",
                    why=f"{len(carrying)} drafts carry this request: {', '.join(carrying)}",
                )
            return self._verified(carrying[0], key, action, action_hash)
        except _Unclear as exc:
            return Effect("unknown", why=str(exc))

    # ── reading the mailbox ──────────────────────────────────────────────
    def _verified(
        self, draft_id: str, key: str, action: dict[str, Any], action_hash: str
    ) -> Effect:
        data = self._get(("GET", "draft"), draft_id=draft_id, query={"format": "raw"})
        if data is None:
            return Effect("absent")
        try:
            raw = base64.urlsafe_b64decode(data["message"]["raw"] + "==")
            thread = data["message"].get("threadId")
        except (KeyError, TypeError, AttributeError, ValueError, binascii.Error):
            raise _Unclear(f"draft {draft_id}: malformed drafts.get answer") from None
        if action.get("thread_id") and thread != action["thread_id"]:
            return Effect(
                "invalid", why=f"draft {draft_id} is not in the approved thread"
            )
        why = mismatch(raw, key, action, action_hash, self.account)
        if why:
            return Effect("invalid", why=f"draft {draft_id}: {why}")
        return Effect("valid", draft_id=f"gmail:{draft_id}")

    def _carrying(self, key: str) -> list[str]:
        """The drafts whose headers name request *key* (every draft is read: no search)."""
        found, token, seen = [], None, 0
        while True:
            query = {"maxResults": str(PAGE), **({"pageToken": token} if token else {})}
            page = self._get(("GET", "drafts"), query=query)
            if not isinstance(page, dict):
                raise _Unclear("malformed drafts.list answer")
            listed = page.get("drafts", [])
            seen += len(listed)
            if seen > MAX_DRAFTS:
                raise _Unclear(
                    f"more than {MAX_DRAFTS} drafts: not all could be checked"
                )
            for d in listed:
                draft_id = _draft_id(d)
                if draft_id is None:
                    raise _Unclear("malformed drafts.list answer")
                if key in self._request_ids(draft_id):
                    found.append(draft_id)
            token = page.get("nextPageToken")
            if not token:
                return found

    def _request_ids(self, draft_id: str) -> list[str]:
        data = self._get(
            ("GET", "draft"), draft_id=draft_id, query={"format": "metadata"}
        )
        if data is None:  # deleted since it was listed
            return []
        try:
            headers = data["message"]["payload"]["headers"]
            return [
                str(h["value"]).strip()
                for h in headers
                if str(h["name"]).lower() == REQUEST_HEADER.lower()
            ]
        except (KeyError, TypeError):
            raise _Unclear(f"draft {draft_id}: malformed drafts.get answer") from None

    def _check_mailbox(self) -> None:
        data = self._get(("GET", "profile"))
        address = data.get("emailAddress") if isinstance(data, dict) else None
        if not isinstance(address, str) or address.lower() != self.account.lower():
            raise _Unclear(
                "the executor's Gmail credential is not for the business's mailbox"
            )

    def _get(self, route: tuple[str, str], **kw: Any) -> Optional[dict[str, Any]]:
        """A read's answer, None for 404, or _Unclear."""
        try:
            status, data = self._call(*route, token=self._token(), **kw)
        except (_Unsent, _NoAnswer) as exc:
            raise _Unclear(f"Gmail could not be read: {exc}") from None
        if status == 404 and route[1] == "draft":
            return None
        if not 200 <= status < 300 or not isinstance(data, dict):
            raise _Unclear(f"Gmail could not be read: {_error(status, data)}")
        return data

    # ── the wire ─────────────────────────────────────────────────────────
    def _token(self) -> str:
        """The executor's own access token, if it is a compose-only grant for this mailbox."""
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
                "the executor's Gmail access token has expired (refreshing it is not built)"
            )
        return token

    def _call(
        self,
        method: str,
        route: str,
        *,
        token: str,
        draft_id: str = "",
        query: Optional[dict[str, str]] = None,
        body: Optional[dict[str, Any]] = None,
    ) -> tuple[int, Any]:
        path = _ROUTES.get((method, route))
        if path is None or (route == "draft" and not _DRAFT_ID.fullmatch(draft_id)):
            raise ValueError(f"not a Gmail call this writer makes: {method} {route}")
        target = "/gmail/v1/users/me/" + path.format(id=draft_id)
        if query:
            target += "?" + urllib.parse.urlencode(query)
        conn = (
            http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=self.timeout,
                context=ssl.create_default_context(),
            )
            if self._https
            else http.client.HTTPConnection(
                self._host, self._port, timeout=self.timeout
            )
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
        try:
            conn.request(method, target, body=payload, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_RESPONSE + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise _NoAnswer(f"no answer ({type(exc).__name__})") from None
        finally:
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
