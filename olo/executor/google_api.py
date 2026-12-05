"""What the executor's Google writers share: budgeted HTTPS calls and the credential's path.

A writer (``olo.executor.gmail_drafts``, ``olo.executor.calendar_move``) names its own routes;
this module only carries one call within an operation's budget and tells a call that never
left the host (``Unsent``) from one whose answer did not come back (``NoAnswer``).  A
production writer talks to Google's API; a loopback fake is accepted only where a test names
it (``loopback_api``).

Standard library only: the executor runs from a root-owned copy with ``python -I``.
"""

from __future__ import annotations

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
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Optional

CALL_TIMEOUT = 8.0
#: Seconds between the calls of one operation: at most 10 calls a second, about 50 Gmail quota
#: units (a drafts.list or drafts.get costs 5), a fifth of Gmail's per-user rate (audit B4).
#: The per-user quota is shared with everything else that uses the mailbox (ingestion
#: included): a 429 is then a definite refusal for a create, and ``unknown`` for a lookup.
MIN_INTERVAL = 0.1
MAX_RESPONSE = 4 * 1024 * 1024
_LOOPBACK = re.compile(r"http://127\.0\.0\.1:([0-9]{1,5})")


def loopback_api(api: str) -> bool:
    """A loopback fake's address (offline tests only; the executor accepts one only from its
    explicit ``test_only_gmail_api`` setting)."""
    m = _LOOPBACK.fullmatch(api)
    return bool(m) and 1 <= int(m.group(1)) <= 65535


class Unsent(Exception):
    """No byte of the request left this host."""


class NoAnswer(Exception):
    """The request may have reached the provider; no complete answer came back."""


class Unclear(Exception):
    """What the provider holds could not be read now."""


class Budget:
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
            raise Unsent("this operation's time or request budget is spent")
        time.sleep(pause)
        self.calls -= 1
        self.last = time.monotonic()
        return min(CALL_TIMEOUT, self.left())

    def left(self) -> float:
        return self.deadline - time.monotonic()


def cut(sock: Optional[socket.socket]) -> None:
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


@dataclass(frozen=True)
class Endpoint:
    """Where a writer's calls go: Google's *production* API, or a loopback fake."""

    https: bool
    host: str
    port: Optional[int]

    @classmethod
    def of(cls, api: str, production: str) -> Endpoint:
        if api != production and not loopback_api(api):
            raise ValueError(f"the API must be {production}")
        url = urllib.parse.urlsplit(api)
        return cls(url.scheme == "https", url.hostname or "", url.port)


def call(
    endpoint: Endpoint,
    method: str,
    target: str,
    *,
    token: str,
    budget: Budget,
    body: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
) -> tuple[int, Any]:
    """One call within *budget*: (status, parsed JSON or None).  ``Unsent`` when it never left
    the host, ``NoAnswer`` when no complete answer came back."""
    timeout = budget.spend()
    conn = (
        http.client.HTTPSConnection(
            endpoint.host,
            endpoint.port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
        if endpoint.https
        else http.client.HTTPConnection(endpoint.host, endpoint.port, timeout=timeout)
    )
    try:
        conn.connect()
    except OSError as exc:
        conn.close()
        raise Unsent(f"could not connect: {type(exc).__name__}") from None
    sent = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        **(headers or {}),
    }
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        sent["Content-Type"] = "application/json; charset=UTF-8"
    # The socket timeout bounds each read; this bounds the call (audit B4).
    watchdog = threading.Timer(max(0.0, budget.left()), cut, (conn.sock,))
    watchdog.daemon = True
    watchdog.start()
    try:
        conn.request(method, target, body=payload, headers=sent)
        resp = conn.getresponse()
        raw = resp.read(MAX_RESPONSE + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise NoAnswer(f"no answer ({type(exc).__name__})") from None
    finally:
        watchdog.cancel()
        conn.close()
    if len(raw) > MAX_RESPONSE:
        raise NoAnswer("answer too large")
    try:
        return resp.status, json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return resp.status, None


def error(status: int, data: Any) -> str:
    """An HTTP answer, briefly (Google's error status and message, never a token)."""
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return f"{status} {err.get('status', '')} {str(err.get('message', ''))[:200]}".strip()
    return f"{status} (no readable error)" if data is None else f"{status}"


@dataclass(frozen=True)
class Grant:
    """What one writer's credential must be: for *provider*'s *holder* (the business's mailbox
    or calendar account), exactly *scope* (named *name*), renewed by *refresher*."""

    provider: str
    holder: str
    scope: str
    name: str
    refresher: str


def access_token(credential: Path, account: str, grant: Grant) -> str:
    """The executor's own access token for *account*, if the credential is exactly *grant*,
    read only from a path no one else could have swapped (audit B11); else ``Unclear``."""
    what = f"the executor's {grant.provider} credential"
    untrusted = credential_problems(credential, os.geteuid())
    if untrusted:
        raise Unclear(f"{what} is not trusted: {untrusted[0]}")
    try:
        cred = json.loads(credential.read_text(encoding="utf-8"))
        holder, scopes, token = cred["account"], cred["scopes"], cred["access_token"]
        expired = datetime.fromisoformat(cred["expires_at"]) <= datetime.now(UTC)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise Unclear(f"{what} cannot be read ({type(exc).__name__})") from None
    if not isinstance(holder, str) or holder.lower() != account.lower():
        raise Unclear(f"{what} is for another {grant.holder}")
    if scopes != [grant.scope] or not isinstance(token, str) or not token:
        raise Unclear(f"{what} is not a {grant.name} grant")
    if expired:
        raise Unclear(
            f"the executor's {grant.provider} access token has expired"
            f" ({grant.refresher} has not renewed it)"
        )
    return token
