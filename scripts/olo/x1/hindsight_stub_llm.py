#!/usr/bin/env python3
"""Loopback OpenAI-compatible stub model for the X1 Hindsight probe.

It lets the probe drive Hindsight's LLM-dependent mechanisms (fact extraction,
consolidation into observations, reflect / mental-model refresh) without any model
API key and without network egress.  Every answer is deterministic and is built from
the JSON schema Hindsight sends (strict ``response_format.json_schema``) or from the
tool definitions of a tool-calling request.  Results obtained with it verify a
MECHANISM only; they are not real-model behaviour.

Behaviour per request shape:

* consolidation (schema with ``facts`` + ``deletes``): one entry per fact id the schema
  enumerates; each fact creates one observation whose text is the fact's own line, and
  every observation offered in the request's pool is marked ``repeats`` (attaching the
  fact to it as evidence).  That last rule is deliberately adversarial: if Hindsight
  ever offered an observation of another scope, the stub would attach evidence across
  scopes and the probe would see it in ``source_memory_ids``.
* fact extraction (schema whose fact items have ``what``): one fact, the chunk's text
  (the prompt's last line).
* reflect turns (native tool calls, or Hindsight's tools-as-response-schema turns
  ``{"call": {...}}``): a forced turn gets that function's arguments; a free turn calls
  ``recall`` first, then ``done`` with an answer repeating what the tools returned, so a
  refresh over new memories visibly changes the content.
* anything else: a minimal instance of the requested schema, or plain text.

Every request is summarised in memory and served at ``GET /_probe/log`` so the probe
can see what each consolidation request contained.  Binds the IPv6 loopback ::1 only.

Usage: hindsight_stub_llm.py --port 18932
"""
from __future__ import annotations

import argparse
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_LOCK = threading.Lock()
_LOG: list[dict] = []
_SEQ = [0]


# ── schema helpers ───────────────────────────────────────────────────────────

def _resolve(schema: dict, root: dict) -> dict:
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        node: Any = root
        for part in ref[2:].split("/"):
            node = node.get(part, {})
        return _resolve(node, root)
    for key in ("anyOf", "oneOf", "allOf"):
        options = schema.get(key)
        if isinstance(options, list) and options:
            usable = [o for o in options if o.get("type") != "null"] or options
            merged = dict(_resolve(usable[0], root))
            for k, v in schema.items():
                if k not in (key, "$ref"):
                    merged.setdefault(k, v)
            return merged
    return schema


def _minimal(schema: dict, root: dict, depth: int = 0) -> Any:
    """A minimal value valid for *schema*."""
    s = _resolve(schema, root)
    if "enum" in s and s["enum"]:
        return s["enum"][0]
    if "const" in s:
        return s["const"]
    if "default" in s and depth > 0:
        return s["default"]
    kind = s.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "null")
    if kind == "object" or "properties" in s:
        props = s.get("properties") or {}
        required = s.get("required") or list(props)
        return {name: _minimal(props[name], root, depth + 1) for name in required if name in props}
    if kind == "array":
        return []
    if kind == "string":
        return "stub"
    if kind in ("integer", "number"):
        return 0
    if kind == "boolean":
        return False
    return None


def _fact_item_schema(schema: dict) -> dict:
    facts = _resolve((schema.get("properties") or {}).get("facts") or {}, schema)
    return _resolve(facts.get("items") or {}, schema)


# ── message helpers ──────────────────────────────────────────────────────────

def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return ""


def _user_text(messages: list[dict]) -> str:
    return "\n".join(_text_of(m.get("content")) for m in messages if m.get("role") == "user")


def _fact_lines(user: str) -> dict[str, str]:
    """``{"F1": "<line>"}``: the consolidation prompt lists facts as ``[F1] text ...``."""
    out: dict[str, str] = {}
    for line in user.splitlines():
        line = line.strip()
        if line.startswith("[F") and "] " in line:
            short, _, rest = line[1:].partition("] ")
            out[short] = rest
    return out


