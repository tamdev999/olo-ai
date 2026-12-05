"""The executor's own grants, ``gmail.compose`` and ``calendar.events``: consent once to each,
then keep its access token current.

Run as the executor's user (``install.launch_argv``), never as root::

    gmail-consent <config.json> <client.json>
    calendar-consent <config.json> <client.json>
                                   prints the consent URL; takes Google's answer at a loopback
                                   port, or its address pasted on the terminal

    gmail-refresh <config.json>
    calendar-refresh <config.json> renews the access token when it is near its end

Each grant is the executor's alone (docs/olo/m4/ACTION_BOUNDARY.md §9.3, §10.4), a separate
consent with its own files, beside its writer's credential in the executor's private
``credentials/`` directory (``Target``):

- the grant (``gmail_compose_grant.json``, ``calendar_events_grant.json``): the account, the
  OAuth client, the refresh token and when it was granted.  Read by this module only.
- the writer's credential (``gmail_compose.json``; the Calendar writer's is named by
  ``calendar.credential``): the account, the one scope, the current access token and its
  end, the file the writer reads (``google_api.access_token``).

Consent asks Google for the one scope and nothing else, without ``include_granted_scopes``.
A grant is kept only when Google granted exactly that scope and the token opens the
configured account: the business mailbox, or the business calendar as its owner; otherwise
nothing is written.  A grant is
never revoked here: with an OAuth client shared with ingestion, revoking one token may end
the other grant too, so revoking is a person's decision.

Every file is written whole (a private temporary file, fsynced, renamed into place), and
only after its path is walked as the writer walks it (``credential_problems``: no symbolic
link, every directory root's or the executor's, the directory and files closed to group and
others).  No token, client secret or full address is printed.

Exit status: 0 done, 1 refused, 2 usage, 3 Google unavailable, 4 consent needed again (the
grant was revoked or has expired: a Google app in Testing ends it after 7 days).

Standard library only: the executor runs from a root-owned copy with ``python -I -S``.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import http.server
import json
import os
import secrets
import select
import ssl
import sys
import time
import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional, TextIO

from olo.executor import calendar_move, gmail_drafts
from olo.executor.google_api import CALL_TIMEOUT, credential_problems, loopback_api

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
GRANT_FILE = "gmail_compose_grant.json"
CALENDAR_GRANT_FILE = "calendar_events_grant.json"
#: How long consent waits for the browser's redirect.
CONSENT_SECONDS = 900.0
#: The access token is renewed when it ends sooner than this; the refresh timer runs more
#: often than (token life - RENEW_BEFORE), so the writer never holds an expired token.
RENEW_BEFORE = timedelta(minutes=35)
#: A grant older than this is reported: a Google app in Testing ends it after 7 days.
GRANT_WARN_AGE = timedelta(days=5)
MAX_ANSWER = 64 * 1024


class Refused(Exception):
    """Nothing was written, and doing it again unchanged will not help."""

    status = 1


class Unavailable(Refused):
    """Google could not be reached or did not answer usefully; nothing was written."""

    status = 3


class ConsentNeeded(Refused):
    """The grant was revoked or has expired; a person must consent again."""

    status = 4


@dataclass(frozen=True)
class Client:
    client_id: str
    client_secret: str


def grant_path(credential: Path, name: str = GRANT_FILE) -> Path:
    return credential.parent / name


@dataclass(frozen=True)
class Target:
    """One of the executor's grants: its scope, the account it must open, and its files."""

    command: str  # "gmail" or "calendar": gmail-consent, calendar-refresh, ...
    label: str  # the scope's short name, as said to a person
    scope: str
    account: str
    credential: Path
    grant_file: str
    holder: str  # what to sign in as
    opens: Callable[[str], bool]  # the access token opens the account

    @property
    def grant(self) -> Path:
        return grant_path(self.credential, self.grant_file)


def target(cfg: Any, which: str = "gmail", *, api: Optional[str] = None) -> Target:
    """The grant *which* names, as *cfg* configures it (*api*: a loopback fake's, for tests)."""
    if which == "calendar":
        cal = cfg.calendar
        if cal is None:
            raise Refused("the configuration names no calendar writer")
        moves = calendar_move.CalendarMoves(
            cal.credential, cal.account, api=api or calendar_move.API
        )
        return Target(
            "calendar",
            "calendar.events",
            calendar_move.SCOPE,
            cal.account,
            cal.credential,
            CALENDAR_GRANT_FILE,
            "the business calendar's owner",
            moves.owns,
        )
    if not (cfg.credential and cfg.gmail_account):
        raise Refused("the configuration names no credential path or business mailbox")
    drafts = gmail_drafts.GmailDrafts(
        cfg.credential, cfg.gmail_account, api=api or gmail_drafts.API
    )
    return Target(
        "gmail",
        "gmail.compose",
        gmail_drafts.SCOPE,
        cfg.gmail_account,
        cfg.credential,
        GRANT_FILE,
        "the business mailbox",
        lambda token: drafts.mailbox_of(token).lower() == cfg.gmail_account.lower(),
    )


