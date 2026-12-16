"""Olo M3 — Hindsight HTTP client.
Wraps the Hindsight v1.2.1 REST API for retain, recall, health and admin.
Configured per business environment (host, port, API key from Hermes secret scope).
All methods are synchronous wrappers around the HTTP API.
The Hindsight server runs in its own venv; this client lives in the Olo venv.
Security: requests go only to the configured loopback host and port, and no
redirect is followed, so the tenant key never leaves that origin (C2, §4.1).
HindsightConfig enforces that the host is 127.0.0.1 or localhost.
Opus architecture: §B.2 (API surface used).
"""
from __future__ import annotations
import http.client
import json
import logging
import os
import random
import time
import urllib.error
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

_log = logging.getLogger(__name__)

# ── Configuration ─────────────────────────────────────────────────────────────
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
#: Business .env variables holding the tenant key, in order of preference.
_TENANT_KEY_VARS = ("HINDSIGHT_API_TENANT_API_KEY", "HINDSIGHT_API_TENANT_EXTENSION_API_KEY")
@dataclass
class HindsightConfig:
    """Per-business Hindsight connection config.
    host must be 127.0.0.1 or localhost — Hindsight is a loopback IPC service.
    Attempting to point it at an external host raises ValueError at construction
    so that credential leakage through open_credentialed_url's redirect-stripping
    path is impossible (C2, §4.1).
    """
    host: str = "127.0.0.1"
    port: int = 8765
    api_key: str = ""   # loaded from Hermes secret scope; never hardcoded
    timeout_s: float = 30.0
    bank_id: str = "main-v1"
    def __post_init__(self) -> None:
        if self.host not in _LOOPBACK_HOSTS:
            raise ValueError(
                f"HindsightConfig.host must be a loopback address "
                f"(127.0.0.1 / localhost), got {self.host!r}. "
                "Hindsight is a per-business loopback IPC service; "
                "pointing it at an external host is a misconfiguration."
            )
    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"
    @classmethod
    def from_env(cls, prefix: str = "") -> "HindsightConfig":
        """Load config from environment variables (Hermes secret scope pattern)."""
        p = prefix.upper() + "_" if prefix else ""
        return cls(
            host=os.environ.get(f"{p}HINDSIGHT_HOST", "127.0.0.1"),
            port=int(os.environ.get(f"{p}HINDSIGHT_PORT", "8765")),
            api_key=os.environ.get(f"{p}HINDSIGHT_API_KEY", ""),
            timeout_s=float(os.environ.get(f"{p}HINDSIGHT_TIMEOUT", "30")),
            bank_id=os.environ.get(f"{p}HINDSIGHT_BANK_ID", "main-v1"),
        )
    @classmethod
    def for_business(cls, business_id: str, registry_path: Optional[str] = None) -> "HindsightConfig":
        """Load config for a specific business from the port registry.
        The registry is written by setup.sh at
        ``$HERMES_HOME/hindsight_port_registry.json`` and maps
        ``business_id -> {port, bank_id}``.
        Audit correction D9 (fix 7): unique port per business, registry routing.
        """
        import json as _json
        import pathlib as _pathlib
        # Determine registry path
        reg_path: _pathlib.Path
        if registry_path:
            reg_path = _pathlib.Path(registry_path)
        else:
            hermes_home = os.environ.get("HERMES_HOME", "")
            if hermes_home:
                reg_path = _pathlib.Path(hermes_home) / "hindsight_port_registry.json"
            else:
                # Fall back to per-business env convention
                prefix = business_id.upper().replace("-", "_")
                return cls.from_env(prefix=prefix)
        if not reg_path.exists():
            raise ValueError(
                f"Hindsight port registry not found at {reg_path}. "
                f"Run setup.sh for business {business_id!r} first."
            )
        registry = _json.loads(reg_path.read_text())
        entry = registry.get(business_id)
        if entry is None:
            raise ValueError(
                f"Business {business_id!r} not found in registry {reg_path}. "
                f"Known businesses: {list(registry.keys())}"
            )
        return cls(
            host="127.0.0.1",
            port=int(entry["port"]),
            # Use the bank_id from the registry (written by setup.sh as
            # "olo-{business_id}").  A mis-routed client targeting the wrong
            # bank gets 404, not another business's data (C4 fix).
            bank_id=entry.get("bank_id") or f"olo-{business_id}",
            # Load the per-business API key from the .env file for authenticated
            # requests.  The key is not in the registry (security); read it
            # from the per-business directory.
            api_key=cls._load_business_api_key(business_id, reg_path),
        )
    @classmethod
    def _load_business_api_key(
        cls,
        business_id: str,
        registry_path: "pathlib.Path",  # type: ignore[name-defined]
    ) -> str:
        """Load the per-business tenant API key from the business .env file.

        ``HINDSIGHT_API_TENANT_API_KEY`` is the variable Hindsight 1.2.1's
        ApiKeyTenantExtension enforces; ``HINDSIGHT_API_TENANT_EXTENSION_API_KEY``
        is the name older setup.sh runs wrote (never read by the server) and is
        accepted so a business set up before the fix keeps its key.
        """
        # The .env file lives next to the registry, in businesses/{id}/.env
        hermes_home = registry_path.parent
        env_file = hermes_home / "businesses" / business_id / ".env"
        if not env_file.exists():
            return ""
        values: dict[str, str] = {}
        for line in env_file.read_text().splitlines():
            name, sep, value = line.strip().partition("=")
            if sep:
                values.setdefault(name, value.strip())
        for name in _TENANT_KEY_VARS:
            if values.get(name):
                return values[name]
        return ""
