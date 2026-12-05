"""The executor's own gmail.compose grant (``olo.executor.gmail_token``), against a loopback fake
of Google's token endpoint and the strict fake Gmail.

- Consent asks for gmail.compose alone (PKCE, offline, the business mailbox as the hint) and
  keeps a grant only when Google granted exactly that scope and the token opens the business
  mailbox; a broader grant, another mailbox, a denial or no refresh token keeps nothing.  A
  redirect carrying another state is not taken for the answer.
- The kept access token is the one the draft writer uses: a draft is made with it.
- Refresh renews only near the token's end, keeps a rotated refresh token, reports an old
  grant, and on a revoked or ended grant asks for consent again and leaves the file alone.
- Nothing is read from a grant file the executor's path walk does not trust, and no token,
  client secret or full address appears in what the commands say.
- The token endpoint is Google's or a loopback fake, and the refresh unit can write only the
  executor's credentials.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import threading
import urllib.parse
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from olo.executor import gmail_token, install, store
from olo.executor.gmail_token import ConsentNeeded, Refused
from tests.olo.fake_gmail import COMPOSE
from tests.olo.test_gmail_draft_writer import MAILBOX, GmailWorld, strict_fake

pytestmark = pytest.mark.platforms("linux")

SEND = "https://www.googleapis.com/auth/gmail.send"
CLIENT = gmail_token.Client("client-for-tests.apps.example", "client-secret-for-tests")
CODE = "an-authorisation-code"


class FakeToken:
    """Google's token endpoint, strictly: PKCE, the client, and known refresh tokens."""

    def __init__(self, gmail) -> None:
        self.gmail = gmail
        self.account, self.scopes = MAILBOX, (COMPOSE,)
        self.challenge = ""
        self.refresh_tokens = {"refresh-1"}
        self.rotate_to = ""
        self.give_refresh = True
        self.requests: list[dict] = []

    def answer(self, form: dict) -> tuple[int, dict]:
        self.requests.append(form)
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
            body = self._tokens()
            if self.give_refresh:
                body["refresh_token"] = "refresh-1"
            return 200, body
        if form.get("grant_type") == "refresh_token":
            if form.get("refresh_token") not in self.refresh_tokens:
                return 400, {"error": "invalid_grant"}
            body = self._tokens()
            if self.rotate_to:
                self.refresh_tokens = {self.rotate_to}
                body["refresh_token"] = self.rotate_to
            return 200, body
        return 400, {"error": "unsupported_grant_type"}

    def _tokens(self) -> dict:
        return {
            "access_token": self.gmail.token(self.account, self.scopes),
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
def gmail():
    yield from strict_fake()


@pytest.fixture()
def google(gmail):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    srv.fake = FakeToken(gmail)
    srv.fake.url = f"http://127.0.0.1:{srv.server_address[1]}/token"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.fake
    srv.shutdown()
    srv.server_close()


@pytest.fixture()
def world(tmp_path, gmail) -> GmailWorld:
    w = GmailWorld(tmp_path, gmail.api, gmail.token())
    w.credential.unlink()  # the executor has no grant until consent
    return w


def _browser(google, seen: dict, *, answer: dict | None = None, stray: bool = False):
    """The person's browser: reads the consent URL, then Google redirects to the loopback."""

    def visit(url: str) -> None:
        q = {
            k: v[0]
            for k, v in urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).items()
        }
        seen.update(q)
        google.challenge = q["code_challenge"]
        redirect = urllib.parse.urlsplit(q["redirect_uri"])

        def get(params: dict) -> int:
            conn = http.client.HTTPConnection(
                redirect.hostname, redirect.port, timeout=10
            )
            conn.request("GET", "/?" + urllib.parse.urlencode(params))
            status = conn.getresponse().status
            conn.close()
            return status

        def run() -> None:
            if stray:
                seen["stray_status"] = get({"state": "someone-else", "code": "x"})
            get(answer if answer is not None else {"state": q["state"], "code": CODE})

        threading.Thread(target=run, daemon=True).start()

    return visit


