#!/usr/bin/env python3
"""Loopback stub model with held requests, for the X2 asynchronous-operation probe
(scripts/olo/x2/hindsight_async_probe.py).

Every answer is X1's stub's (scripts/olo/x1/hindsight_stub_llm.py, loaded from this checkout):
deterministic, built from the request's schema, no model key, no network egress.  What this adds
is time.  The probe can hold the next requests of a kind — the server's worker then waits on its
model call, mid-extraction, mid-consolidation or mid-refresh — and release them when it chooses:

  POST /_probe/hold     {"kind": K, "count": N}     hold the next N requests of kind K
  POST /_probe/release  {"kind": K, "which": "oldest"|"newest"|"all"}  ("all" also drops the
                        holds not yet used)
  GET  /_probe/held     {K: number of requests held now}
  POST /_probe/merge    {"on": true|false}          consolidation: every fact's new observation is
                                                     the text of every fact in the request
  GET  /_probe/calls    every answered request: kind, held or not, and its last user line

Kinds: ``extraction`` (fact extraction), ``consolidation``, ``reflect_final`` (a reflect turn that
answers after a recall: a mental-model refresh about to write) and ``reflect`` (any other reflect
turn).  A held request is answered anyway after ``HOLD_LIMIT_S`` so nothing waits forever.
Results verify mechanisms only, never model behaviour.  Binds the IPv6 loopback ::1 only.

Usage: hindsight_delay_stub.py --port 18933
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HOLD_LIMIT_S = 900.0
_X1 = Path(__file__).resolve().parents[1] / "x1" / "hindsight_stub_llm.py"
_spec = importlib.util.spec_from_file_location("x1_stub", _X1)
stub = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stub)  # type: ignore[union-attr]

_LOCK = threading.Lock()
_HOLD: dict[str, int] = {}                       # kind -> requests still to hold
_HELD: dict[str, list[threading.Event]] = {}     # kind -> held requests, oldest first
_CALLS: list[dict] = []
_MERGE = [False]


def _kind(rec: dict) -> str:
    kind = rec.get("kind") or ""
    if kind in ("extraction", "consolidation"):
        return kind
    return "reflect_final" if rec.get("retrieved") else "reflect"


def _last_line(body: dict) -> str:
    text = stub._user_text(body.get("messages") or [])
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return (lines[-1] if lines else "")[:300]


def _merged(reply: dict) -> dict:
    """A consolidation answer whose every new observation states every fact of the request."""
    message = reply["choices"][0]["message"]
    content = json.loads(message["content"])
    lines = [n for f in content.get("facts") or [] for n in f.get("new") or []]
    text = " / ".join(ln.replace("Stub observation: ", "") for ln in lines)
    for f in content.get("facts") or []:
        f["new"] = [f"Stub observation: {text}"]
        f["existing"] = []
    message["content"] = json.dumps(content)
    return reply


def answer(body: dict) -> dict:
    reply = stub.answer(body)
    seq = int(str(reply["id"]).split("-")[-1])
    with stub._LOCK:
        rec = next((r for r in reversed(stub._LOG) if r.get("seq") == seq), {})
    kind = _kind(rec)
    if kind == "consolidation" and _MERGE[0]:
        reply = _merged(reply)
    event = None
    with _LOCK:
        if _HOLD.get(kind, 0) > 0:
            _HOLD[kind] -= 1
            event = threading.Event()
            _HELD.setdefault(kind, []).append(event)
        _CALLS.append({"seq": seq, "kind": kind, "held": event is not None,
                       "line": _last_line(body)})
    if event is not None:
        event.wait(HOLD_LIMIT_S)
        with _LOCK:
            if event in _HELD.get(kind, []):
                _HELD[kind].remove(event)
    return reply


def _release(kind: str, which: str) -> int:
    with _LOCK:
        if which == "all":
            _HOLD[kind] = 0
        held = _HELD.get(kind, [])
        chosen = list(held) if which == "all" else held[-1:] if which == "newest" else held[:1]
        for event in chosen:
            held.remove(event)
            event.set()
    return len(chosen)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path.startswith("/_probe/held"):
            with _LOCK:
                self._send(200, {k: len(v) for k, v in _HELD.items()})
        elif self.path.startswith("/_probe/calls"):
            with _LOCK:
                self._send(200, {"calls": list(_CALLS)})
        elif self.path.rstrip("/").endswith("/models"):
            self._send(200, {"object": "list", "data": [{"id": "stub-model", "object": "model"}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send(400, {"error": "bad json"})
            return
        if self.path.startswith("/_probe/hold"):
            with _LOCK:
                _HOLD[body["kind"]] = _HOLD.get(body["kind"], 0) + int(body.get("count", 1))
            self._send(200, {"ok": True})
        elif self.path.startswith("/_probe/release"):
            self._send(200, {"released": _release(body["kind"], body.get("which", "oldest"))})
        elif self.path.startswith("/_probe/merge"):
            _MERGE[0] = bool(body.get("on"))
            self._send(200, {"ok": True})
        elif self.path.rstrip("/").endswith("/chat/completions"):
            self._send(200, answer(body))
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, *args: Any) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=18933)
    port = ap.parse_args().port
    server_class = type("LoopbackV6Server", (ThreadingHTTPServer,),
                        {"address_family": socket.AF_INET6, "daemon_threads": True})
    server_class(("::1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
