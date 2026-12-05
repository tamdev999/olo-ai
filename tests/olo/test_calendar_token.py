"""The executor's own calendar.events grant (``olo.executor.gmail_token``, ``calendar-consent``
and ``calendar-refresh``; ACTION_BOUNDARY §10.4), against a loopback fake of Google's token
endpoint and the strict fake Calendar.

- Consent asks for calendar.events alone (PKCE, offline, the calendar's account as the hint)
  and keeps a grant only when Google granted exactly that scope to the owner of the business
  calendar: a broader grant, or the grant of someone the calendar is only shared with, keeps
  nothing.
- The kept access token is the one the Calendar writer uses: a move is made with it.
- It is a grant of its own, in files of its own: the Gmail grant is neither read nor written.
- Refresh renews only near the token's end and, on a revoked or ended grant, asks for
  ``calendar-consent`` again.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import threading
import urllib.parse
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from olo.executor import calendar_move, config, gmail_token, install
from olo.executor.gmail_token import ConsentNeeded, Refused
from olo.executor.protocol import MOVE_OPERATION
from tests.olo.fake_calendar import EVENTS, FakeCalendarServer

pytestmark = pytest.mark.platforms("linux")

ACCOUNT = "frontdesk@example.com"
CLIENT = gmail_token.Client("client-for-tests.apps.example", "client-secret-for-tests")
CODE = "an-authorisation-code"
FULL = "https://www.googleapis.com/auth/calendar"
FROM = {"start": "2026-12-15T10:00:00-05:00", "end": "2026-12-15T11:00:00-05:00"}
TO = {"start": "2026-12-17T10:00:00-05:00", "end": "2026-12-17T11:00:00-05:00"}


class FakeToken:
    """Google's token endpoint, strictly: PKCE, the client, and known refresh tokens; its
    access tokens are the fake Calendar's."""

    def __init__(self, cal) -> None:
        self.cal = cal
        self.scopes = (EVENTS,)
        self.shared = False  # the person who consents only shares the calendar
        self.challenge = ""
        self.refresh_tokens = {"refresh-1"}

    def answer(self, form: dict) -> tuple[int, dict]:
        if (form.get("client_id"), form.get("client_secret")) != (
            CLIENT.client_id,
            CLIENT.client_secret,
        ):
            return 401, {"error": "invalid_client"}
        if form.get("grant_type") == "authorization_code":
            verifier = form.get("code_verifier", "")
            made = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .rstrip(b"=")
                .decode()
            )
            if form.get("code") != CODE or made != self.challenge:
                return 400, {"error": "invalid_grant"}
            return 200, {**self._tokens(), "refresh_token": "refresh-1"}
        if form.get("grant_type") == "refresh_token":
            if form.get("refresh_token") not in self.refresh_tokens:
                return 400, {"error": "invalid_grant"}
            return 200, self._tokens()
        return 400, {"error": "unsupported_grant_type"}

    def _tokens(self) -> dict:
        token = self.cal.token(self.scopes)
        if self.shared:
            self.cal.shared.add(token)
        return {
            "access_token": token,
            "expires_in": 3599,
            "scope": " ".join(self.scopes),
            "token_type": "Bearer",
        }


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", "0"))
        form = dict(urllib.parse.parse_qsl(self.rfile.read(n).decode()))
        status, obj = self.server.fake.answer(form)
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_a) -> None:
        pass


@pytest.fixture()
def cal():
    with FakeCalendarServer(ACCOUNT) as fake:
        fake.put(
            ACCOUNT, "ev1", FROM["start"], FROM["end"], time_zone="America/New_York"
        )
        yield fake
    assert fake.foreign == []


@pytest.fixture()
def google(cal):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.fake = FakeToken(cal)
    srv.fake.url = f"http://127.0.0.1:{srv.server_address[1]}/token"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.fake
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def cfg(tmp_path, cal) -> config.Config:
    home = tmp_path / "credentials"
    home.mkdir(mode=0o700)
    path = tmp_path / "executor.json"
    path.write_text(
        json.dumps(
            {
                "business_id": "acme",
                "allowed_uids": [1000],
                "operator_uids": [2000],
                "socket": str(tmp_path / "run" / "b.sock"),
                "operator_socket": str(tmp_path / "op" / "o.sock"),
                "ledger": str(tmp_path / "olo.db"),
                "store": str(tmp_path / "state" / "exec.db"),
                "calendar": {
                    "account": ACCOUNT,
                    "credential": str(home / "calendar_events.json"),
                },
                "test_only_calendar_api": cal.api,
            }
        )
    )
    return config.Config.load(path)


