"""olo/models/transport.py — one JSON request to an allowed model endpoint (decision B).

* **Allowlist.** An endpoint is accepted only if its host is on the configured list.  It must
  be HTTPS, except a loopback host, which tests and disposable stacks use and which must be
  listed like any other.  No proxy is consulted and no redirect is followed (``http.client``
  follows none): a 3xx is a refusal.
* **Key file.** An owner-only regular file holding the key alone, or ``NAME=value`` lines
  from which the configured name is read.  The key is read when a client is built, kept in
  memory only and sent only in the ``Authorization`` header.  No message here contains it.
* **Timeouts and retries.** Each attempt has its own timeout.  A connection failure, a
  timeout or a status the service names as temporary (429, 500, 502, 503, 529) is retried
  after a growing pause, at most ``attempts`` times in all; ``Retry-After`` lengthens the
  pause up to a cap.  Anything else is final.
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
from typing import Optional

__all__ = [
    "Endpoint",
    "ModelError",
    "Refused",
    "Reply",
    "Unavailable",
    "endpoint",
    "post_json",
    "read_key",
]

#: Statuses the services document as temporary.
TEMPORARY = frozenset({429, 500, 502, 503, 529})
#: The longest pause a ``Retry-After`` header may ask for.
MAX_PAUSE_S = 30.0


class ModelError(Exception):
    """A model call gave no usable answer.  The message never contains the key."""


class Unavailable(ModelError):
    """No answer: the service could not be reached, timed out or stayed overloaded."""

    def __init__(self, message: str, reached: int = 0, sent: int = 0) -> None:
        super().__init__(message)
        #: Attempts that got an HTTP reply, and the bytes each sent (for accounting).
        self.reached, self.sent = reached, sent


class Refused(ModelError):
    """The request was refused, or the reply was not an answer; repeating it will not help."""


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
class Reply:
    status: int
    body: object
    #: Bytes sent per attempt: an upper bound on the tokens one attempt can be billed for.
    sent: int
    #: Attempts that got an HTTP reply, this one included.
    reached: int = 1


def _pause(attempt: int, retry_after: Optional[str], base: float) -> float:
    wait = base * (2 ** attempt)
    try:
        wait = max(wait, float(retry_after)) if retry_after else wait
    except ValueError:
        pass
    return min(wait, MAX_PAUSE_S)


def _once(ep: Endpoint, path: str, headers: dict[str, str], data: bytes,
          timeout: float) -> tuple[int, Optional[str], bytes]:
    cls = http.client.HTTPSConnection if ep.scheme == "https" else http.client.HTTPConnection
    conn = cls(ep.host, ep.port, timeout=timeout)
    try:
        conn.request("POST", ep.path + path, body=data, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.getheader("Retry-After"), resp.read()
    finally:
        conn.close()


def post_json(ep: Endpoint, path: str, key: str, body: dict, *, timeout: float,
              attempts: int, pause: float = 1.0, extra_headers: Optional[dict] = None,
              sleep: Callable[[float], None] = time.sleep) -> Reply:
    """POST *body* as JSON.  Returns the final reply (any status); raises Unavailable when no
    attempt got a reply that is not temporary."""
    data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "Authorization": f"Bearer {key}", **(extra_headers or {})}
    last, reached = "no attempt", 0
    for attempt in range(max(1, attempts)):
        retry_after = None
        try:
            status, retry_after, raw = _once(ep, path, headers, data, timeout)
        except (OSError, http.client.HTTPException) as exc:    # timeouts included
            last = type(exc).__name__
        else:
            reached += 1
            if status not in TEMPORARY:
                try:
                    parsed = json.loads(raw.decode("utf-8")) if raw.strip() else None
                except (UnicodeDecodeError, json.JSONDecodeError):
                    parsed = None
                return Reply(status, parsed, len(data), reached)
            last = f"HTTP {status}"
        if attempt + 1 < attempts:
            sleep(_pause(attempt, retry_after, pause))
    raise Unavailable(f"model endpoint unavailable after {max(1, attempts)} attempts ({last})",
                      reached, len(data))
