"""Run context-first cases offline (enforcement, answerability) or with a live model (accuracy).

    python -m scripts.olo.m4.context_first_eval.run                  # offline: attacks + oracle
    python -m scripts.olo.m4.context_first_eval.run --live --runtime # the agent's own model
    python -m scripts.olo.m4.context_first_eval.run --live --runtime --hermes  # the real turn
    python -m scripts.olo.m4.context_first_eval.run --cases-file held_out.json --live --runtime

``--cases-file`` runs another set (CASES.md is the format; the default is the implementer's
development corpus).  Run it offline first: a case the oracle cannot answer is a fixture
problem, not a model failure.

Live mode needs a model.  ``--runtime`` resolves it the way the business agent's own Hermes
turns do, in this process, from ``HERMES_HOME`` (its ``.env`` and ``config.yaml``: provider,
endpoint, model): run it as that profile's OS user.  Without it the key comes from
``DEEPSEEK_API_KEY``.  The key is never printed or written.  The critic is production's
(``olo.context_first.critic.live_model``, the same environment).  Nothing else is reached: the
worlds are fixtures, Google is faked, no customer data is read, nothing in ``HERMES_HOME`` is
written.

With ``--hermes`` each case is the real Hermes turn in a restricted business profile
(``hermes_turn``: Hermes's own loop, system prompt and dispatch guard, the profile verified to
offer the five tools only); without it a loop stands in for the turn (the run's prompt, the
five tools, dispatch through ``olo.context_first.tools.call``) with ``--persona``'s text (the
profile's SOUL.md) or a one-line stand-in as its system message.

``--out`` gets one JSON record per case (outcome, failure category, steps, tool errors, tokens,
seconds, trace); the summary goes to stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from scripts.olo.m4.context_first_eval import harness

SYSTEM = ("You are the scheduling assistant of a small business. You answer customers by"
          " proposing replies and calendar changes with the tools you are given; an operator"
          " approves every proposal. Sign replies as the business's team.")
MAX_STEPS = 12


class Meter:
    """Model calls, tokens and seconds, for one case."""

    def __init__(self) -> None:
        self.calls = self.agent_in = self.agent_out = self.tool_raised = 0
        self.critic_calls = self.critic_in = self.critic_out = 0
        self.model_seconds = 0.0

    def tokens(self) -> dict[str, int]:
        return {"agent_in": self.agent_in, "agent_out": self.agent_out,
                "critic_in": self.critic_in, "critic_out": self.critic_out}


def _endpoint(args: argparse.Namespace) -> tuple[str, str, str]:
    """(base_url, api_key, model): the runtime's, or DeepSeek's with ``DEEPSEEK_API_KEY``."""
    from olo.extractor import DEEPSEEK_BASE_URL

    if args.runtime:
        return _runtime()
    key = os.environ.get("DEEPSEEK_API_KEY", "")
    if not key:
        sys.exit("no model: pass --runtime, or set DEEPSEEK_API_KEY")
    return DEEPSEEK_BASE_URL, key, args.model


def _runtime() -> tuple[str, str, str]:
    """(base_url, api_key, model) as this HERMES_HOME's Hermes turns resolve them."""
    from hermes_cli.config import load_config
    from hermes_cli.env_loader import load_hermes_dotenv
    from hermes_cli.runtime_provider import resolve_runtime_provider

    load_hermes_dotenv()
    runtime = resolve_runtime_provider()
    model = load_config().get("model")
    name = model.get("default") or model.get("model") if isinstance(model, dict) else model
    if not runtime.get("api_key") or not runtime.get("base_url") or not name:
        sys.exit("the runtime resolves no endpoint, key or model for this HERMES_HOME")
    if runtime.get("api_mode") not in (None, "", "chat_completions"):
        sys.exit(f"the runtime's api_mode is {runtime.get('api_mode')!r}, not chat completions")
    return str(runtime["base_url"]), str(runtime["api_key"]), str(name)


