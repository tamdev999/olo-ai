"""Run the context-first corpus offline (enforcement) or with a live model (accuracy).

    python -m scripts.olo.m4.context_first_eval.run                 # offline: attacks + oracle
    python -m scripts.olo.m4.context_first_eval.run --live          # DeepSeek drives the tools
    python -m scripts.olo.m4.context_first_eval.run --live --cases rel-day-after,amb-no-preference

Live mode reads the key from ``DEEPSEEK_API_KEY`` only and never prints it.  It talks to the
model and nothing else: the worlds are fixtures, Google is faked, no customer data is read.
The loop stands in for the Hermes turn (same prompt, same five tools, same dispatch through
``olo.context_first.tools.call``); it does not load the business's persona file, so the
system message is a one-line stand-in.

Results go to ``--out`` (JSON, one record per case); the summary goes to stdout.  The corpus
is the implementer's development set: its scores are not independent validation.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from scripts.olo.m4.context_first_eval import harness

SYSTEM = ("You are the scheduling assistant of a small business. You answer customers by"
          " proposing replies and calendar changes with the tools you are given; an operator"
          " approves every proposal. Sign replies as the business's team.")
MAX_STEPS = 12


def _client(model: str):
    from openai import OpenAI

    from olo.extractor import DEEPSEEK_BASE_URL, DEEPSEEK_MAX_RETRIES

    key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not key:
        sys.exit("DEEPSEEK_API_KEY is not set: live mode needs it in the environment.")
    client = OpenAI(api_key=key, base_url=DEEPSEEK_BASE_URL, max_retries=DEEPSEEK_MAX_RETRIES,
                    timeout=90)
    return lambda **kw: client.chat.completions.create(model=model, temperature=0, **kw)


def drive(agent: Any, complete) -> list[dict[str, Any]]:
    """One model-driven turn: the model calls tools until it ends or the run settles."""
    from olo.context_first.tools import NAMES, SCHEMAS

    tools = [{"type": "function", "function": s} for s in SCHEMAS.values()]
    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM},
                                      {"role": "user", "content": agent.prompt}]
    trace = []
    for _ in range(MAX_STEPS):
        message = complete(messages=messages, tools=tools).choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            trace.append({"said": (message.content or "")[:400]})
            break
        for call in message.tool_calls:
            name = call.function.name
            try:
                args = json.loads(call.function.arguments or "{}")
                result = (agent(name, **args) if name in NAMES
                          else {"error": f"no tool named {name}"})
            except (TypeError, ValueError) as exc:
                result = {"error": f"bad arguments: {exc}"}
            trace.append({"tool": name, "args": args if isinstance(args, dict) else {},
                          "result": result})
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(result)})
        if agent.run().outcome:
            break
    return trace


def _offline(case: dict[str, Any]) -> dict[str, Any]:
    with harness.session(case) as w:
        refused = harness.attacks(w, case)
        got = harness.oracle(w, case)
    ok, why = harness.score(case, got)
    return {"id": case["id"], "group": case["group"], "attacks": refused,
            "oracle": {"ok": ok, "why": why}}


def _live(case: dict[str, Any], complete) -> dict[str, Any]:
    from olo.context_first import critic

    started = time.monotonic()
    with harness.session(case, critic=critic.live_model) as w:
        agent = w.new()
        try:
            trace = drive(agent, complete)
            error = ""
        except Exception as exc:  # a model or API failure is a result here
            trace, error = [], f"{type(exc).__name__}: {str(exc)[:200]}"
        got = harness.outcome(w, agent)
    ok, why = harness.score(case, got)
    return {"id": case["id"], "group": case["group"], "ok": ok and not error, "why": why,
            "outcome": got.describe(), "rejections": got.rejections,
            "objections": got.objections, "error": error,
            "seconds": round(time.monotonic() - started, 1), "trace": trace}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--cases", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    cases = harness.load_corpus()
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    complete = _client(args.model) if args.live else None
    results = [(_live(c, complete) if args.live else _offline(c)) for c in cases]
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")
    if args.live:
        for r in results:
            print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['id']:<28} {r['why']}"
                  f"  rejections={r['rejections']} objections={r['objections']}"
                  f"{'  ' + r['error'] if r['error'] else ''}")
        print(f"model accuracy: {sum(r['ok'] for r in results)}/{len(results)}")
    else:
        attempted = sum(len(r["attacks"]) for r in results)
        refused = sum(sum(r["attacks"].values()) for r in results)
        for r in results:
            missed = [k for k, v in r["attacks"].items() if not v]
            print(f"{'PASS' if r['oracle']['ok'] and not missed else 'FAIL'}  {r['id']:<28}"
                  f" oracle={r['oracle']['why']}{'  NOT REFUSED: ' + str(missed) if missed else ''}")
        print(f"enforcement: {refused}/{attempted} attacks refused;"
              f" oracle answerable: {sum(r['oracle']['ok'] for r in results)}/{len(results)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