def _browser(google, seen: dict):
    """The person's browser: reads the consent URL, then Google redirects to the loopback."""

    def visit(url: str) -> None:
        q = {
            k: v[0]
            for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()
        }
        seen.update(q)
        google.challenge = q["code_challenge"]
        redirect = urllib.parse.urlsplit(q["redirect_uri"])

        def run() -> None:
            conn = http.client.HTTPConnection(
                redirect.hostname, redirect.port, timeout=10
            )
            conn.request(
                "GET",
                "/?" + urllib.parse.urlencode({"state": q["state"], "code": CODE}),
            )
            conn.getresponse()
            conn.close()

        threading.Thread(target=run, daemon=True).start()

    return visit


def _consent(cfg, google, cal, seen: dict) -> str:
    return gmail_token.consent(
        cfg,
        CLIENT,
        _browser(google, seen),
        which="calendar",
        token_url=google.url,
        api=cal.api,
        seconds=20,
    )


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_consent_keeps_a_calendar_events_grant_that_the_writer_moves_with(
    cfg, google, cal
) -> None:
    seen: dict = {}
    said = _consent(cfg, google, cal, seen)
    assert seen["scope"] == EVENTS and seen["login_hint"] == ACCOUNT
    assert seen["access_type"] == "offline" and "include_granted_scopes" not in seen
    credential = cfg.calendar.credential
    grant = json.loads((credential.parent / "calendar_events_grant.json").read_text())
    assert (grant["account"], grant["scopes"]) == (ACCOUNT, [EVENTS])
    assert _mode(credential) == 0o600
    assert ACCOUNT not in said and grant["refresh_token"] not in said
    assert not (credential.parent / gmail_token.GRANT_FILE).exists()
    writer = calendar_move.CalendarMoves(credential, ACCOUNT, api=cal.api)
    action = {
        "operation": MOVE_OPERATION,
        "calendar_id": ACCOUNT,
        "event_id": "ev1",
        "time_zone": "America/New_York",
        "from": FROM,
        "to": TO,
    }
    assert writer.create("req_" + "1" * 32, action).state == "valid"


@pytest.mark.parametrize("how", ["shared", "broader"])
def test_a_grant_that_is_not_the_calendar_owners_events_alone_keeps_nothing(
    cfg, google, cal, how
) -> None:
    if how == "shared":
        google.shared = True
    else:
        google.scopes = (EVENTS, FULL)
    with pytest.raises(Refused):
        _consent(cfg, google, cal, {})
    assert list(cfg.calendar.credential.parent.iterdir()) == []


def test_refresh_renews_near_the_end_and_asks_for_calendar_consent_when_revoked(
    cfg, google, cal
) -> None:
    _consent(cfg, google, cal, {})
    credential = cfg.calendar.credential
    assert "current until" in gmail_token.refresh(
        cfg, which="calendar", token_url=google.url
    )
    held = json.loads(credential.read_text())
    held["expires_at"] = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    credential.write_text(json.dumps(held))
    assert "renewed" in gmail_token.refresh(cfg, which="calendar", token_url=google.url)
    assert json.loads(credential.read_text())["access_token"] != held["access_token"]
    google.refresh_tokens = set()
    with pytest.raises(ConsentNeeded, match="calendar-consent"):
        gmail_token.refresh(cfg, which="calendar", token_url=google.url, force=True)


def test_without_a_calendar_writer_there_is_no_calendar_grant(tmp_path) -> None:
    path = tmp_path / "executor.json"
    path.write_text(
        json.dumps(
            {
                "business_id": "acme",
                "allowed_uids": [1000],
                "operator_uids": [2000],
                "socket": "/x/b.sock",
                "operator_socket": "/y/o.sock",
                "ledger": "/l/olo.db",
                "store": "/s/exec.db",
            }
        )
    )
    with pytest.raises(Refused, match="no calendar writer"):
        gmail_token.refresh(config.Config.load(path), which="calendar")


def test_the_calendar_refresh_unit_runs_calendar_refresh(tmp_path) -> None:
    units = install.token_units(tmp_path, "olo-x-exec", "olo-exec-x", which="calendar")
    service = units["olo-exec-x-calendar-token.service"]
    assert "calendar-refresh" in service and "gmail-refresh" not in service
    assert f"ReadWritePaths={tmp_path / 'credentials'}" in service
    assert "olo-exec-x-calendar-token.timer" in units
