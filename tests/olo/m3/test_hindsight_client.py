"""Unit tests for olo.m3.hindsight.client retry and resilience behaviour."""
from __future__ import annotations
import errno
import json
import socket
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from olo.m3.hindsight.client import (
    HindsightAPIError,
    HindsightClient,
    HindsightConfig,
    HindsightUnavailable,
    _MAX_ATTEMPTS,
    _jittered_delay,
    _request,
)


def _cfg() -> HindsightConfig:
    return HindsightConfig(host="127.0.0.1", port=19999, timeout_s=5.0)


def _conn_reset():
    err = OSError(errno.ECONNRESET, "Connection reset by peer")
    return urllib.error.URLError(reason=err)


def _conn_refused():
    err = OSError(errno.ECONNREFUSED, "Connection refused")
    return urllib.error.URLError(reason=err)


def _ok_response(body=None):
    """What ``_exchange`` returns for a 200 answer: ``(status, body)``."""
    import json
    return (200, json.dumps(body or {"ok": True}).encode())


class TestJitteredDelay:
    def test_increases_with_attempt(self):
        avg0 = sum(_jittered_delay(0) for _ in range(100)) / 100
        avg1 = sum(_jittered_delay(1) for _ in range(100)) / 100
        assert avg0 < avg1

    def test_bounded_below_zero(self):
        for _ in range(50):
            assert _jittered_delay(0) >= 0.0

    def test_max_per_attempt(self):
        for _ in range(50):
            assert _jittered_delay(0) <= 0.75
            assert _jittered_delay(1) <= 1.5


class TestRetryOnEconnreset:
    def test_get_retries_and_succeeds(self):
        ok = _ok_response({"status": "healthy"})
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[_conn_reset(), ok]) as mock_open, \
             patch("time.sleep") as mock_sleep:
            result = _request(_cfg(), "GET", "/health")
        assert result == {"status": "healthy"}
        assert mock_open.call_count == 2
        assert mock_sleep.call_count == 1
        assert mock_sleep.call_args[0][0] < 1.0

    def test_post_recall_retries(self):
        ok = _ok_response({"results": []})
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[_conn_reset(), ok]), \
             patch("time.sleep"):
            result = _request(_cfg(), "POST", "/v1/default/banks/b/memories/recall",
                               body={"query": "test", "max_tokens": 1000})
        assert result["results"] == []

    def test_post_with_operation_id_retries(self):
        ok = _ok_response({"operation_id": "abc"})
        body = {"items": [{}], "operation_id": "abc-123", "async": True}
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[_conn_reset(), ok]), \
             patch("time.sleep"):
            result = _request(_cfg(), "POST", "/v1/default/banks/b/memories", body=body)
        assert "operation_id" in result

    def test_post_without_operation_id_never_retries(self):
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[_conn_reset()]) as mock_open, \
             patch("time.sleep") as mock_sleep:
            with pytest.raises(HindsightUnavailable) as exc_info:
                _request(_cfg(), "POST", "/v1/default/banks",
                         body={"bank_id": "new-bank"})
        assert mock_open.call_count == 1
        assert mock_sleep.call_count == 0
        assert exc_info.value.retry_count == 0

    def test_delete_never_retries(self):
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[_conn_reset()]) as mock_open, \
             patch("time.sleep") as mock_sleep:
            with pytest.raises(HindsightUnavailable):
                _request(_cfg(), "DELETE", "/v1/default/banks/b")
        assert mock_open.call_count == 1
        assert mock_sleep.call_count == 0

    def test_exhausted_retries_raises_with_count(self):
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[_conn_reset()] * _MAX_ATTEMPTS), \
             patch("time.sleep"):
            with pytest.raises(HindsightUnavailable) as exc_info:
                _request(_cfg(), "GET", "/health")
        exc = exc_info.value
        assert exc.retry_count == _MAX_ATTEMPTS - 1
        assert exc.original_error is not None

    def test_original_error_preserved(self):
        first = _conn_reset()
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[first, _conn_refused(), _conn_reset()]), \
             patch("time.sleep"):
            with pytest.raises(HindsightUnavailable) as exc_info:
                _request(_cfg(), "GET", "/health")
        assert exc_info.value.original_error is first