def _pool(user: str) -> list[dict]:
    """The consolidation prompt's existing observations (a JSON array at the end)."""
    head = "### Existing observations"
    at = user.find(head)
    if at < 0:
        return []
    try:
        pool = json.loads(user[at + len(head):].strip())
    except ValueError:
        return []
    return [o for o in pool if isinstance(o, dict)] if isinstance(pool, list) else []


_RESULT_HEAD = "Result of `"


def _tool_outputs(messages: list[dict]) -> list[str]:
    """What the reflect tools returned so far: native ``tool`` messages, or (tools sent as a
    response schema) the user turns Hindsight replays as "Result of `<name>`:" + output."""
    out = []
    for m in messages:
        text = _text_of(m.get("content"))
        if m.get("role") == "tool":
            out.append(text)
        elif m.get("role") == "user" and text.startswith(_RESULT_HEAD):
            out.append(text.partition("\n")[2])
    return out


def _retrieved(messages: list[dict]) -> list[dict]:
    """Memories in the tool outputs: every JSON dict with an id and a text."""
    found: list[dict] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("id"), str) and isinstance(node.get("text"), str):
                found.append({"id": node["id"], "text": node["text"]})
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for text in _tool_outputs(messages):
        try:            # the output's leading JSON value (a replayed turn may append text)
            walk(json.JSONDecoder().raw_decode(text.lstrip())[0])
        except ValueError:
            continue
    seen: set[str] = set()
    return [f for f in found if not (f["id"] in seen or seen.add(f["id"]))]


def _summary(messages: list[dict]) -> tuple[str, list[str]]:
    """The answer: the memories the tools returned (JSON items, else the raw tool output)."""
    mems = _retrieved(messages)
    lines = [f"- {m['text']}" for m in mems[:20]]
    if not lines:
        lines = [t[:1200] for t in _tool_outputs(messages)]
    text = ("## Stub summary\n\nLoopback stub model; repeats what its tools returned.\n\n"
            + ("\n".join(lines) if lines else "No memories were retrieved."))
    return text, [m["id"] for m in mems[:20]]


def _arguments(params: dict, messages: list[dict]) -> dict:
    """Arguments for a reflect tool: a fixed query, or the summary for the final answer."""
    args = _minimal(params, params)
    if not isinstance(args, dict):
        return {}
    p = params.get("properties") or {}
    text, ids = _summary(messages)
    if "query" in p:
        args["query"] = "counterparty business facts"
    if "reason" in p:
        args["reason"] = "stub"
    for key in ("answer", "markdown"):
        if key in p:
            args[key] = text
    if "memory_ids" in p:
        args["memory_ids"] = ids
    if "answer_found" in p:
        args["answer_found"] = bool(_tool_outputs(messages))
    return args


def _pick(names: list[str], messages: list[dict]) -> str:
    """Search first; once a tool has answered, finish."""
    order = ("done", "answer_ready") if _tool_outputs(messages) else ("recall", "search_observations", "done")
    return next((n for n in order if n in names), names[0])


# ── answers ──────────────────────────────────────────────────────────────────

def _consolidation(schema: dict, user: str, rec: dict) -> dict:
    fact_schema = _fact_item_schema(schema)
    ids = list((_resolve((fact_schema.get("properties") or {}).get("fact_id") or {}, schema)).get("enum") or [])
    lines = _fact_lines(user)
    pool = _pool(user)
    rec.update(kind="consolidation", fact_ids=ids, facts=lines,
               pool=[{"id": o.get("id"), "text": o.get("text")} for o in pool])
    facts = []
    for fid in ids:
        facts.append({
            "fact_id": fid,
            "about": "stub",
            "kind": "lasting",
            "existing": [{"observation_id": o.get("id"), "observation_about": "stub", "effect": "repeats",
                          "observation_text": o.get("text", ""), "text": ""} for o in pool],
            "adds": "yes",
            "new": [f"Stub observation: {lines.get(fid, fid)}"],
        })
    return {"facts": facts, "deletes": []}


