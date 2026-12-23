"""olo/models/transport.py — one JSON request to an allowed model endpoint (decision B).

* **Allowlist.** An endpoint is accepted only if its host is on the configured list.  It must
  be HTTPS, except a loopback host, which tests and disposable stacks use and which must be
  listed like any other.  No proxy is consulted and no redirect is followed (``http.client``
  follows none): a 3xx is a refusal.
* **Key file.** An owner-only regular file holding the key alone, or ``NAME=value`` lines
  from which the configured name is read.  The key is read when a client is built, kept in
  memory only and sent only in the ``Authorization`` header.  No message here contains it.
* **Each attempt is admitted and settled.** Before every attempt the caller's ``admit``
  charges the attempt's worst case to the budget, or refuses it (``OverBudget``) and nothing
  more is sent.  Every attempt ends in an ``Attempt``: not sent (the connection failed before
  any byte of the request left), sent with no reply (a timeout, a dropped connection — the
  service may still bill it), or a reply.  Retried attempts are settled here by the caller's
  ``settle``; the final reply is returned with its admission for the caller to settle once it
  knows what the reply was.  An attempt interrupted by anything else keeps its admission: the
  worst case stands.
* **Timeouts and retries.** Each attempt has its own timeout.  A connection failure, a
  timeout or a status the service names as temporary (429, 500, 502, 503, 529) is retried
  after a growing pause, at most ``attempts`` times in all (``MAX_ATTEMPTS`` at most);
  ``Retry-After`` lengthens the pause up to a cap.  Anything else is final.
* **Bounded replies.** At most ``MAX_REPLY_BYTES`` of a reply are read; a longer reply is
  not an answer.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import stat
import sys
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, TypeVar

__all__ = [
    "MAX_ATTEMPTS",
    "MAX_REPLY_BYTES",
    "Attempt",
    "Denied",
    "Endpoint",
    "ModelError",
    "Refused",
    "Unavailable",
    "endpoint",
    "post_json",
    "read_key",
    "rejection",
]

T = TypeVar("T")

#: Statuses the services document as temporary.
TEMPORARY = frozenset({429, 500, 502, 503, 529})
#: The longest pause a ``Retry-After`` header may ask for.
MAX_PAUSE_S = 30.0
#: The most attempts any model call may make.
MAX_ATTEMPTS = 5
#: The most bytes of a reply that are read.
MAX_REPLY_BYTES = 1 << 20
#: Refusals that may be the request's own doing; any other is the service's, whatever is asked.
OF_THE_REQUEST = frozenset({400, 413, 422})


class ModelError(Exception):
    """A model call gave no usable answer.  The message never contains the key."""


class Unavailable(ModelError):
    """No answer: the service could not be reached, timed out or stayed overloaded."""


class Refused(ModelError):
    """The request was refused, or the reply was not an answer; repeating it will not help."""


class Denied(Refused):
    """The service refuses this caller whatever is asked: its key, its account, its address."""


def rejection(status: Optional[int], why: str) -> Refused:
    """What an answer that is not one raises, by the reply's *status*."""
    own = status == 200 or status in OF_THE_REQUEST
    return Refused(why) if own else Denied(why)


