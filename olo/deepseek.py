"""olo/deepseek.py — Olo's DeepSeek client and the budget that bounds its spend.

``make_deepseek_model_fn`` returns a function ``prompt -> (text, input_tokens, output_tokens)``
(or ``(text, estimated_total_tokens)`` when the API reports no usage) for one system message
the caller supplies: JSON out, non-thinking mode, temperature 0 by default.  ``call`` makes
one budgeted request: a request the ``Budget`` refuses is never made, every request made
counts toward the call cap (a failed one is charged at its conservative estimate), and the
OpenAI SDK's own retries are off, so one call is one HTTP request.

Pricing uses the DeepSeek list prices defined once in ``olo/m3/hindsight/budget.py``, shared
with the Hindsight usage guard.

No side effects at import time.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Optional

# DeepSeek pricing: one definition, shared with the Hindsight usage guard.
from olo.m3.hindsight.budget import COST_INPUT_PER_M as _DEEPSEEK_INPUT_PER_M
from olo.m3.hindsight.budget import COST_OUTPUT_PER_M as _DEEPSEEK_OUTPUT_PER_M

__all__ = [
    "DEEPSEEK_BASE_URL",
    "DEEPSEEK_MAX_RETRIES",
    "DEFAULT_DEEPSEEK_MODEL",
    "DEFAULT_MAX_OUTPUT_TOKENS",
    "Budget",
    "Reply",
    "call",
    "estimate_call_tokens",
    "make_deepseek_model_fn",
]

#: Output tokens assumed for a model function that does not declare its cap.
DEFAULT_MAX_OUTPUT_TOKENS: int = 400
#: ``deepseek-chat`` (DeepSeek V3) was discontinued on 2026-07-24; ``deepseek-flash`` is the
#: supported model (GET /models, 2026-11-26).  It thinks by default, so every request
#: disables thinking explicitly.
DEFAULT_DEEPSEEK_MODEL: str = "deepseek-flash"
DEEPSEEK_BASE_URL: str = "https://api.deepseek.com/v1"
#: Request field selecting non-thinking mode (DeepSeek thinking-mode guide:
#: ``thinking.type`` takes precedence over ``reasoning_effort``).
DEEPSEEK_NON_THINKING: dict = {"thinking": {"type": "disabled"}}
#: One model call is one HTTP request.  The OpenAI SDK retries a failed request twice by
#: default, invisibly to the Budget; that is switched off, so the call cap bounds requests
#: (and spend).
DEEPSEEK_MAX_RETRIES: int = 0
#: Seconds before a request is abandoned (the SDK default is ten minutes).
DEEPSEEK_TIMEOUT_S: float = 60.0


class Budget:
    """Mutable call and token budget for a session.

    Tracks input and output tokens separately for DeepSeek pricing.  Share one instance across
    the calls of one run.  Not thread-safe; use a per-request instance in concurrent settings.
    """

    def __init__(
        self,
        max_calls: int = 200,
        max_tokens_per_call: int = 3_000,
        max_total_tokens: int = 100_000,
    ) -> None:
        self.max_calls = max_calls
        self.max_tokens_per_call = max_tokens_per_call
        self.max_total_tokens = max_total_tokens
        self.calls_used: int = 0
        self.tokens_used: int = 0   # input + output combined
        self.cache_hits: int = 0
        self.cost_usd: float = 0.0
        #: Calls whose reported usage exceeded max_tokens_per_call despite the pre-call
        #: estimate (visible in report(); the estimate is conservative).
        self.per_call_overruns: int = 0
        #: Calls that raised; counted in calls_used and charged (charge_failed).
        self.failed_calls: int = 0

    def within_budget(self) -> bool:
        """True if another model call is within budget."""
        return (
            self.calls_used < self.max_calls
            and self.tokens_used < self.max_total_tokens
        )

    def call_refusal(self, estimated_tokens: int) -> Optional[str]:
        """Why a call estimated at *estimated_tokens* must not be made, or None.

        Enforces the per-call limit before any money is spent, as well as the call and
        total-token limits.
        """
        if self.calls_used >= self.max_calls:
            return f"call budget exhausted ({self.max_calls} calls)"
        if estimated_tokens > self.max_tokens_per_call:
            return (f"estimated {estimated_tokens} tokens exceeds the per-call limit "
                    f"of {self.max_tokens_per_call}")
        if self.tokens_used + estimated_tokens > self.max_total_tokens:
            return f"token budget exhausted ({self.max_total_tokens} tokens)"
        return None

    def charge(self, tokens: int, *, output_tokens: int = 0) -> None:
        """Record usage for one successful (non-cached) model call.

        ``tokens`` is input-only when ``output_tokens`` is given separately, else the total.
        """
        self.calls_used += 1
        self.tokens_used += tokens + output_tokens
        self.cost_usd += (
            tokens * _DEEPSEEK_INPUT_PER_M / 1_000_000
            + output_tokens * _DEEPSEEK_OUTPUT_PER_M / 1_000_000
        )

    def charge_failed(self, estimated_tokens: int) -> None:
        """Record a model call that raised (transport error, timeout, HTTP 5xx).

        It counts toward the call cap like any request, and its conservative token estimate is
        charged at the output rate: a failure can never let a run make more requests, or report
        less spend, than its budget.
        """
        self.calls_used += 1
        self.failed_calls += 1
        self.tokens_used += estimated_tokens
        self.cost_usd += estimated_tokens * _DEEPSEEK_OUTPUT_PER_M / 1_000_000

    def record_cache_hit(self) -> None:
        """Record a cache hit; no token cost."""
        self.cache_hits += 1

    def report(self) -> dict[str, Any]:
        """Return a JSON-serialisable summary of this session's usage."""
        return {
            "calls_used": self.calls_used,
            "tokens_used": self.tokens_used,
            "cache_hits": self.cache_hits,
            "cost_usd": round(self.cost_usd, 6),
            "per_call_overruns": self.per_call_overruns,
            "failed_calls": self.failed_calls,
        }

    def charge_reply(self, usage: tuple[int, ...]) -> None:
        """Charge one model reply's usage.

        ``(input_tokens, output_tokens)`` is priced exactly.  A single combined count cannot
        be split, so it is priced entirely at the (higher) output rate — an upper bound,
        never an under-count.
        """
        if len(usage) >= 2:
            self.charge(int(usage[0]), output_tokens=int(usage[1]))
            total = int(usage[0]) + int(usage[1])
        else:
            total = int(usage[0]) if usage else 0
            self.charge(0, output_tokens=total)
        if total > self.max_tokens_per_call:
            self.per_call_overruns += 1