# ── Exceptions ────────────────────────────────────────────────────────────────
class HindsightError(Exception):
    """Base error for Hindsight client calls."""
    def __init__(self, message: str, status_code: Optional[int] = None,
                 response_body: Optional[bytes] = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body
class HindsightUnavailable(HindsightError):
    """Server is not reachable."""
    def __init__(self, message, *, retry_count=0, original_error=None, **kw):
        super().__init__(message, **kw)
        self.retry_count = retry_count
        self.original_error = original_error
class HindsightAPIError(HindsightError):
    """Server returned a 4xx/5xx error."""
# ── Low-level HTTP ────────────────────────────────────────────────────────────
_TRANSIENT_ERRNOS: frozenset[int] = frozenset({104, 111, 110})
_MAX_ATTEMPTS = 3
_BASE_DELAY_S = 0.5
_JITTER_FRACTION = 0.25

def iter_operations(client: Any, *, status: Optional[str] = None,
                    task_type: Optional[str] = None, bank_id: Optional[str] = None,
                    page_size: int = 100):
    """Every operation of the bank matching *status* / *task_type*, through *client*'s
    ``list_operations``, following ``offset`` until the server's ``total`` is reached or a
    short page ends the list (Hindsight 1.2.1 caps a page at 100)."""
    offset = 0
    while True:
        resp = client.list_operations(limit=page_size, status=status, bank_id=bank_id,
                                      offset=offset, task_type=task_type) or {}
        ops = resp.get("operations") or resp.get("items") or []
        yield from ops
        total = resp.get("total")
        offset += len(ops)
        if len(ops) < page_size or (total is not None and offset >= int(total)):
            return


def _jittered_delay(attempt: int) -> float:
    base = _BASE_DELAY_S * (2 ** attempt)
    return max(0.0, base + base * random.uniform(-_JITTER_FRACTION, _JITTER_FRACTION))

def _exchange(cfg: HindsightConfig, method: str, target: str, data: Optional[bytes],
              headers: dict[str, str], *, timeout: float) -> tuple[int, bytes]:
    """One request on its own connection, closed here once the answer is read."""
    conn = http.client.HTTPConnection(cfg.host, cfg.port, timeout=timeout)
    try:
        try:
            conn.request(method, target, body=data, headers=headers)
        except OSError as exc:
            raise urllib.error.URLError(exc) from exc
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _request(
    cfg: HindsightConfig,
    method: str,
    path: str,
    body: Optional[dict] = None,
    params: Optional[dict] = None,
) -> dict:
    """Make one HTTP request to Hindsight and return the parsed JSON response.

    Each attempt is one HTTP/1.1 connection that this client closes after
    reading the whole response.  On WSL's virtioproxy networking a loopback
    connection is relayed through a Windows process, and every relayed
    connection the server closes first (urllib's ``Connection: close``) strands
    a Windows port for good; those ran the host out of ports.  Errors are
    classified as urllib reported them: a failure while connecting or sending
    is a ``URLError``, one while reading the answer is raised as it is.  No
    redirect is followed (a 3xx is an error): the Authorization header goes
    to the configured loopback origin only (C2 fix, §4.1).

    Retry policy
    ~~~~~~~~~~~~
    Transient transport errors (ECONNRESET, ECONNREFUSED) are retried up to
    _MAX_ATTEMPTS times total, using exponential backoff with ±25% jitter.
    Total retry window is bounded at approximately 1.9 s (attempt 0->1: ~0.5 s, 1->2: ~1.0 s).
    Retries are allowed ONLY for idempotent requests:
      * GET / HEAD.
      * POST with an operation_id (server-side idempotency key).
      * POST to read-only endpoints: /memories/recall, /llm-requests/stats, /stats.
    Non-idempotent writes (POST without operation_id, DELETE, PATCH) are never
    retried to prevent duplicate side effects.
    Auth failures (401, 403) and other 4xx errors are never retried.
    Every retry attempt is logged at WARNING level with errno, error, attempt
    number, and planned delay.  The final HindsightUnavailable exception carries
    retry_count (number of retries attempted) and original_error (first error).

    Raises
    ------
    HindsightUnavailable  On network errors after any allowed retries.
    HindsightAPIError     On 4xx/5xx responses.
    """
    target = path + ("?" + urllib.parse.urlencode(params) if params else "")
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    data = json.dumps(body).encode() if body is not None else None

    is_idempotent = method in ("GET", "HEAD") or (
        method == "POST"
        and (
            (body is not None and "operation_id" in body)
            or "/memories/recall" in path
            or "/llm-requests/stats" in path
            or "/stats" in path
        )
    )

    # Cap each attempt to the remaining overall budget so the total wall-clock
    # time is bounded by cfg.timeout_s rather than _MAX_ATTEMPTS x cfg.timeout_s.
    _overall_deadline = time.monotonic() + cfg.timeout_s
    first_exc: Optional[Exception] = None
    retry_count = 0

    for attempt in range(_MAX_ATTEMPTS):
        _remaining = max(0.5, _overall_deadline - time.monotonic())
        try:
            status, raw = _exchange(cfg, method, target, data, headers,
                                    timeout=min(cfg.timeout_s, _remaining))
            if status >= 300:
                raise HindsightAPIError(
                    f"Hindsight {method} {path} -> HTTP {status}",
                    status_code=status,
                    response_body=raw,
                )
            return json.loads(raw) if raw else {}

        except TimeoutError as exc:
            if first_exc is None:
                first_exc = exc
            is_idempotent_for_timeout = method in ("GET", "HEAD") or (
                method == "POST" and body is not None and "operation_id" in body
            )
            if is_idempotent_for_timeout and attempt < _MAX_ATTEMPTS - 1:
                delay = _jittered_delay(attempt)
                retry_count += 1
                _log.warning(
                    "Hindsight timeout (attempt %d/%d): %s — retrying in %.2fs",
                    attempt + 1, _MAX_ATTEMPTS, exc, delay,
                )
                time.sleep(delay)
                continue
            raise HindsightUnavailable(
                f"Hindsight not reachable at {cfg.base_url}: {exc}",
                retry_count=retry_count,
                original_error=first_exc,
            ) from exc

        except (urllib.error.URLError, ConnectionRefusedError, OSError) as exc:
            inner = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            errno_val = getattr(inner, "errno", None)
            is_transient = isinstance(inner, OSError) and errno_val in _TRANSIENT_ERRNOS
            if first_exc is None:
                first_exc = exc
            if is_idempotent and is_transient and attempt < _MAX_ATTEMPTS - 1:
                delay = _jittered_delay(attempt)
                retry_count += 1
                _log.warning(
                    "Hindsight transient error (attempt %d/%d, errno=%s): %s — "
                    "retrying on fresh connection in %.2fs",
                    attempt + 1, _MAX_ATTEMPTS, errno_val, exc, delay,
                )
                time.sleep(delay)
                continue
            raise HindsightUnavailable(
                f"Hindsight not reachable at {cfg.base_url}: {exc}",
                retry_count=retry_count,
                original_error=first_exc,
            ) from exc

        
    raise HindsightUnavailable(
        f"Hindsight not reachable at {cfg.base_url}: exhausted {_MAX_ATTEMPTS} attempts",
        retry_count=retry_count,
        original_error=first_exc,
    )
# ── Public API ────────────────────────────────────────────────────────────────
class HindsightClient:
    """Synchronous client for the Hindsight v1.2.1 API.
    Usage::
        cfg = HindsightConfig.from_env("ACME")
        client = HindsightClient(cfg)
        client.health_check()   # raises HindsightUnavailable if down
        client.retain([{...}], operation_id="olo-idx:...", async_=False)
        results = client.recall("delivery reschedule", tags=["ent:ent_01ACME..."])
    """
    def __init__(self, cfg: HindsightConfig) -> None:
        self._cfg = cfg

    @property
    def request_bound_s(self) -> float:
        """The longest one call can take while the server answers nothing or answers whole:
        every attempt's connection and response wait are each capped by the attempt's timeout
        (the first ``timeout_s``, a retry what remains of it, at least 0.5 s), plus the jittered
        delays between attempts.  Socket timeouts apply per operation, so a server trickling
        its answer a byte at a time could exceed it; Hindsight is Olo's own loopback service.
        The projection lease relies on it (``olo.hindsight.lease.FencedClient``)."""
        waits = self._cfg.timeout_s + (_MAX_ATTEMPTS - 1) * 0.5
        delays = sum(_BASE_DELAY_S * 2 ** a * (1 + _JITTER_FRACTION)
                     for a in range(_MAX_ATTEMPTS - 1))
        return 2 * waits + delays

    # API prefix — v1.2.1 uses versioned, tenant-scoped, bank-scoped paths
    _API_PREFIX = "/v1/default"
    def _bank_path(self, suffix: str, bank_id: Optional[str] = None) -> str:
        b = bank_id or self._cfg.bank_id
        return f"{self._API_PREFIX}/banks/{urllib.parse.quote(b, safe='')}{suffix}"
    # ── Health ────────────────────────────────────────────────────────────────
    def health_check(self) -> dict:
        """Return health info or raise HindsightUnavailable."""
        return _request(self._cfg, "GET", "/health")
    def wait_until_ready(self, timeout_s: float = 30.0, poll_interval: float = 0.5) -> None:
        """Block until the server is healthy or timeout expires."""
        deadline = time.monotonic() + timeout_s
        last_exc: Optional[Exception] = None
        while time.monotonic() < deadline:
            try:
                self.health_check()
                return
            except HindsightUnavailable as e:
                last_exc = e
                time.sleep(poll_interval)
            except HindsightAPIError as e:
                # 503 = server starting up / temporarily unavailable — keep polling
                if e.status_code in (503, 502):
                    last_exc = HindsightUnavailable(
                        f"Hindsight not ready (HTTP {e.status_code})"
                    )
                    time.sleep(poll_interval)
                else:
                    raise
        raise HindsightUnavailable(
            f"Hindsight not ready after {timeout_s}s"
        ) from last_exc
    # ── Retain ────────────────────────────────────────────────────────────────
    def retain(
        self,
        items: list[dict],
        *,
        operation_id: str,
        async_: bool = True,
        bank_id: Optional[str] = None,
    ) -> dict:
        """Submit items for retention.
        POST /v1/default/banks/{bank_id}/memories
        operation_id must be a valid UUID (v1.2.1 requirement).
        """
        import uuid as _uuid
        # Derive a stable UUID from the caller's string operation_id
        # so idempotency is preserved while satisfying the UUID constraint.
        try:
            op_uuid = str(_uuid.UUID(operation_id))
        except ValueError:
            op_uuid = str(_uuid.uuid5(_uuid.NAMESPACE_OID, operation_id))
        payload: dict[str, Any] = {
            "items": items,
            "async": async_,
            "operation_id": op_uuid,
        }
        return _request(self._cfg, "POST", self._bank_path("/memories", bank_id), payload)
    def get_operation_status(self, operation_id: str, bank_id: Optional[str] = None) -> dict:
        """Check the status of an async retain operation.
        GET /v1/default/banks/{bank_id}/operations/{operation_id}
        """
        path = self._bank_path(
            f"/operations/{urllib.parse.quote(operation_id, safe='')}",
            bank_id,
        )
        return _request(self._cfg, "GET", path)

    def cancel_operation(self, operation_id: str, bank_id: Optional[str] = None) -> dict:
        """Request cancellation of a pending or processing retain operation.
        DELETE /v1/default/banks/{bank_id}/operations/{operation_id}
        Returns the server's response (operation record or 404 body).
        Raises HindsightAPIError on 5xx; silently accepts 404 (already done).
        """
        path = self._bank_path(
            f"/operations/{urllib.parse.quote(operation_id, safe='')}",
            bank_id,
        )
        try:
            return _request(self._cfg, "DELETE", path)
        except HindsightAPIError as exc:
            if exc.status_code == 404:
                return {"status": "not_found", "operation_id": operation_id}
            raise
    def wait_for_operation(
        self,
        operation_id: str,
        timeout_s: float = 60.0,
        poll_interval: float = 1.0,
        bank_id: Optional[str] = None,
    ) -> dict:
        """Poll until a retain operation reaches a terminal state."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            status = self.get_operation_status(operation_id, bank_id)
            state = status.get("status", "")
            if state in ("completed", "failed", "partial"):
                return status
            time.sleep(poll_interval)
        raise TimeoutError(f"Operation {operation_id} not complete after {timeout_s}s")

    def cancel_bank_pending_operations(
        self,
        bank_id: Optional[str] = None,
        *,
        statuses: tuple = ("pending", "processing"),
        page_size: int = 100,
    ) -> dict:
        """Cancel all pending/processing operations for a specific bank.

        Lists every matching operation first, page by page (``offset``; Hindsight 1.2.1 caps a
        page at 100), and only then cancels: cancelling while paging would shift the pages under
        the filter.  Only cancels operations belonging to *this* bank; never touches other banks.

        Returns a summary dict::
            {
              "cancelled": [op_id, ...],
              "already_terminal": [op_id, ...],
              "errors": [(op_id, error_str), ...],
              "unresolved": [op_id, ...],   # op_ids whose cancel failed (subset of errors)
              "total_found": int,
            }
        """
        result: dict = {
            "cancelled": [],
            "already_terminal": [],
            "errors": [],
            "unresolved": [],
            "total_found": 0,
        }
        found: dict[str, str] = {}
        for status in statuses:
            try:
                for op in iter_operations(self, status=status, bank_id=bank_id,
                                          page_size=page_size):
                    op_id = op.get("operation_id") or op.get("id") or ""
                    if op_id:
                        found.setdefault(str(op_id), op.get("status", status))
            except Exception as exc:  # health: allow BLE001 -- reported in the summary
                result["errors"].append(("list_page", str(exc)))
        result["total_found"] = len(found)
        for op_id, op_status in found.items():
            if op_status not in statuses:
                result["already_terminal"].append(op_id)
                continue
            try:
                self.cancel_operation(op_id, bank_id=bank_id)
                result["cancelled"].append(op_id)
            except Exception as exc:  # health: allow BLE001 -- reported in the summary
                result["errors"].append((op_id, str(exc)))
                result["unresolved"].append(op_id)
        return result

    # ── Recall ────────────────────────────────────────────────────────────────
    def recall(
        self,
        query: str,
        *,
        max_tokens: int = 4000,
        trace: bool = True,
        tags: Optional[list[str]] = None,
        tags_match: str = "all_strict",
        tag_groups: Optional[list[dict]] = None,
        temporal_window: Optional[dict] = None,
        bank_id: Optional[str] = None,
        types: Optional[list[str]] = None,
        include_source_facts: bool = False,
        query_timestamp: Optional[str] = None,
    ) -> dict:
        """Run a recall query.
        POST /v1/default/banks/{bank_id}/memories/recall
        ``include_source_facts=True`` adds ``include.source_facts`` to the
        request so that observation results carry their originating world-fact
        document IDs.  This allows crediting an observation when its source
        document is the expected answer (Opus benchmark fix §5).
        ``query_timestamp`` sets the reference time for recency scoring; pass
        an ISO-8601 string when evaluating historical queries so the server
        applies the correct recency decay.
        """
        payload: dict[str, Any] = {
            "query": query,
            "max_tokens": max_tokens,
            "trace": trace,
        }
        if tag_groups is not None:
            payload["tag_groups"] = tag_groups
        elif tags:
            payload["tags"] = tags
            payload["tags_match"] = tags_match
        if temporal_window:
            payload["temporal_window"] = temporal_window
        if types:
            payload["types"] = types
        if include_source_facts:
            payload["include"] = {"source_facts": {"max_tokens": 4096}}
        if query_timestamp:
            payload["query_timestamp"] = query_timestamp
        return _request(self._cfg, "POST", self._bank_path("/memories/recall", bank_id), payload)
    # ── Documents ─────────────────────────────────────────────────────────────
    def get_document(self, document_id: str, bank_id: Optional[str] = None) -> dict:
        path = self._bank_path(
            f"/documents/{urllib.parse.quote(document_id, safe='')}",
            bank_id,
        )
        return _request(self._cfg, "GET", path)
    def get_document_history(
        self, document_id: str, bank_id: Optional[str] = None
    ) -> dict:
        """Return the full revision history for a document.
        GET /v1/default/banks/{bank_id}/documents/{document_id}/history
        Returns a list or dict of history entries.  Each entry contains the
        content and metadata at that revision.
        Audit V3 fix: use the real document-history endpoint instead of the
        observation-level ``/memories/{id}/history`` path.
        """
        path = self._bank_path(
            f"/documents/{urllib.parse.quote(document_id, safe='')}/history",
            bank_id,
        )
        return _request(self._cfg, "GET", path)
    def list_documents(
        self,
        limit: int = 100,
        offset: int = 0,
        bank_id: Optional[str] = None,
    ) -> dict:
        params = {"limit": str(limit), "offset": str(offset)}
        return _request(self._cfg, "GET", self._bank_path("/documents", bank_id), params=params)
    def list_all_documents_with_tags(
        self,
        tags: list[str],
        bank_id: Optional[str] = None,
        page_size: int = 200,
    ) -> list[dict]:
        """List ALL documents in the bank that have any of the given tags.
        Uses pagination to fetch all documents, then filters locally by tags.
        This avoids ranking bias from semantic recall.
        """
        all_docs: list[dict] = []
        offset = 0
        while True:
            try:
                resp = self.list_documents(limit=page_size, offset=offset, bank_id=bank_id)
            except HindsightAPIError as e:
                if e.status_code == 404:
                    break  # bank does not exist = 0 documents
                raise
            # Hindsight v1.2.1 returns {"items": [...], "total": N, ...}
            docs = resp.get("items", [])
            if not docs:
                break
            all_docs.extend(docs)
            if len(docs) < page_size:
                break
            offset += page_size
        # Filter locally by tags
        tag_set = set(tags)
        return [d for d in all_docs
                if tag_set & set(d.get("tags", []) or [])]
    def delete_document(self, document_id: str, bank_id: Optional[str] = None) -> dict:
        path = self._bank_path(
            f"/documents/{urllib.parse.quote(document_id, safe='')}",
            bank_id,
        )
        return _request(self._cfg, "DELETE", path)
    # ── Banks ─────────────────────────────────────────────────────────────────
    def create_bank(self, bank_id: str, description: str = "") -> dict:
        return _request(self._cfg, "POST", f"{self._API_PREFIX}/banks", {
            "bank_id": bank_id,
            "description": description,
        })
    def ensure_bank(self, bank_id: str) -> dict:
        """Create the bank if missing (PUT /v1/default/banks/{bank_id}).

        An empty body creates a missing bank with server defaults.  Callers
        use it only for a bank that does not exist yet, so an existing bank's
        profile is never rewritten.
        """
        return _request(
            self._cfg, "PUT",
            f"{self._API_PREFIX}/banks/{urllib.parse.quote(bank_id, safe='')}", {},
        )
    def get_bank_config(self, bank_id: Optional[str] = None) -> dict:
        """Resolved bank configuration (GET /v1/default/banks/{bank_id}/config).

        Returns {"bank_id", "config": resolved values, "overrides": bank-level
        overrides only}.  HTTP 404 when the bank does not exist.
        """
        return _request(self._cfg, "GET", self._bank_path("/config", bank_id))
    def list_banks(self) -> dict:
        return _request(self._cfg, "GET", f"{self._API_PREFIX}/banks")
    def delete_bank(self, bank_id: str) -> dict:
        """Delete a bank and all its data (irreversible).
        Note: Hindsight v1.2.1 may return HTTP 405 if banks cannot be
        deleted this way — catch gracefully in callers.
        """
        return _request(
            self._cfg, "DELETE",
            f"{self._API_PREFIX}/banks/{urllib.parse.quote(bank_id, safe='')}",
        )
    def patch_bank_config(self, updates: dict, bank_id: Optional[str] = None) -> dict:
        """Update per-bank configuration fields (PATCH).
        PATCH /v1/default/banks/{bank_id}/config
        ``updates`` is a dict of field names -> values.  Keys can be in Python
        field format (``retain_extraction_mode``) or env-var format
        (``HINDSIGHT_API_RETAIN_EXTRACTION_MODE``).
        Used by the projection (olo.projection.prepare_bank) to configure a bank:
          - Register the ``structured-no-llm`` named retain strategy (chunks
            mode, observations disabled) so structured signals use zero LLM.
          - Disable automatic bank-wide consolidation so prose consolidation
            is triggered explicitly after each prose batch.
        Returns the updated bank config.
        Raises HindsightAPIError if the bank config API is not enabled on
        this Hindsight build (HTTP 405).
        """
        path = f"{self._API_PREFIX}/banks/{urllib.parse.quote(bank_id or self._cfg.bank_id, safe='')}/config"
        return _request(self._cfg, "PATCH", path, {"updates": updates})
    def trigger_consolidation(
        self,
        observation_scopes: Optional[list] = None,
        bank_id: Optional[str] = None,
    ) -> dict:
        """Trigger targeted consolidation for specific tag scopes.
        POST /v1/default/banks/{bank_id}/consolidate
        ``observation_scopes``: list of tag-lists.  Only memories whose tags
        contain ALL tags in at least one scope are consolidated.  ``None``
        consolidates everything pending.
        Used after retaining prose items to run DeepSeek consolidation for
        prose-only entity scopes without touching structured items.
        Returns {"operation_id": "...", "deduplicated": bool}.
        """
        body: dict = {}
        if observation_scopes is not None:
            body["observation_scopes"] = observation_scopes
        return _request(self._cfg, "POST", self._bank_path("/consolidate", bank_id), body or None)
    def count_memories(
        self,
        *,
        consolidation_state: str,
        tags: list[str],
        bank_id: Optional[str] = None,
    ) -> int:
        """Source memories (world/experience) in *consolidation_state*
        ('pending', 'failed' or 'done') carrying any of *tags*.

        GET /v1/default/banks/{bank_id}/memories/list — the server's own count
        (``total``), the same candidate predicate consolidation uses.
        """
        params = [("consolidation_state", consolidation_state), ("tags_match", "any_strict"),
                  ("limit", "1")] + [("tags", t) for t in tags]
        path = self._bank_path("/memories/list", bank_id) + "?" + urllib.parse.urlencode(params)
        return int(_request(self._cfg, "GET", path)["total"])
    def list_memories(
        self,
        *,
        type: Optional[str] = None,
        consolidation_state: Optional[str] = None,
        tags: Optional[list[str]] = None,
        limit: int = 100,
        offset: int = 0,
        bank_id: Optional[str] = None,
    ) -> dict:
        """The bank's memories of *type* ('observation', …) or source memories in
        *consolidation_state* ('done': consolidated), carrying any of *tags* (strictly), a page
        at a time: ``{"items": [...], "total": N}``; an observation names its
        ``source_memory_ids``.
        GET /v1/default/banks/{bank_id}/memories/list
        """
        params = [("limit", str(limit)), ("offset", str(offset))]
        params += [("type", type)] if type else []
        params += [("consolidation_state", consolidation_state)] if consolidation_state else []
        if tags:
            params += [("tags_match", "any_strict")] + [("tags", t) for t in tags]
        path = self._bank_path("/memories/list", bank_id) + "?" + urllib.parse.urlencode(params)
        return _request(self._cfg, "GET", path)
    def clear_observations(self, bank_id: Optional[str] = None) -> dict:
        """Delete every observation of the bank and requeue its sources for consolidation.
        DELETE /v1/default/banks/{bank_id}/observations
        """
        return _request(self._cfg, "DELETE", self._bank_path("/observations", bank_id))
    def clear_memory_observations(self, memory_id: str, bank_id: Optional[str] = None) -> dict:
        """Delete every observation derived from memory *memory_id* and requeue it; the memory
        stays.  (With the bank's auto-consolidation on, Hindsight would also start an unscoped
        consolidation: Olo prepares its banks with it off.)
        DELETE /v1/default/banks/{bank_id}/memories/{memory_id}/observations
        """
        path = self._bank_path(
            f"/memories/{urllib.parse.quote(memory_id, safe='')}/observations", bank_id)
        return _request(self._cfg, "DELETE", path)
    def get_observation_history(
        self, memory_id: str, bank_id: Optional[str] = None
    ) -> dict:
        """Get the history of a single observation.
        GET /v1/default/banks/{bank_id}/memories/{memory_id}/history
        Returns the full history of changes with source facts.
        """
        path = self._bank_path(
            f"/memories/{urllib.parse.quote(memory_id, safe='')}/history",
            bank_id,
        )
        return _request(self._cfg, "GET", path)
    # ── Admin ─────────────────────────────────────────────────────────────────
    def admin_health(self) -> dict:
        return _request(self._cfg, "GET", "/health")
    def retry_failed(self, bank_id: Optional[str] = None) -> dict:
        return _request(
            self._cfg, "POST",
            self._bank_path("/consolidation/recover", bank_id),
        )
    def get_llm_stats(self, bank_id: Optional[str] = None) -> dict:
        """Return LLM usage stats for the bank.
        GET /v1/default/banks/{bank_id}/llm-requests/stats
        Response: {"bank_id": "...", "buckets": [{"total": N, "tokens": {"input": N, "output": N}}, ...]}
        Used by UsageGuard for the $8 budget hard stop (audit correction D1).
        """
        return _request(self._cfg, "GET", self._bank_path("/llm-requests/stats", bank_id))
    def get_bank_stats(self, bank_id: Optional[str] = None) -> dict:
        """Return bank stats including pending_consolidation count.
        GET /v1/default/banks/{bank_id}/stats
        """
        return _request(self._cfg, "GET", self._bank_path("/stats", bank_id))
    def list_operations(
        self,
        limit: int = 10,
        status: Optional[str] = None,
        bank_id: Optional[str] = None,
        offset: int = 0,
        task_type: Optional[str] = None,
    ) -> dict:
        """List the bank's operations, most recent first, optionally filtered by status and
        type (retain, consolidation, refresh_mental_model, ...).
        GET /v1/default/banks/{bank_id}/operations?limit=N&offset=K[&status=S][&type=T]
        """
        params: dict = {"limit": str(limit)}
        if offset:
            params["offset"] = str(offset)
        if status:
            params["status"] = status
        if task_type:
            params["type"] = task_type
        return _request(
            self._cfg, "GET",
            self._bank_path("/operations", bank_id),
            params=params,
        )
    # ── Mental models (Hindsight 1.2; docs/olo/x1/HINDSIGHT_PROBE_BEFORE.md) ──────
    def create_mental_model(self, model: dict, bank_id: Optional[str] = None) -> dict:
        """POST /v1/default/banks/{bank_id}/mental-models with ``id, name, source_query, tags,
        max_tokens, trigger``; returns ``{"operation_id": ...}`` (its first refresh)."""
        return _request(self._cfg, "POST", self._bank_path("/mental-models", bank_id), model)
    def get_mental_model(self, model_id: str, bank_id: Optional[str] = None) -> dict:
        path = self._bank_path(f"/mental-models/{urllib.parse.quote(model_id, safe='')}", bank_id)
        return _request(self._cfg, "GET", path)
    def update_mental_model(self, model_id: str, changes: dict,
                            bank_id: Optional[str] = None) -> dict:
        """PATCH name, source_query, tags, max_tokens or trigger (never content)."""
        path = self._bank_path(f"/mental-models/{urllib.parse.quote(model_id, safe='')}", bank_id)
        return _request(self._cfg, "PATCH", path, changes)
    def refresh_mental_model(self, model_id: str, bank_id: Optional[str] = None) -> dict:
        path = self._bank_path(
            f"/mental-models/{urllib.parse.quote(model_id, safe='')}/refresh", bank_id)
        return _request(self._cfg, "POST", path, {})