def _extraction(schema: dict, user: str, rec: dict) -> dict:
    item = _minimal(_fact_item_schema(schema), schema, 1)
    # The chunk's own text is the prompt's last line (synthetic probe documents are one line).
    lines = [ln for ln in user.strip().splitlines() if ln.strip()]
    item.update({"what": (lines[-1] if lines else "stub")[:1500], "when": "N/A", "where": "N/A", "who": "N/A",
                 "why": "N/A", "fact_type": "world", "entities": []})
    rec.update(kind="extraction", chars=len(user))
    return {"facts": [item]}


def _structured(schema: dict, messages: list[dict], rec: dict) -> dict:
    props = schema.get("properties") or {}
    user = _user_text(messages)
    if "facts" in props and "deletes" in props:
        return _consolidation(schema, user, rec)
    if "facts" in props and "what" in (_fact_item_schema(schema).get("properties") or {}):
        return _extraction(schema, user, rec)
    if list(props) == ["call"]:
        # A free reflect turn sent as a response schema: {"call": {"name", "arguments"}}.
        options = [_resolve(o, schema) for o in _resolve(props["call"], schema).get("anyOf") or
                   (props["call"].get("anyOf") or [])]
        by_name = {}
        for o in options:
            op = o.get("properties") or {}
            names = (op.get("name") or {}).get("enum") or []
            if names:
                by_name[names[0]] = _resolve(op.get("arguments") or {}, schema)
        name = _pick(list(by_name), messages)
        rec.update(kind="tool_turn", tool=name, tools=sorted(by_name), retrieved=len(_retrieved(messages)))
        return {"call": {"name": name, "arguments": _arguments(by_name[name], messages)}}
    rec.update(kind="structured", properties=sorted(props))
    return _arguments(schema, messages)


def _tool_call(body: dict, rec: dict) -> dict:
    tools = {t["function"]["name"]: t["function"] for t in body.get("tools") or []
             if isinstance(t, dict) and isinstance(t.get("function"), dict)}
    messages = body.get("messages") or []
    choice = body.get("tool_choice")
    name = (choice.get("function") or {}).get("name") if isinstance(choice, dict) else None
    if name not in tools:
        name = _pick(list(tools), messages)
    params = tools[name].get("parameters") or {}
    rec.update(kind="tool", tool=name, tools=sorted(tools), retrieved=len(_retrieved(messages)))
    return {"role": "assistant", "content": None,
            "tool_calls": [{"id": f"call_{rec['seq']}", "type": "function",
                            "function": {"name": name, "arguments": json.dumps(_arguments(params, messages))}}]}


def answer(body: dict) -> dict:
    with _LOCK:
        _SEQ[0] += 1
        rec: dict = {"seq": _SEQ[0], "model": body.get("model")}
    messages = body.get("messages") or []
    fmt = body.get("response_format") or {}
    finish = "stop"
    if body.get("tools"):
        message = _tool_call(body, rec)
        finish = "tool_calls"
    elif fmt.get("type") == "json_schema":
        schema = (fmt.get("json_schema") or {}).get("schema") or {}
        message = {"role": "assistant", "content": json.dumps(_structured(schema, messages, rec))}
    elif fmt.get("type") == "json_object":
        rec.update(kind="json_object")
        message = {"role": "assistant", "content": "{}"}
    else:
        rec.update(kind="text")
        message = {"role": "assistant", "content": "ok"}
    with _LOCK:
        _LOG.append(rec)
    return {"id": f"stub-{rec['seq']}", "object": "chat.completion", "created": 0,
            "model": body.get("model") or "stub-model",
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, payload: Any) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/_probe/log"):
            with _LOCK:
                self._send(200, {"requests": list(_LOG)})
        elif self.path.rstrip("/").endswith("/models"):
            self._send(200, {"object": "list", "data": [{"id": "stub-model", "object": "model"}]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self._send(400, {"error": "bad json"})
            return
        if self.path.startswith("/_probe/reset"):
            with _LOCK:
                _LOG.clear()
            self._send(200, {"ok": True})
        elif self.path.rstrip("/").endswith("/chat/completions"):
            self._send(200, answer(body))
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, *args: Any) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", type=int, default=18932)
    port = ap.parse_args().port
    server_class = type("LoopbackV6Server", (ThreadingHTTPServer,), {"address_family": socket.AF_INET6})
    server_class(("::1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