def _deepseek_model_id(model: str, base_url: str, temperature: float, max_tokens: int) -> str:
    return (f"deepseek:{model}@{base_url}:thinking=disabled"
            f":temperature={temperature}:max_tokens={max_tokens}")


def make_deepseek_model_fn(
    *,
    system: str,
    model: str = DEFAULT_DEEPSEEK_MODEL,
    api_key: Optional[str] = None,
    base_url: str = DEEPSEEK_BASE_URL,
    max_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    temperature: float = 0,
) -> Callable[[str], tuple]:
    """A model function calling DeepSeek through the OpenAI-compatible API with *system* as
    its system message and JSON output.

    It maps ``prompt -> (text, input_tokens, output_tokens)`` when the API reports usage, else
    ``(text, estimated_total_tokens)``, and carries ``model_id`` and ``max_output_tokens``
    (used by the per-call budget check).  Reasoning tokens, should a reply report any, are
    charged as output on top of ``completion_tokens``: an upper bound whichever way the API
    counts them.  The key is *api_key*, else ``DEEPSEEK_API_KEY``; ValueError when neither.
    """
    resolved_key = api_key or os.environ.get("DEEPSEEK_API_KEY", "")
    if not resolved_key:
        raise ValueError(
            "DEEPSEEK_API_KEY is not set. "
            "Set the environment variable or pass api_key explicitly."
        )

    from openai import OpenAI  # lazy: no side effects at load

    client = OpenAI(api_key=resolved_key, base_url=base_url,
                    max_retries=DEEPSEEK_MAX_RETRIES, timeout=DEEPSEEK_TIMEOUT_S)

    def fn(prompt: str) -> tuple:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
            extra_body=DEEPSEEK_NON_THINKING,
        )
        text = resp.choices[0].message.content or ""
        usage = resp.usage
        if usage:
            details = getattr(usage, "completion_tokens_details", None)
            reasoning = int(getattr(details, "reasoning_tokens", 0) or 0)
            return (text, int(usage.prompt_tokens or 0),
                    int(usage.completion_tokens or 0) + reasoning)
        return text, max(len(text) // 4, 1)

    fn.model_id = _deepseek_model_id(model, base_url, temperature, max_tokens)  # type: ignore[attr-defined]
    fn.max_output_tokens = max_tokens  # type: ignore[attr-defined]
    return fn


def estimate_call_tokens(prompt: str, max_output_tokens: int) -> int:
    """Conservative token estimate for one call: ~3 chars/token + output cap."""
    return -(-len(prompt) // 3) + max_output_tokens


def _split_reply(reply: object) -> tuple[str, tuple[int, ...]]:
    """``(text, usage)`` from ``(text, total)`` or ``(text, input, output)``."""
    if not isinstance(reply, tuple) or len(reply) not in (2, 3):
        raise ValueError("model reply must be (text, total) or (text, input, output)")
    text = reply[0] if isinstance(reply[0], str) else ""
    return text, tuple(int(x or 0) for x in reply[1:])


@dataclass(frozen=True)
class Reply:
    """One budgeted call's result: the model's text, or why there is none (``refused``: the
    budget did not allow the request, which was not made; ``failed``: the request raised or
    returned nothing)."""

    text: str = ""
    refused: str = ""
    failed: str = ""


def call(fn: Callable[[str], tuple], prompt: str, budget: Budget) -> Reply:
    """One request of *prompt* to *fn* within *budget* (module docstring)."""
    estimate = estimate_call_tokens(
        prompt, int(getattr(fn, "max_output_tokens", DEFAULT_MAX_OUTPUT_TOKENS)))
    refusal = budget.call_refusal(estimate)
    if refusal:
        return Reply(refused=refusal)
    try:
        text, usage = _split_reply(fn(prompt))
    # health: allow BLE001 -- any failure of the request is its outcome, charged
    except Exception as exc:
        # The request may still have been billed: it counts toward the call cap, and its
        # estimate is charged at the output rate.
        budget.charge_failed(estimate)
        return Reply(failed=f"model call failed: {type(exc).__name__}")
    budget.charge_reply(usage)
    if not text:
        return Reply(failed="model returned an empty response")
    return Reply(text=text)