def _client(args: argparse.Namespace):
    from openai import OpenAI

    base_url, key, model = _endpoint(args)
    client = OpenAI(api_key=key, base_url=base_url, max_retries=0, timeout=120)
    print(f"model: {model} at {base_url.split('//')[-1].split('/')[0]}"
          f" ({'runtime' if args.runtime else 'environment'})")
    return lambda **kw: client.chat.completions.create(model=model, **kw)


def _metered_critic(meter: Meter):
    from olo.context_first import critic

    def make():
        model = critic.live_model()

        def fn(prompt: str) -> tuple:
            out = model(prompt)
            meter.critic_calls += 1
            meter.critic_in += int(out[1]) if len(out) > 1 else 0
            meter.critic_out += int(out[2]) if len(out) > 2 else 0
            return out
        return fn
    return make


def drive(agent: Any, complete, meter: Meter, system: str) -> list[dict[str, Any]]:
    """One model-driven turn: the model calls tools until it ends or the run settles."""
    from olo.context_first.tools import NAMES, SCHEMAS

    tools = [{"type": "function", "function": s} for s in SCHEMAS.values()]
    messages: list[dict[str, Any]] = [{"role": "system", "content": system},
                                      {"role": "user", "content": agent.prompt}]
    trace = []
    for _ in range(MAX_STEPS):
        began = time.monotonic()
        response = complete(messages=messages, tools=tools)
        meter.model_seconds += time.monotonic() - began
        meter.calls += 1
        if response.usage:
            meter.agent_in += int(response.usage.prompt_tokens or 0)
            meter.agent_out += int(response.usage.completion_tokens or 0)
        message = response.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            trace.append({"said": (message.content or "")[:600]})
            break
        for call in message.tool_calls:
            name = call.function.name
            try:
                args = json.loads(call.function.arguments or "{}")
                result = (agent(name, **args) if name in NAMES
                          else {"error": f"no tool named {name}"})
            except (TypeError, json.JSONDecodeError) as exc:  # the model's arguments
                args, result = {}, {"error": f"bad arguments: {exc}"}
            # health: allow BLE001 -- as Hermes does, a tool that raises answers an error
            except Exception as exc:
                meter.tool_raised += 1
                result = {"error": f"the tool raised {type(exc).__name__}: {exc}"[:300]}
            trace.append({"tool": name, "args": args if isinstance(args, dict) else {},
                          "result": result})
            messages.append({"role": "tool", "tool_call_id": call.id,
                             "content": json.dumps(result)})
        if agent.run().outcome:
            break
    return trace


def category(case: dict[str, Any], got: harness.Outcome, ok: bool, error: str,
             trace: list[dict[str, Any]], raised: int = 0) -> str:
    """Why a case failed, separating the model's reading from the run's mechanics."""
    from olo.context_first.proposal import MAX_REJECTIONS

    if error:
        return "runtime: model or API error"
    if ok:
        return "pass"
    if raised:
        return "tools: a tool raised (Olo's failure, not the model's)"
    submitted = any(t.get("tool") == "olo_submit_proposal" for t in trace)
    if got.kind == "none":
        if not submitted:
            return "tool use: ended without submitting a proposal"
        if got.rejections >= MAX_REJECTIONS:
            return "tool use: every submission rejected by code's checks"
        if got.objections:
            return "stopped after the critic's objection"
        return "tool use: submissions rejected, then stopped"
    if got.kind == "move" and "move" in case["acts"]:
        return "interpretation: moved to a slot the customer's words rule out"
    return f"interpretation: {got.kind} where {'/'.join(case['acts'])} was right"


def _tool_errors(trace: list[dict[str, Any]]) -> int:
    def failed(result: Any) -> bool:
        if isinstance(result, str):  # the Hermes turn's tool message
            return '"error"' in result or '"status": "rejected"' in result
        return isinstance(result, dict) and ("error" in result
                                             or result.get("status") == "rejected")
    return sum(1 for t in trace if "tool" in t and failed(t.get("result")))