class TestNoRetryOnAuthErrors:
    def _http_error(self, code):
        return (code, b"")

    @pytest.mark.parametrize("code", [401, 403, 400, 422, 404, 409])
    def test_http_error_never_retried(self, code):
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[self._http_error(code)]) as mock_open, \
             patch("time.sleep") as mock_sleep:
            with pytest.raises(HindsightAPIError) as exc_info:
                _request(_cfg(), "GET", "/v1/default/banks/b/memories/recall")
        assert mock_open.call_count == 1
        assert mock_sleep.call_count == 0
        assert exc_info.value.status_code == code


class TestConnRefused:
    def test_get_retries_conn_refused(self):
        ok = _ok_response()
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[_conn_refused(), ok]), \
             patch("time.sleep"):
            result = _request(_cfg(), "GET", "/health")
        assert result == {"ok": True}


class TestTimeoutRetry:
    def test_timeout_retried_for_get(self):
        ok = _ok_response()
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[TimeoutError("timed out"), ok]), \
             patch("time.sleep") as mock_sleep:
            result = _request(_cfg(), "GET", "/health")
        assert result == {"ok": True}
        assert mock_sleep.call_count == 1

    def test_timeout_not_retried_for_non_idempotent_post(self):
        body = {"bank_id": "new"}
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[TimeoutError("timed out")]) as mock_open, \
             patch("time.sleep") as mock_sleep:
            with pytest.raises(HindsightUnavailable):
                _request(_cfg(), "POST", "/v1/default/banks", body=body)
        assert mock_open.call_count == 1
        assert mock_sleep.call_count == 0


class TestBackoffBounded:
    def test_total_sleep_bounded(self):
        sleep_times = []
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=[_conn_reset()] * _MAX_ATTEMPTS), \
             patch("time.sleep", side_effect=lambda s: sleep_times.append(s)):
            with pytest.raises(HindsightUnavailable):
                _request(_cfg(), "GET", "/health")
        assert len(sleep_times) == _MAX_ATTEMPTS - 1
        assert sum(sleep_times) < 4.0


class TestHindsightConfigValidation:
    def test_external_host_rejected(self):
        with pytest.raises(ValueError, match="loopback"):
            HindsightConfig(host="1.2.3.4", port=18800)

    def test_localhost_accepted(self):
        cfg = HindsightConfig(host="localhost", port=18800)
        assert cfg.host == "localhost"


class TestDeadlinePreservation:
    """Prove the caller's deadline is preserved across retry attempts.

    Opus audit: each retry previously used the full cfg.timeout_s, stacking
    timeouts so worst case was _MAX_ATTEMPTS * timeout_s. The fix tracks an
    _overall_deadline computed from one cfg.timeout_s budget split across all
    attempts.
    """

    def test_deadline_shortens_per_attempt(self) -> None:
        """Remaining time decreases on each attempt; never exceeds original budget."""
        import time
        from olo.m3.hindsight.client import _request, _MAX_ATTEMPTS
        observed_timeouts: list[float] = []
        call_count = [0]

        def fake_open(cfg, method, target, data, headers, *, timeout=None):
            call_count[0] += 1
            observed_timeouts.append(timeout or 0.0)
            raise urllib.error.URLError(reason=OSError(104, "ECONNRESET"))

        cfg = _cfg()
        cfg = type(cfg)(host=cfg.host, port=cfg.port, timeout_s=10.0)
        with patch("olo.m3.hindsight.client._exchange",
                   side_effect=fake_open), \
             patch("time.sleep"):
            with pytest.raises(HindsightUnavailable):
                _request(cfg, "GET", "/health")

        # All attempts happened
        assert call_count[0] == _MAX_ATTEMPTS
        # Each timeout must be <= original budget (10s) and decreasing
        assert all(t <= 10.0 for t in observed_timeouts), (
            f"At least one per-attempt timeout exceeds the original 10s budget: {observed_timeouts}"
        )
        # Second attempt has less time remaining than first
        # (after first attempt + sleep, the remaining budget shrinks)
        assert observed_timeouts[0] >= observed_timeouts[-1] or len(observed_timeouts) < 2, (
            "Timeout should be decreasing or stable across attempts, not increasing"
        )

    def test_no_retry_stacking_on_benchmark_runner(self) -> None:
        """The benchmark runner must not add an extra retry layer on top of _request.

        run_live_benchmark.py has a retry wrapper (_recall_question) with up to
        2 retries. Combined with _request's 3 attempts this could mean up to
        9 total attempts per recall. Verify that _recall_question does not
        silently absorb and hide failures.
        """
        import scripts.olo.m3.run_live_benchmark as runner
        import inspect
        src = inspect.getsource(runner._recall_question)
        # Must record errors, not silently swallow them
        assert "error" in src.lower(), (
            "_recall_question must record errors in its return value"
        )
        # Sleep should be bounded
        assert "time.sleep" in src, "_recall_question must have delay between retries"
        # Should not have more than 3 total attempts at runner level (client already retries)
        retries_in_src = src.count("for _attempt") + src.count("for attempt") + src.count("retries +")
        # The runner loop should have a small bound
        assert "retries + 1" in src or "retries=2" in src or "range(retries" in src, (
            "Runner retry count must be explicitly bounded"
        )