def masked(address: str) -> str:
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}"


def parse_client(text: str) -> Client:
    """The OAuth client: Google's download (``{"installed": {...}}``) or the two fields."""
    try:
        data = json.loads(text)
    except ValueError:
        raise Refused("the OAuth client on stdin is not JSON") from None
    if isinstance(data, dict) and isinstance(data.get("installed"), dict):
        data = data["installed"]
    cid = data.get("client_id") if isinstance(data, dict) else None
    secret = data.get("client_secret") if isinstance(data, dict) else None
    if not (isinstance(cid, str) and cid and isinstance(secret, str) and secret):
        raise Refused("the OAuth client needs client_id and client_secret")
    return Client(cid, secret)


# ── files ────────────────────────────────────────────────────────────────────


def _path_problems(path: Path, me: int) -> list[str]:
    """``credential_problems`` for *path*, which need not exist yet."""
    missing = not os.path.lexists(path)
    return [
        p
        for p in credential_problems(path, me)
        if not (missing and p.startswith(f"{path} cannot be examined"))
    ]


def _keep(path: Path, data: dict[str, Any]) -> None:
    """Write *data* to *path* whole: private temporary file, fsync, rename, directory fsync."""
    problems = _path_problems(path, os.geteuid())
    if problems:
        raise Refused(f"not written: {problems[0]}")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    dfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def _read(path: Path) -> dict[str, Any]:
    problems = credential_problems(path, os.geteuid())
    if problems:
        raise Refused(f"not read: {problems[0]}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"{path.name} cannot be read ({type(exc).__name__})") from None
    if not isinstance(data, dict):
        raise Refused(f"{path.name} is not a JSON object")
    return data


def _access_file(
    t: Target, token: str, expires_in: int, now: datetime
) -> dict[str, Any]:
    return {
        "account": t.account,
        "scopes": [t.scope],
        "access_token": token,
        "expires_at": (now + timedelta(seconds=expires_in)).isoformat(),
    }


# ── Google's token endpoint ──────────────────────────────────────────────────


def _post(url: str, form: dict[str, str]) -> tuple[int, Any]:
    """POST *form* to Google's token endpoint (or a loopback fake in tests); no redirect is
    followed.  Unavailable when no complete answer came back."""
    parts = urllib.parse.urlsplit(url)
    if url != TOKEN_URL and not loopback_api(f"{parts.scheme}://{parts.netloc}"):
        raise ValueError(f"the token endpoint must be {TOKEN_URL}")
    conn = (
        http.client.HTTPSConnection(
            parts.hostname,
            parts.port,
            timeout=CALL_TIMEOUT,
            context=ssl.create_default_context(),
        )
        if parts.scheme == "https"
        else http.client.HTTPConnection(
            parts.hostname, parts.port, timeout=CALL_TIMEOUT
        )
    )
    try:
        conn.request(
            "POST",
            parts.path,
            body=urllib.parse.urlencode(form).encode("ascii"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        resp = conn.getresponse()
        raw = resp.read(MAX_ANSWER + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise Unavailable(
            f"Google's token endpoint: no answer ({type(exc).__name__})"
        ) from None
    finally:
        conn.close()
    if len(raw) > MAX_ANSWER:
        raise Unavailable("Google's token endpoint: answer too large")
    try:
        return resp.status, json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return resp.status, None


def _tokens(
    t: Target, status: int, data: Any, *, refreshing: bool
) -> tuple[str, int, str]:
    """(access token, seconds it lasts, refresh token or "") from a token answer, or the
    refusal.  A scope other than exactly *t*'s is refused."""
    err = data.get("error") if isinstance(data, dict) else None
    if status != 200 or err:
        if refreshing and err == "invalid_grant":
            raise ConsentNeeded(
                "Google no longer honours the executor's grant (revoked, or ended: a Google"
                f" app in Testing ends it after 7 days); run {t.command}-consent again"
            )
        if status >= 500 or status in (408, 429) or data is None:
            raise Unavailable(f"Google's token endpoint answered {status}")
        raise Refused(f"Google refused the token request: {status} {err or ''}".strip())
    access, life = data.get("access_token"), data.get("expires_in")
    if not (isinstance(access, str) and access and isinstance(life, int) and life > 60):
        raise Refused("Google's token answer has no usable access token")
    scope = data.get("scope")
    if not refreshing or scope is not None:
        granted = set(scope.split()) if isinstance(scope, str) else set()
        if granted != {t.scope}:
            named = ", ".join(sorted(s.rsplit("/", 1)[-1] for s in granted)) or "none"
            raise Refused(
                f"Google granted {named}; the executor keeps only a {t.label}-only grant"
                " (nothing was written)"
            )
    refresh = data.get("refresh_token")
    return access, life, refresh if isinstance(refresh, str) else ""


# ── consent ──────────────────────────────────────────────────────────────────


class _Callback(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        ours = query.get("state") == self.server.state  # type: ignore[attr-defined]
        if ours:
            self.server.answer = query  # type: ignore[attr-defined]
        body = (
            b"Olo: the executor received Google's answer. You can close this tab."
            if ours
            else b"Not this consent."
        )
        self.send_response(200 if ours else 400)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: Any) -> None:
        pass


def _await_code(
    server: http.server.HTTPServer,
    seconds: float,
    paste: Optional[TextIO],
    tell: Callable[[str], None],
) -> dict[str, str]:
    """Google's answer: the browser's redirect to the loopback port, or the address it was
    sent to, pasted on *paste* (where a browser cannot reach this host's loopback, as from
    Windows into WSL).  Either must carry this consent's state."""
    deadline = time.monotonic() + seconds
    server.timeout = 1.0
    typed, fd = "", paste.fileno() if paste is not None else None
    while server.answer is None:  # type: ignore[attr-defined]
        left = deadline - time.monotonic()
        if left <= 0:
            raise Refused("no answer from the browser in time; nothing was written")
        watch = [server.socket] + ([fd] if fd is not None else [])
        ready = select.select(watch, [], [], min(1.0, left))[0]
        if server.socket in ready:
            server.handle_request()
        if fd is not None and fd in ready:
            # Read the descriptor itself: a buffered reader would hold a second line that
            # select() never reports.
            chunk = os.read(fd, 8192).decode("utf-8", "replace")
            if not chunk:
                fd = None  # closed: the loopback alone remains
            typed += chunk
            while "\n" in typed and server.answer is None:  # type: ignore[attr-defined]
                line, typed = typed.split("\n", 1)
                _take_pasted(server, line, tell)
    return server.answer  # type: ignore[attr-defined]


def _take_pasted(
    server: http.server.HTTPServer, line: str, tell: Callable[[str], None]
) -> None:
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(line.strip()).query))
    if query.get("state") == server.state:  # type: ignore[attr-defined]
        server.answer = query  # type: ignore[attr-defined]
    elif line.strip():
        tell("that is not this consent's address; paste the one the browser shows")


def consent(
    cfg: Any,
    client: Client,
    announce: Callable[[str], None],
    *,
    which: str = "gmail",
    auth_url: str = AUTH_URL,
    token_url: str = TOKEN_URL,
    api: Optional[str] = None,
    seconds: float = CONSENT_SECONDS,
    paste: Optional[TextIO] = None,
    tell: Callable[[str], None] = lambda _m: None,
) -> str:
    """Ask the account's owner for the executor's grant *which* names (PKCE, loopback
    redirect or the pasted address), and keep it only if it is exactly that scope for that
    account."""
    t = target(cfg, which, api=api)
    for path in (t.credential, t.grant):
        problems = _path_problems(path, os.geteuid())
        if problems:
            raise Refused(f"nothing was asked: {problems[0]}")
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    server = http.server.HTTPServer(("127.0.0.1", 0), _Callback)
    server.state, server.answer = secrets.token_urlsafe(24), None  # type: ignore[attr-defined]
    redirect = f"http://127.0.0.1:{server.server_address[1]}/"
    try:
        announce(
            auth_url
            + "?"
            + urllib.parse.urlencode(
                {
                    "response_type": "code",
                    "client_id": client.client_id,
                    "redirect_uri": redirect,
                    "scope": t.scope,
                    "state": server.state,  # type: ignore[attr-defined]
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "access_type": "offline",
                    "prompt": "consent",
                    "login_hint": t.account,
                }
            )
        )
        answer = _await_code(server, seconds, paste, tell)
    finally:
        server.server_close()
    if answer.get("error") or not answer.get("code"):
        raise Refused(f"consent not given ({answer.get('error', 'no code')})")
    now = datetime.now(UTC)
    access, life, refresh = _tokens(
        t,
        *_post(
            token_url,
            {
                "grant_type": "authorization_code",
                "code": answer["code"],
                "code_verifier": verifier,
                "redirect_uri": redirect,
                "client_id": client.client_id,
                "client_secret": client.client_secret,
            },
        ),
        refreshing=False,
    )
    if not refresh:
        raise Refused("Google returned no refresh token; nothing was written")
    if not t.opens(access):
        raise Refused(
            f"the grant does not open {masked(t.account)}; nothing was written"
            f" (sign in as {t.holder})"
        )
    _keep(
        t.grant,
        {
            "account": t.account,
            "scopes": [t.scope],
            "client_id": client.client_id,
            "client_secret": client.client_secret,
            "refresh_token": refresh,
            "granted_at": now.isoformat(),
        },
    )
    _keep(t.credential, _access_file(t, access, life, now))
    return (
        f"the executor's {t.label} grant for {masked(t.account)} is kept;"
        f" its access token lasts until {(now + timedelta(seconds=life)).isoformat()}"
    )


# ── refresh ──────────────────────────────────────────────────────────────────


def _current_until(credential: Path) -> Optional[datetime]:
    """When the access token the writer holds ends, or None if there is none it would use."""
    if not os.path.lexists(credential):
        return None
    try:
        held = _read(credential)
        return datetime.fromisoformat(held["expires_at"])
    except (Refused, KeyError, TypeError, ValueError):
        return None


def refresh(
    cfg: Any,
    *,
    which: str = "gmail",
    token_url: str = TOKEN_URL,
    force: bool = False,
    warn: Callable[[str], None] = lambda _m: None,
) -> str:
    """Renew the writer's access token from the executor's grant *which* names when it ends
    within RENEW_BEFORE (or *force*)."""
    t = target(cfg, which)
    grant = _read(t.grant)
    if str(grant.get("account", "")).lower() != t.account.lower():
        raise Refused(f"the executor's grant is for another account than {t.holder}'s")
    if grant.get("scopes") != [t.scope] or not grant.get("refresh_token"):
        raise Refused(f"the executor's grant is not a {t.label} grant")
    now = datetime.now(UTC)
    granted = datetime.fromisoformat(grant["granted_at"])
    if now - granted > GRANT_WARN_AGE:
        warn(
            f"the executor's grant is {(now - granted).days} days old; a Google app in Testing"
            f" ends it after 7 days (then run {t.command}-consent again)"
        )
    until = _current_until(t.credential)
    if until is not None and until - now > RENEW_BEFORE and not force:
        return f"the access token is current until {until.isoformat()}"
    access, life, rotated = _tokens(
        t,
        *_post(
            token_url,
            {
                "grant_type": "refresh_token",
                "refresh_token": grant["refresh_token"],
                "client_id": grant["client_id"],
                "client_secret": grant["client_secret"],
            },
        ),
        refreshing=True,
    )
    if rotated and rotated != grant["refresh_token"]:
        _keep(t.grant, {**grant, "refresh_token": rotated})
    _keep(t.credential, _access_file(t, access, life, now))
    return f"renewed; the access token lasts until {(now + timedelta(seconds=life)).isoformat()}"


def _consent_command(
    cfg: Any, which: str, client_file: Path, tell: Callable[[str], None]
) -> str:
    """``gmail-consent`` or ``calendar-consent`` on a terminal: the URL on stdout, guidance
    on stderr, and the redirect's address accepted when pasted (a terminal only)."""
    try:
        client = parse_client(client_file.read_text(encoding="utf-8")[:MAX_ANSWER])
    except OSError as exc:
        raise Refused(
            f"the OAuth client file cannot be read ({exc.strerror})"
        ) from None
    paste = sys.stdin if sys.stdin.isatty() else None
    holder = target(cfg, which).holder

    def announce(url: str) -> None:
        tell(f"open this address, sign in as {holder} and allow access:")
        print(url, flush=True)
        if paste is not None:
            tell(
                "if the browser then cannot open its 127.0.0.1 page, paste that page's full"
                " address here and press Enter"
            )

    return consent(cfg, client, announce, which=which, paste=paste, tell=tell)


def main(args: list[str]) -> int:
    """``<gmail|calendar>-consent <config> <client.json>`` or ``<gmail|calendar>-refresh
    <config>`` (``olo.executor.__main__``)."""
    from olo.executor.config import Config

    command, cfg = args[0], Config.load(Path(args[1]))
    if os.geteuid() == 0:
        print(
            f"olo executor: {command}: run as the executor's user, not root",
            file=sys.stderr,
        )
        return 1

    def tell(message: str) -> None:
        print(f"olo executor: {message}", file=sys.stderr, flush=True)

    which, _, step = command.partition("-")
    try:
        if step == "consent":
            done = _consent_command(cfg, which, Path(args[2]), tell)
        else:
            done = refresh(cfg, which=which, warn=tell)
    except Refused as exc:
        print(f"olo executor: {command}: {exc}", file=sys.stderr)
        return exc.status
    print(f"olo executor: {command}: {done}", file=sys.stderr)
    return 0