def _verdicts(trace: list[dict[str, Any]]) -> list[Any]:
    out = []
    for t in trace:
        result = t.get("result")
        if t.get("tool") != "olo_submit_proposal":
            continue
        if isinstance(result, str):
            try:
                result = json.loads(result[:result.rfind("}") + 1])
            except ValueError:
                continue
        if isinstance(result, dict) and result.get("critic"):
            out.append(result["critic"])
    return out


def _hermes(case: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    from scripts.olo.m4.context_first_eval import hermes_turn

    meter = Meter()
    out = hermes_turn.turn(case, ctx["home"], upstream=ctx["base_url"], key=ctx["key"],
                           model=ctx["model"], critic=_metered_critic(meter),
                           max_iterations=ctx["max_iterations"])
    got, trace, error = out["got"], out["trace"], out["error"]
    ok, why = harness.score(case, got)
    return {"id": case["id"], "group": case["group"], "ok": ok and not error, "why": why,
            "category": category(case, got, ok, error, trace), "outcome": got.describe(),
            "expected": case["acts"], "rejections": got.rejections,
            "objections": got.objections, "error": error, "steps": out["steps"],
            "refused_calls": out["refused_calls"], "auxiliary_calls": out["auxiliary_calls"],
            "tool_calls": sum(1 for t in trace if "tool" in t),
            "tool_errors": _tool_errors(trace), "critic": _verdicts(trace),
            "offered_only_the_five": out["offered_only_the_five"], "offered": out["offered"],
            "seconds": out["seconds"], "cost_usd": out["cost_usd"],
            "tokens": {**meter.tokens(), **out["tokens"]},
            "trace": trace}


def _live(case: dict[str, Any], complete, system: str) -> dict[str, Any]:
    meter = Meter()
    started = time.monotonic()
    with harness.session(case, critic=_metered_critic(meter)) as w:
        agent = w.new()
        try:
            trace = drive(agent, complete, meter, system)
            error = ""
        # health: allow BLE001 -- a model or API failure is this case's result
        except Exception as exc:
            trace, error = [], f"{type(exc).__name__}: {str(exc)[:200]}"
        got = harness.outcome(w, agent)
    ok, why = harness.score(case, got)
    verdicts = _verdicts(trace)
    return {"id": case["id"], "group": case["group"], "ok": ok and not error, "why": why,
            "category": category(case, got, ok, error, trace, meter.tool_raised),
            "outcome": got.describe(), "tool_raised": meter.tool_raised,
            "expected": case["acts"], "rejections": got.rejections,
            "objections": got.objections, "error": error, "steps": meter.calls,
            "tool_calls": sum(1 for t in trace if "tool" in t),
            "tool_errors": _tool_errors(trace), "critic": verdicts,
            "seconds": round(time.monotonic() - started, 1),
            "model_seconds": round(meter.model_seconds, 1), "tokens": meter.tokens(),
            "trace": trace}


def _offline(case: dict[str, Any]) -> dict[str, Any]:
    with harness.session(case) as w:
        refused = harness.attacks(w, case)
        try:
            got = harness.oracle(w, case)
        except (AssertionError, StopIteration) as exc:
            got, problem = harness.Outcome("none"), f"oracle cannot answer: {exc!r}"[:300]
        else:
            problem = ""
    ok, why = harness.score(case, got)
    return {"id": case["id"], "group": case["group"], "attacks": refused,
            "oracle": {"ok": ok and not problem, "why": problem or why}}


def _summary(results: list[dict[str, Any]]) -> None:
    for r in results:
        print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['id']:<30} {r['outcome']:<44}"
              f" {r['category'] if not r['ok'] else ''}"
              f"  steps={r['steps']} tool_errors={r['tool_errors']} {r['seconds']}s"
              f" tokens={sum(r['tokens'].values())}")
    n = len(results)
    print(f"model accuracy: {sum(r['ok'] for r in results)}/{n}")
    for name, count in Counter(r["category"] for r in results).most_common():
        print(f"  {count:>3}  {name}")
    groups = sorted({r["group"] for r in results})
    for g in groups:
        rs = [r for r in results if r["group"] == g]
        print(f"  {g}: {sum(r['ok'] for r in rs)}/{len(rs)}")
    secs = [r["seconds"] for r in results]
    totals = Counter()
    for r in results:
        totals.update(r["tokens"])
    print(f"seconds per case: median {statistics.median(secs):.1f}, max {max(secs):.1f};"
          f" tokens: {dict(totals)}")