def _consent(world, google, gmail, **browser) -> str:
    seen: dict = {}
    out = gmail_token.consent(
        world.cfg,
        CLIENT,
        _browser(google, seen, **browser),
        token_url=google.url,
        api=gmail.api,
        seconds=20,
    )
    world.seen = seen
    return out


def _secrets(world, google) -> list[str]:
    grant = json.loads(gmail_token.grant_path(world.credential).read_text())
    access = json.loads(world.credential.read_text())["access_token"]
    return [grant["refresh_token"], CLIENT.client_secret, access, MAILBOX]


def _mode(path: Path) -> int:
    return path.stat().st_mode & 0o777


def test_consent_keeps_a_compose_only_grant_that_the_writer_uses(world, google, gmail):
    said = _consent(world, google, gmail)
    seen = world.seen
    assert seen["scope"] == COMPOSE and seen["access_type"] == "offline"
    assert seen["prompt"] == "consent" and seen["login_hint"] == MAILBOX
    assert (
        seen["code_challenge_method"] == "S256" and "include_granted_scopes" not in seen
    )

    grant_file = gmail_token.grant_path(world.credential)
    grant = json.loads(grant_file.read_text())
    assert (grant["account"], grant["scopes"]) == (MAILBOX, [COMPOSE])
    assert (
        grant["refresh_token"] == "refresh-1" and grant["client_id"] == CLIENT.client_id
    )
    access = json.loads(world.credential.read_text())
    assert (access["account"], access["scopes"]) == (MAILBOX, [COMPOSE])
    assert _mode(grant_file) == _mode(world.credential) == 0o600
    assert not any(s in said for s in _secrets(world, google))

    rid, _ = world.approved()
    done = world.execute(rid)
    assert done["ok"] and gmail.creates() == 1
    assert store.get(world.ex.db, rid)["state"] == "executed"


@pytest.mark.parametrize(
    "change",
    ["broader", "other_mailbox", "no_refresh_token", "denied"],
)
def test_consent_keeps_nothing_it_should_not(world, google, gmail, change):
    if change == "broader":
        google.scopes = (COMPOSE, SEND)
    elif change == "other_mailbox":
        google.account = "someone-else@example.com"
    elif change == "no_refresh_token":
        google.give_refresh = False

    if change == "denied":
        seen: dict = {}

        def visit(url: str) -> None:
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            _browser(
                google, seen, answer={"state": q["state"][0], "error": "access_denied"}
            )(url)

        with pytest.raises(Refused):
            gmail_token.consent(
                world.cfg,
                CLIENT,
                visit,
                token_url=google.url,
                api=gmail.api,
                seconds=20,
            )
        assert google.requests == []
    else:
        with pytest.raises(Refused) as exc:
            _consent(world, google, gmail)
        assert MAILBOX not in str(exc.value)
    assert not world.credential.exists()
    assert not gmail_token.grant_path(world.credential).exists()


def test_a_redirect_with_another_state_is_not_the_answer(world, google, gmail):
    _consent(world, google, gmail, stray=True)
    assert world.seen["stray_status"] == 400
    assert world.credential.exists()


def test_consent_takes_the_pasted_address_when_the_loopback_is_unreachable(
    world, google, gmail
):
    """A browser on Windows cannot reach WSL's loopback: the person pastes the address."""
    r, w = os.pipe()
    told: list[str] = []
    with os.fdopen(r, "r") as paste, os.fdopen(w, "w") as typed:

        def visit(url: str) -> None:
            q = {
                k: v[0]
                for k, v in urllib.parse.parse_qs(
                    urllib.parse.urlsplit(url).query
                ).items()
            }
            google.challenge = q["code_challenge"]
            typed.write(f"{q['redirect_uri']}?state=another&code=x\n")
            sent = urllib.parse.urlencode({"state": q["state"], "code": CODE})
            typed.write(f"{q['redirect_uri']}?{sent}\n")
            typed.flush()

        gmail_token.consent(
            world.cfg,
            CLIENT,
            visit,
            token_url=google.url,
            api=gmail.api,
            seconds=20,
            paste=paste,
            tell=told.append,
        )
    assert len(told) == 1 and "not this consent" in told[0]
    assert json.loads(world.credential.read_text())["scopes"] == [COMPOSE]
    rid, _ = world.approved()
    assert world.execute(rid)["ok"] and gmail.creates() == 1


