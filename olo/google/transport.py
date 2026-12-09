"""Olo AI — Google HTTPS transport: one request per connection, closed by Olo.

Under WSL's virtioproxy networking, every outbound connection is relayed through
a Windows process. Each relayed connection that the remote end closes first
strands a Windows port for good. urllib asks Google to close the connection
(``Connection: close``), so every Gmail/Calendar read and token refresh stranded
a port. Here each request is one HTTP/1.1 connection, which Olo closes once it
has read the whole answer.

Everything else stays as urllib did it:

* TLS: the default verifying context, over the OS trust store
  (``agent.ssl_verify.install_truststore``).
* Redirects: decided by urllib's redirect rules through Hermes's
  ``SafeCredentialRedirectHandler``, so credentials never follow a redirect to
  another origin. At most 10 redirects (urllib's limit).
* Errors: a failure while connecting or sending is a ``URLError``. A failure
  while reading the answer is raised as it is. A status outside 2xx is returned
  for the caller to map, as urllib's ``HTTPError`` was. An error answer whose
  body cannot be read has an empty body, as before.
* A proxy configured in the environment keeps urllib's own path
  (``open_credentialed_url``), proxy included.

No side effects at import time.
"""
from __future__ import annotations

import http.client
import io
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

#: urllib's ``HTTPRedirectHandler.max_redirections``.
_MAX_REDIRECTS = 10
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True)
class Answer:
    """A complete HTTP answer: its status and its whole body."""

    status: int
    body: bytes

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


def fetch(req: urllib.request.Request, *, timeout: float) -> Answer:
    """Send *req*. Return the final answer, after any redirect urllib would follow."""
    if _proxied(req.full_url):
        return _via_urllib(req, timeout)
    from hermes_cli.urllib_security import SafeCredentialRedirectHandler

    redirects = SafeCredentialRedirectHandler(req.full_url)
    for _ in range(_MAX_REDIRECTS + 1):
        status, reason, headers, body = _exchange(req, timeout)
        location = headers.get("location") or headers.get("uri")
        if status not in _REDIRECT_STATUSES or not location:
            return Answer(status, body)
        newurl = urllib.parse.urljoin(req.full_url, location)
        if urllib.parse.urlsplit(newurl).scheme not in ("http", "https"):
            return Answer(status, body)
        try:
            followed = redirects.redirect_request(
                req, io.BytesIO(body), status, reason, headers, newurl
            )
        except urllib.error.HTTPError:  # urllib does not redirect this method
            return Answer(status, body)
        if followed is None:
            return Answer(status, body)
        req = followed
    return Answer(status, body)


def _proxied(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return bool(urllib.request.getproxies().get(parts.scheme)) and not (
        urllib.request.proxy_bypass(parts.hostname or "")
    )


def _headers(req: urllib.request.Request) -> dict[str, str]:
    """The headers urllib would send, without its ``Connection: close``."""
    headers = dict(req.unredirected_hdrs)
    headers.update({k: v for k, v in req.headers.items() if k not in headers})
    if req.data is not None and "Content-type" not in headers:
        headers["Content-type"] = "application/x-www-form-urlencoded"
    for name, value in urllib.request.OpenerDirector().addheaders:
        headers.setdefault(name, value)
    return {name.title(): value for name, value in headers.items()}


def _exchange(
    req: urllib.request.Request, timeout: float
) -> tuple[int, str, http.client.HTTPMessage, bytes]:
    """One request on its own connection, closed here once the whole answer is read."""
    parts = urllib.parse.urlsplit(req.full_url)
    if parts.scheme == "https":
        from agent.ssl_verify import install_truststore

        install_truststore()
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname, parts.port, timeout=timeout
        )
    else:
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        try:
            conn.request(req.get_method(), req.selector, body=req.data, headers=_headers(req))
        except OSError as exc:
            raise urllib.error.URLError(exc) from exc
        resp = conn.getresponse()
        try:
            body = resp.read()
        except (OSError, http.client.HTTPException):
            if 200 <= resp.status < 300:
                raise
            body = b""
        return resp.status, resp.reason, resp.headers, body
    finally:
        conn.close()


def _via_urllib(req: urllib.request.Request, timeout: float) -> Answer:
    from hermes_cli.urllib_security import open_credentialed_url

    try:
        with open_credentialed_url(req, timeout=timeout) as resp:
            return Answer(resp.status, resp.read())
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read()
        except Exception:
            body = b""
        return Answer(exc.code, body)