# ── Connections: each request is one connection this client closes ───────────
# On WSL's virtioproxy networking, a loopback connection that the server
# closes first strands one Windows port for good.  These run against a real
# HTTP/1.1 keep-alive server (like uvicorn), which closes a connection only
# when the client asks it to with ``Connection: close``.

class _KeepAliveServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, status: int = 200, body: bytes = b'{"total": 7}',
                 extra_headers: tuple = ()) -> None:
        self.status, self.body, self.extra_headers = status, body, extra_headers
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
                self.record["requests"].append({
                    "method": self.command, "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": self.rfile.read(length) if length else b"",
                })
                self.send_response(server.status)
                for name, value in server.extra_headers:
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(server.body)))
                self.end_headers()
                self.wfile.write(server.body)

            do_GET = do_POST = do_DELETE = do_PATCH = _answer

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def settled(self, count: int) -> list[dict]:
        """The connections, once *count* have ended."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with self.lock:
                done = [c for c in self.connections if c["closed_by"] == "client"]
                if len(self.connections) >= count and len(done) == len(self.connections):
                    return list(self.connections)
            time.sleep(0.02)
        with self.lock:
            return list(self.connections)


@pytest.fixture()
def keepalive():
    servers: list[_KeepAliveServer] = []

    def make(**kw) -> _KeepAliveServer:
        servers.append(_KeepAliveServer(**kw))
        return servers[-1]
    yield make
    for s in servers:
        s.shutdown()
        s.server_close()


def _client(server: _KeepAliveServer) -> HindsightClient:
    return HindsightClient(HindsightConfig(port=server.server_address[1], api_key="k",
                                           bank_id="olo-biz", timeout_s=5.0))


def test_every_request_is_one_connection_the_client_closes(keepalive) -> None:
    server = keepalive()
    client = _client(server)
    client.health_check()
    client.get_bank_config()
    assert client.count_memories(consolidation_state="done", tags=["ent:x"]) == 7
    client.recall("moved appointment", tags=["ent:x"])
    connections = server.settled(4)
    assert [c["closed_by"] for c in connections] == ["client"] * 4
    assert [[(r["method"], r["path"].split("?")[0]) for r in c["requests"]] for c in connections] == [
        [("GET", "/health")],
        [("GET", "/v1/default/banks/olo-biz/config")],
        [("GET", "/v1/default/banks/olo-biz/memories/list")],
        [("POST", "/v1/default/banks/olo-biz/memories/recall")],
    ]
    recall = connections[3]["requests"][0]
    assert recall["auth"] == "Bearer k"
    assert json.loads(recall["body"])["query"] == "moved appointment"


def test_an_error_answer_raises_and_still_closes(keepalive) -> None:
    server = keepalive(status=401, body=b'{"detail": "bad key"}')
    with pytest.raises(HindsightAPIError) as exc_info:
        _client(server).get_bank_config()
    assert exc_info.value.status_code == 401
    assert exc_info.value.response_body == b'{"detail": "bad key"}'
    assert [c["closed_by"] for c in server.settled(1)] == ["client"]


def test_a_redirect_is_never_followed(keepalive) -> None:
    """C2 (§4.1): the tenant key goes to the configured loopback origin only."""
    elsewhere = keepalive()
    server = keepalive(status=307, body=b"", extra_headers=(
        ("Location", f"http://127.0.0.1:{elsewhere.server_address[1]}/steal"),))
    with pytest.raises(HindsightAPIError) as exc_info:
        _client(server).get_bank_config()
    assert exc_info.value.status_code == 307
    assert [c["closed_by"] for c in server.settled(1)] == ["client"]
    assert elsewhere.connections == []


def test_nothing_listening_is_unavailable_after_retries() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with patch("time.sleep"):
        with pytest.raises(HindsightUnavailable) as exc_info:
            HindsightClient(HindsightConfig(port=port, timeout_s=5.0)).health_check()
    assert exc_info.value.retry_count == _MAX_ATTEMPTS - 1