def _expire_soon(world, minutes: int) -> None:
    held = json.loads(world.credential.read_text())
    held["expires_at"] = (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()
    world.credential.write_text(json.dumps(held))


def test_refresh_renews_only_near_the_end_and_keeps_a_rotated_token(
    world, google, gmail
):
    _consent(world, google, gmail)
    before = json.loads(world.credential.read_text())["access_token"]
    assert "current until" in gmail_token.refresh(world.cfg, token_url=google.url)
    assert len(google.requests) == 1  # the consent's exchange only

    _expire_soon(world, 10)
    google.rotate_to = "refresh-2"
    warnings: list[str] = []
    said = gmail_token.refresh(world.cfg, token_url=google.url, warn=warnings.append)
    assert said.startswith("renewed") and warnings == []
    assert google.requests[-1]["grant_type"] == "refresh_token"
    after = json.loads(world.credential.read_text())
    assert after["access_token"] != before and after["scopes"] == [COMPOSE]
    grant_file = gmail_token.grant_path(world.credential)
    assert json.loads(grant_file.read_text())["refresh_token"] == "refresh-2"
    assert _mode(grant_file) == _mode(world.credential) == 0o600
    assert not any(s in said for s in _secrets(world, google))

    grant = json.loads(grant_file.read_text())
    grant["granted_at"] = (datetime.now(UTC) - timedelta(days=6)).isoformat()
    grant_file.write_text(json.dumps(grant))
    gmail_token.refresh(world.cfg, token_url=google.url, warn=warnings.append)
    assert len(warnings) == 1 and "7 days" in warnings[0]

    rid, _ = world.approved()
    assert world.execute(rid)["ok"] and gmail.creates() == 1


def test_a_revoked_grant_asks_for_consent_and_leaves_the_token(world, google, gmail):
    _consent(world, google, gmail)
    _expire_soon(world, 10)
    held = world.credential.read_text()
    google.refresh_tokens = set()  # revoked, or ended after 7 days in Testing
    with pytest.raises(ConsentNeeded) as exc:
        gmail_token.refresh(world.cfg, token_url=google.url)
    assert exc.value.status == 4
    assert world.credential.read_text() == held


@pytest.mark.parametrize("how", ["group_readable", "symlink"])
def test_refresh_reads_no_grant_it_cannot_trust(world, google, gmail, how):
    _consent(world, google, gmail)
    _expire_soon(world, 10)
    grant_file = gmail_token.grant_path(world.credential)
    if how == "group_readable":
        grant_file.chmod(0o640)
    else:
        moved = grant_file.with_name("elsewhere.json")
        grant_file.rename(moved)
        grant_file.symlink_to(moved)
    with pytest.raises(Refused):
        gmail_token.refresh(world.cfg, token_url=google.url)
    assert len(google.requests) == 1


def test_the_token_endpoint_is_googles_or_a_loopback_fake():
    with pytest.raises(ValueError):
        gmail_token._post("https://oauth2.example.com/token", {})
    with pytest.raises(ValueError):
        gmail_token._post("http://10.0.0.1:8080/token", {})


@pytest.mark.skipif(os.geteuid() != 0, reason="the refusal is of root")
def test_the_commands_refuse_to_run_as_root(world, capsys):
    from olo.executor.__main__ import main

    assert main(["gmail-refresh", str(world.cfg_path)]) == 1
    assert "not root" in capsys.readouterr().err


def test_the_refresh_unit_writes_only_the_executors_credentials(tmp_path):
    units = install.token_units(
        tmp_path, "exec-user", "olo-exec-acme", python="/usr/bin/python3"
    )
    service = units["olo-exec-acme-token.service"]
    lines = dict(line.split("=", 1) for line in service.splitlines() if "=" in line)
    assert lines["User"] == "exec-user" and lines["ProtectSystem"] == "strict"
    assert lines["ReadWritePaths"] == str(tmp_path / "credentials")
    assert lines["ExecStart"].endswith(f"gmail-refresh {tmp_path / 'executor.json'}")
    assert "OnUnitActiveSec=15min" in units["olo-exec-acme-token.timer"]
