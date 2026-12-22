"""Loopback model endpoints for X2 Stage 2 increment 3: a Jev service and a chat-completions
service on 127.0.0.1, answering by script and recording every request (headers and body).

The real clients (olo.models) talk to them over HTTP, so allowlists, key headers, timeouts,
retries, budgets and the usage ledger are exercised as they run.  No request leaves the
machine and nothing is paid for.
"""
from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from olo.discovery.triage import EQUALLY_APPLICABLE

KEY = "loopback-test-key-0000"
GENERATIVE_MODEL = "loopback-generative-1"
JEV_MODEL = "jev-1.14.0"


@dataclass
class Reply:
    status: int = 200
    body: object = None
    headers: dict = field(default_factory=dict)
    delay: float = 0.0


@dataclass
class Seen:
    path: str
    headers: dict
    body: object
    raw: str


class Loopback:
    """A threaded loopback server; *script(seen) → Reply*."""

    def __init__(self, script: Callable[[Seen], Reply]) -> None:
        self.script, self.seen = script, []
        #: Set at close: a slow reply waits on it, so teardown never waits out a delay.
        self.released = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                text = raw.decode("utf-8")
                try:
                    body = json.loads(text)
                except json.JSONDecodeError:
                    body = None
                seen = Seen(self.path, dict(self.headers), body, text)
                outer.seen.append(seen)
                reply = outer.script(seen)
                if reply.delay:                        # the slow endpoint under test
                    outer.released.wait(reply.delay)
                data = (reply.body if isinstance(reply.body, bytes)
                        else json.dumps(reply.body).encode("utf-8"))
                try:
                    self.send_response(reply.status)
                    for k, v in reply.headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass                               # the client gave up (a timeout)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.released.set()
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self) -> Loopback:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def key_file(tmp_path: Path, content: str = KEY, name: str = "model.key") -> str:
    path = tmp_path / name
    path.write_text(content + "\n", encoding="utf-8")
    path.chmod(0o600)
    return str(path)


# ── Jev ──────────────────────────────────────────────────────────────────────

class JevScript:
    """Answers each question with ``values[name]`` (a default per kind otherwise).  A value of
    None leaves the probability out.  *model* is the version it says answered."""

    def __init__(self, values: Optional[dict] = None, *, default: float = 0.5,
                 model: str = JEV_MODEL, status: int = 200) -> None:
        self.values, self.default, self.model, self.status = values or {}, default, model, \
            status

    def value(self, name: str) -> object:
        if name in self.values:
            return self.values[name]
        for prefix, v in self.values.items():
            if prefix.endswith("*") and name.startswith(prefix[:-1]):
                return v
        return self.default

    def __call__(self, seen: Seen) -> Reply:
        if self.status != 200:
            return Reply(self.status, {"detail": "refused"})
        answers = {}
        for name, q in seen.body["questions"].items():
            v = self.value(name)
            if q["type"] == "noul":
                answers[name] = {"type": "noul", **({} if v is None else {"noul": v})}
            else:
                top = len(q["criteria"]) - 1
                answers[name] = {"type": "score", "score": None if v is None else v * top,
                                 "confidence": 0.9}
        return Reply(200, {"model": self.model, "answers": answers,
                           "usage": {"input_tokens": len(seen.raw) // 4, "output_tokens": 5}})


# ── Generative triage ────────────────────────────────────────────────────────

def payload(seen: Seen) -> dict:
    return json.loads(seen.body["messages"][1]["content"])


def kind(p: dict) -> str:
    """Which triage request this is, from what it asks."""
    if "signals" in p:
        return "restate"
    if "jev_may_dismiss" in p:
        return "shared"
    if any(q.startswith("merges:") for q in p["questions"]):
        return "select"
    return "participant"


def asked(p: dict) -> list[str]:
    return [q.split(":", 1)[0] for q in p["questions"] if ":" in q.split(" ", 1)[0]]


def allowed(p: dict) -> list[str]:
    for q in p["questions"]:
        if "chosen only from " in q:
            return json.loads(q.split("chosen only from ", 1)[1].split(";", 1)[0])
    return []


def default_answer(p: dict) -> dict:
    k = kind(p)
    if k == "restate":
        return {"statement": "Restated from shared messages.", "reason": "restated"}
    if k == "select":
        return {"merges": [], "answers": EQUALLY_APPLICABLE}
    if k == "participant":
        told = {"work": "work", "reason": "The message asks for a reply."} if "gaps" in p else {}
        return {"same_matter": allowed(p), **told}
    out = {"work": "work", "same_matter": allowed(p), "urgency": "normal",
           "statement": "Reply to the message.", "reason": "The message asks for a reply.",
           "promise": "promise"}
    return {f: out[f] for f in asked(p)}


class TriageScript:
    """Answers with ``default_answer`` updated by *answer(kind, payload)* (a dict, or a Reply
    to send as is)."""

    def __init__(self, answer: Optional[Callable] = None, *, extra: Optional[dict] = None,
                 finish: str = "stop", usage: bool = True, build: str = "") -> None:
        self.answer, self.extra, self.finish, self.usage = answer, extra or {}, finish, usage
        #: The build the service names with each answer ("" for none).
        self.build = build

    def __call__(self, seen: Seen) -> Reply:
        p = payload(seen)
        out = default_answer(p)
        if self.answer is not None:
            got = self.answer(kind(p), p)
            if isinstance(got, Reply):
                return got
            out.update(got or {})
        out.update(self.extra)
        body = {"model": GENERATIVE_MODEL,
                "choices": [{"message": {"role": "assistant", "content": json.dumps(out)},
                             "finish_reason": self.finish}]}
        if self.build:
            body["system_fingerprint"] = self.build
        if self.usage:
            body["usage"] = {"prompt_tokens": len(seen.raw) // 4, "completion_tokens": 40}
        return Reply(200, body)
