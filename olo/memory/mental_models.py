"""The business bank's initial mental models (§5, "Business memory is foundational").

Hindsight generates a mental model by reflect over the memories its tags select and refreshes it
after each consolidation (``refresh_after_consolidation``).  Each reads memories only, never the
other model (``exclude_mental_models``): a refresh that read the other model's earlier text could
carry retired content across a completed refresh (Neon's re-audit, R2).  Olo defines them and never writes
their content (Hindsight offers no way to, and Olo writes no learning code).  Both are scoped to
the business bank's tag, so they read business-bank memories only; the business bank holds
nothing that identifies a counterparty, so neither can.

``ensure_mental_models`` creates a missing model and corrects a definition that differs; it is
idempotent and reports, per model, created / updated / unchanged / not_generated / unavailable.
``not_generated`` is a definition Hindsight holds with no generated content (it keeps one after a
create it could not generate: HTTP 500 with no model configured, verified live), so a model that
never existed is never reported unchanged.  A Hindsight that cannot generate them is reported,
never worked around (assumption A4).

Creating, correcting or refreshing a model makes Hindsight run its model, so each is a
model-triggering operation (F6): the projection passes ``allowed`` (its usage guard: nothing is
requested once the budget is spent or usage cannot be read) and ``ops`` (its operation
accounting: the intent is persisted before the request is sent, and the operation the server
returns is recorded against it, so polling, timeout, cancellation and recovery cover it — a reply
lost after the server accepted the request is found again by the projection, never assumed).

``refresh_mental_models`` asks Hindsight to regenerate each model and ``refreshed_since`` reads
whether each has been regenerated after a moment.  The projection uses both to settle a refresh
it owes after deleting a business-bank document (olo.projection._refresh_owed): the requirement
is persisted with the deletion and cleared only when every model reports a later refresh, so
retired text does not stay in a model.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Optional, Protocol

from olo.memory.documents import BUSINESS_SCOPE_TAG

__all__ = ["MENTAL_MODELS", "ensure_mental_models", "refresh_mental_models", "refreshed_since",
           "utc_instant"]

_TRIGGER = {"refresh_after_consolidation": True, "exclude_mental_models": True}
MENTAL_MODELS: tuple[dict, ...] = (
    {"id": "olo-business-operations", "name": "How the business operates",
     "source_query": "How does this business operate: what it offers, its policies, its hours "
                     "and the rules it enforces?",
     "tags": [BUSINESS_SCOPE_TAG], "max_tokens": 1024, "trigger": _TRIGGER},
    {"id": "olo-owner-responses", "name": "How the owner has responded to proposals",
     "source_query": "How has the owner responded to proposed actions: which were approved, "
                     "approved after an edit, rejected or left to expire, and what followed?",
     "tags": [BUSINESS_SCOPE_TAG], "max_tokens": 1024, "trigger": _TRIGGER},
)
_DEFINED = ("name", "source_query", "tags", "max_tokens", "trigger")


class Operations(Protocol):
    """The projection's accounting of one model-triggering request (olo.projection)."""

    def intent(self, model_id: str, action: str) -> str: ...
    def sent(self, intent: str, reply: dict) -> Optional[str]: ...
    def failed(self, intent: str, exc: BaseException) -> None: ...


def _send(ops: Optional[Operations], model_id: str, action: str, call: Callable[[], Any]) -> dict:
    """Run one model-triggering request with its intent persisted first (when *ops* is given)."""
    if ops is None:
        return call() or {}
    intent = ops.intent(model_id, action)
    try:
        reply = call() or {}
    except BaseException as exc:
        ops.failed(intent, exc)
        raise
    ops.sent(intent, reply)
    return reply


def _differs(have: dict, want: dict) -> dict:
    out = {}
    for key in _DEFINED:
        got = have.get(key)
        if key == "trigger":
            got = {k: (got or {}).get(k) for k in want[key]}
        if key == "tags":
            got = sorted(got or [])
            if got != sorted(want[key]):
                out[key] = want[key]
            continue
        if got != want[key]:
            out[key] = want[key]
    return out


def ensure_mental_models(client: Any, bank_id: str, *,
                         allowed: Optional[Callable[[], bool]] = None,
                         ops: Optional[Operations] = None) -> dict[str, str]:
    """Create a missing model and correct a definition that differs (see module).  A create or
    a correction is requested only while *allowed* says the budget permits it; otherwise the
    model is reported ``deferred: budget``."""
    from olo.hindsight.client import HindsightAPIError, HindsightError
    report: dict[str, str] = {}
    for model in MENTAL_MODELS:
        mid = model["id"]
        try:
            try:
                have = client.get_mental_model(mid, bank_id=bank_id)
            except HindsightAPIError as exc:
                if exc.status_code != 404:
                    raise
                if allowed is not None and not allowed():
                    report[mid] = "deferred: budget"
                    continue
                _send(ops, mid, "create",
                      lambda m=model: client.create_mental_model(dict(m), bank_id=bank_id))
                report[mid] = "created"
                continue
            changes = _differs(have, model)
            if changes:
                if allowed is not None and not allowed():
                    report[mid] = "deferred: budget"
                    continue
                client.update_mental_model(mid, changes, bank_id=bank_id)
            generated = bool(have.get("content")) and bool(have.get("last_refreshed_at"))
            report[mid] = ("updated" if changes else "unchanged") if generated else "not_generated"
        except HindsightError as exc:
            report[mid] = f"unavailable: HTTP {getattr(exc, 'status_code', None)}"
    return report


def refresh_mental_models(client: Any, bank_id: str, *,
                          ops: Optional[Operations] = None) -> dict[str, dict]:
    """Ask Hindsight to regenerate each model: per model, ``operation_id`` (None when the reply
    names none) or ``error``.  The caller has passed its usage guard first."""
    from olo.hindsight.client import HindsightError
    report: dict[str, dict] = {}
    for model in MENTAL_MODELS:
        try:
            reply = _send(ops, model["id"], "refresh",
                          lambda m=model: client.refresh_mental_model(m["id"], bank_id=bank_id))
            op = reply.get("operation_id")
            report[model["id"]] = {"operation_id": str(op) if op else None, "error": None}
        except HindsightError as exc:
            report[model["id"]] = {"operation_id": None,
                                   "error": f"HTTP {getattr(exc, 'status_code', None)}"}
    return report


def utc_instant(value: str) -> datetime:
    """An ISO-8601 timestamp as a UTC instant, whatever its offset is written as ("Z",
    "+00:00", another offset; none is UTC), so two timestamps compare as instants."""
    dt = datetime.fromisoformat(str(value))
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(UTC)


def refreshed_since(client: Any, bank_id: str, since: str) -> dict[str, bool]:
    """Per model, whether Hindsight reports generated content refreshed at or after *since*
    (False when it cannot say: a missing model, an unreadable one, no content)."""
    from olo.hindsight.client import HindsightError

    out: dict[str, bool] = {}
    for model in MENTAL_MODELS:
        try:
            have = client.get_mental_model(model["id"], bank_id=bank_id)
            at = have.get("last_refreshed_at")
            out[model["id"]] = bool(have.get("content")) and bool(at) and (
                utc_instant(at) >= utc_instant(since))
        except (HindsightError, ValueError, TypeError):
            out[model["id"]] = False
    return out