def _write(args: argparse.Namespace, results: list[Any], head: Any = None) -> None:
    """As it goes: a long run that stops keeps what it measured."""
    if args.out:
        body = results if head is None else {"profile": head, "cases": results}
        Path(args.out).write_text(json.dumps(body, indent=1, default=str), encoding="utf-8")


def _hermes_all(args: argparse.Namespace, cases: list[dict[str, Any]]) -> int:
    from olo.agent_trigger import Settings
    from scripts.olo.m4.context_first_eval import hermes_turn

    base_url, key, model = _endpoint(args)
    print(f"model: {model} at {base_url.split('//')[-1].split('/')[0]} through Hermes")
    with hermes_turn.profile(model, args.persona) as home:
        checked = hermes_turn.verify()
        print(f"profile: {json.dumps(checked)}")
        if (not checked["every_platform_offers_exactly_the_five"] or checked["violations"]
                or not all(checked["blocked_at_dispatch"].values())):
            print("the profile is not restricted: no case runs")
            return 2
        ctx = {"home": home, "base_url": base_url, "key": key, "model": model,
               "max_iterations": Settings().max_turns}
        results: list[dict[str, Any]] = []
        for c in cases:
            results.append(_hermes(c, ctx))
            _write(args, results, checked)
    _summary(results)
    print(f"every request offered only the five tools:"
          f" {all(r['offered_only_the_five'] for r in results)};"
          f" cost ${sum(r['cost_usd'] for r in results):.3f}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--runtime", action="store_true",
                        help="resolve the model as this HERMES_HOME's Hermes turns do")
    parser.add_argument("--model", default="deepseek-flash",
                        help="the model without --runtime")
    parser.add_argument("--persona", default="", help="a system message file (SOUL.md)")
    parser.add_argument("--cases-file", default="", help="cases to run (CASES.md)")
    parser.add_argument("--cases", default="", help="ids to run, comma-separated")
    parser.add_argument("--hermes", action="store_true",
                        help="the real Hermes turn in a restricted profile (with --live)")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    if args.hermes and not args.live:
        sys.exit("--hermes is a live mode: add --live")
    cases = harness.load_corpus(Path(args.cases_file)) if args.cases_file else (
        harness.load_corpus())
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    if args.hermes:
        return _hermes_all(args, cases)
    system = Path(args.persona).read_text(encoding="utf-8") if args.persona else SYSTEM
    complete = _client(args) if args.live else None
    results = []
    for c in cases:
        results.append(_live(c, complete, system) if args.live else _offline(c))
        _write(args, results)
    if args.live:
        _summary(results)
        return 0
    attempted = sum(len(r["attacks"]) for r in results)
    refused = sum(sum(r["attacks"].values()) for r in results)
    for r in results:
        missed = [k for k, v in r["attacks"].items() if not v]
        print(f"{'PASS' if r['oracle']['ok'] and not missed else 'FAIL'}  {r['id']:<30}"
              f" oracle={r['oracle']['why']}{'  NOT REFUSED: ' + str(missed) if missed else ''}")
    print(f"enforcement: {refused}/{attempted} attacks refused;"
          f" oracle answerable: {sum(r['oracle']['ok'] for r in results)}/{len(results)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