@dataclass(frozen=True)
class Endpoint:
    scheme: str
    host: str
    port: int
    path: str

    def url(self, suffix: str) -> str:
        return f"{self.scheme}://{self.host}:{self.port}{self.path}{suffix}"


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def endpoint(url: str, allowed_hosts: tuple[str, ...]) -> Endpoint:
    """*url* parsed and checked against *allowed_hosts*; ValueError otherwise."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""                   # urllib gives host names in lower case
    if not host or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("a model endpoint is a plain URL: scheme, host, port and path")
    if host not in allowed_hosts:                 # listed in lower case, or never matched
        raise ValueError(f"model endpoint host {host!r} is not on the allowlist")
    if parts.scheme != "https" and not (parts.scheme == "http" and _loopback(host)):
        raise ValueError("a model endpoint must use HTTPS unless it is loopback")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return Endpoint(parts.scheme, host, port, parts.path.rstrip("/"))


def read_key(path: str, name: str = "") -> str:
    """The key in *path*: the file's only content, or the value of *name* in ``NAME=value``
    lines.  The file must be a regular, owner-only file (not checked on Windows)."""
    p = Path(path)
    try:
        st = p.lstat()
    except FileNotFoundError:
        raise ValueError(f"key file not found: {p}") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError(f"key file must be a regular file, not a link: {p}")
    if sys.platform != "win32" and st.st_mode & 0o077:
        raise ValueError(f"key file must be owner-only (chmod 600): {p}")
    lines = [ln.strip() for ln in p.read_text(encoding="utf-8-sig").splitlines()
             if ln.strip() and not ln.strip().startswith("#")]
    if name:
        for line in lines:
            key, sep, value = line.removeprefix("export ").partition("=")
            if sep and key.strip() == name and value.strip().strip("\"'"):
                return value.strip().strip("\"'")
        raise ValueError(f"key file does not define {name}: {p}")
    if len(lines) != 1 or "=" in lines[0] or any(c.isspace() for c in lines[0]):
        raise ValueError(f"key file must hold the key alone, or name its variable: {p}")
    return lines[0]


@dataclass(frozen=True)
class Attempt:
    """How one attempt ended."""
    #: Whether the request may have reached the service (and so may be billed).
    sent: bool
    #: The reply's HTTP status; None when no reply came.
    status: Optional[int] = None
    #: The reply parsed as JSON; None when absent, too long or not JSON.
    body: object = None
    retry_after: Optional[str] = None
    #: Why there is no reply or no body ("" when the body parsed).
    problem: str = ""


def _pause(attempt: int, retry_after: Optional[str], base: float) -> float:
    wait = base * (2 ** attempt)
    try:
        wait = max(wait, float(retry_after)) if retry_after else wait
    except ValueError:
        pass
    return min(wait, MAX_PAUSE_S)


def _parsed(status: int, retry_after: Optional[str], raw: bytes) -> Attempt:
    if len(raw) > MAX_REPLY_BYTES:
        return Attempt(True, status, None, retry_after, "reply too long")
    try:
        body = json.loads(raw.decode("utf-8")) if raw.strip() else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return Attempt(True, status, None, retry_after, "reply not JSON")
    return Attempt(True, status, body, retry_after, "" if body is not None else "empty reply")


def _once(ep: Endpoint, path: str, headers: dict[str, str], data: bytes,
          timeout: float) -> Attempt:
    cls = http.client.HTTPSConnection if ep.scheme == "https" else http.client.HTTPConnection
    conn = cls(ep.host, ep.port, timeout=timeout)
    try:
        try:
            conn.connect()                       # nothing of the request has left yet
        except (OSError, http.client.HTTPException) as exc:
            return Attempt(False, problem=type(exc).__name__)
        try:
            conn.request("POST", ep.path + path, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read(MAX_REPLY_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:    # timeouts included
            return Attempt(True, problem=type(exc).__name__)
        return _parsed(resp.status, resp.getheader("Retry-After"), raw)
    finally:
        conn.close()


def post_json(ep: Endpoint, path: str, key: str, body: dict, *, timeout: float,
              attempts: int, admit: Callable[[int], T], settle: Callable[[T, Attempt], None],
              pause: float = 1.0, extra_headers: Optional[dict] = None,
              sleep: Callable[[float], None] = time.sleep) -> tuple[Attempt, T]:
    """POST *body* as JSON, admitting each attempt first (``admit(bytes)``, which may raise
    ``OverBudget``).  Returns the final reply that is not temporary, with its admission still
    to settle; raises Unavailable when no attempt got one."""
    if not 0 < attempts <= MAX_ATTEMPTS:
        raise ValueError(f"attempts must be 1 to {MAX_ATTEMPTS}")
    data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "Authorization": f"Bearer {key}", **(extra_headers or {})}
    last = "no attempt"
    for attempt in range(attempts):
        admission = admit(len(data))
        got = _once(ep, path, headers, data, timeout)
        if got.status is not None and got.status not in TEMPORARY:
            return got, admission
        settle(admission, got)
        last = got.problem if got.status is None else f"HTTP {got.status}"
        if attempt + 1 < attempts:
            sleep(_pause(attempt, got.retry_after, pause))
    raise Unavailable(f"model endpoint unavailable after {attempts} attempts ({last})")
