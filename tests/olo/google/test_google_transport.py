"""Google HTTP connections: Olo closes every one itself.

Under WSL's virtioproxy networking, a connection that the remote end closes
first strands one Windows port for good. These tests run against a real
HTTP/1.1 keep-alive server, which, like Google, closes a connection only when
the client asks it to with ``Connection: close``. For each connection the
server records its requests and whether the client closed it (end of stream)
or the server did.
"""
from __future__ import annotations

import json
import ssl
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from olo.adapters import SourceError
from olo.google.credentials import GoogleAuthRevoked
from olo.google.http import GoogleClient, GoogleRateLimited
from olo.google.transport import fetch
from tests.olo.fake_google import FakeGoogleServer

_ANSWERS = {
    ("POST", "/token"): (200, {"access_token": "at-1", "expires_in": 3600, "token_type": "Bearer"}),
    ("POST", "/revoke"): (200, {}),
    ("GET", "/gmail/v1/users/me/profile"): (200, {"emailAddress": "owner@example.com", "historyId": "1"}),
    ("GET", "/calendar/v3/calendars/primary/events"): (200, {"items": []}),
}


class _KeepAliveGoogle(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        self.answers = dict(_ANSWERS)
        self.connections: list[dict] = []
        self.lock = threading.Lock()
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def setup(self) -> None:
                super().setup()
                self.record = {"requests": [], "closed_by": "server"}
                with server.lock:
                    server.connections.append(self.record)

            def handle_one_request(self) -> None:
                super().handle_one_request()
                if not self.raw_requestline:
                    self.record["closed_by"] = "client"

            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                path = self.path.split("?")[0]
                self.record["requests"].append((self.command, path))
                status, data = server.answers.get((self.command, path), (404, {"error": "not found"}))
                raw = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _answer

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def settled(self, count: int) -> list[dict]:
        """The connections, once *count* have been opened and every one has ended."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with self.lock:
                if len(self.connections) >= count and all(
                    c["closed_by"] == "client" for c in self.connections
                ):
                    return list(self.connections)
            time.sleep(0.02)
        with self.lock:
            return list(self.connections)


@pytest.fixture()
def google(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    server = _KeepAliveGoogle()
    fake = FakeGoogleServer()   # not started: only its credential helpers, aimed at *server*
    fake.port = server.server_address[1]
    fake.make_saved_credentials("alias", tmp_path / "home", monkeypatch)
    yield server, fake
    server.shutdown()
    server.server_close()


def _closers(connections: list[dict]) -> list[str]:
    return [c["closed_by"] for c in connections]


def test_reads_and_the_token_refresh_are_each_one_connection_olo_closes(google) -> None:
    server, fake = google
    client = GoogleClient(fake.make_credentials("alias"))
    assert client.get_json("gmail", "/users/me/profile", [])["emailAddress"] == "owner@example.com"
    assert client.get_json("calendar", "/calendars/primary/events", [("maxResults", "1")]) == {"items": []}
    connections = server.settled(3)
    assert _closers(connections) == ["client"] * 3
    assert [c["requests"] for c in connections] == [
        [("POST", "/token")],
        [("GET", "/gmail/v1/users/me/profile")],
        [("GET", "/calendar/v3/calendars/primary/events")],
    ]


@pytest.mark.parametrize("status, raised", [(429, GoogleRateLimited), (500, SourceError)])
def test_error_answers_keep_their_mapping_and_close(google, status, raised) -> None:
    server, fake = google
    server.answers[("GET", "/gmail/v1/users/me/profile")] = (status, {"error": {"code": status}})
    with pytest.raises(raised):
        GoogleClient(fake.make_credentials("alias")).get_json("gmail", "/users/me/profile", [])
    assert _closers(server.settled(2)) == ["client", "client"]


def test_a_refused_refresh_is_still_revoked_auth_and_closes(google) -> None:
    server, fake = google
    server.answers[("POST", "/token")] = (400, {"error": "invalid_grant"})
    with pytest.raises(GoogleAuthRevoked):
        GoogleClient(fake.make_credentials("alias")).get_json("gmail", "/users/me/profile", [])
    assert [c["requests"] for c in server.settled(1)] == [[("POST", "/token")]]
    assert _closers(server.connections) == ["client"]


def test_the_connect_flow_profile_and_revoke_close_their_connections(google) -> None:
    from olo.google.oauth import _get_profile, revoke_token

    server, _ = google
    assert _get_profile("at-1", api_base_override=server.base_url) == "owner@example.com"
    revoke_token("at-1", api_base_override=server.base_url)
    connections = server.settled(2)
    assert _closers(connections) == ["client", "client"]
    assert [c["requests"] for c in connections] == [
        [("GET", "/gmail/v1/users/me/profile")], [("POST", "/revoke")]]


def test_the_executors_google_calls_close_their_connections(google) -> None:
    from olo.executor import gmail_token, google_api

    server, _ = google
    status, data = google_api.call(
        google_api.Endpoint(False, "127.0.0.1", server.server_address[1]), "GET",
        "/gmail/v1/users/me/profile", token="at-1", budget=google_api.Budget(30, 1))
    assert (status, data["emailAddress"]) == (200, "owner@example.com")
    assert gmail_token._post(f"{server.base_url}/token", {"grant_type": "refresh_token"})[0] == 200
    assert _closers(server.settled(2)) == ["client", "client"]


def test_tls_is_still_verified(tmp_path: Path) -> None:
    """A certificate nobody trusts is refused before any request is sent."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from ipaddress import ip_address

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    (tmp_path / "c.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tmp_path / "k.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    server = _KeepAliveGoogle()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    try:
        url = f"https://127.0.0.1:{server.server_address[1]}/gmail/v1/users/me/profile"
        with pytest.raises(urllib.error.URLError) as exc_info:
            fetch(urllib.request.Request(url), timeout=5)
        assert isinstance(exc_info.value.reason, ssl.SSLCertVerificationError)
        assert all(not c["requests"] for c in server.connections)
    finally:
        server.shutdown()
        server.server_close()
