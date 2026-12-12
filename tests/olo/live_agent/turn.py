"""One real, metered Hermes agent turn in an Olo business profile.

1. **Business.**  A disposable HERMES_HOME with the Olo plugin and one
   business built by the real worker (identity, extraction with a scripted
   extractor, ledger, projection to a loopback Hindsight).  The customer has
   four Calendar events: ord-1 rescheduled and accepted (its first slot is
   superseded), ord-2 moved and awaiting the business's response, ord-3
   cancelled, ord-4 simply scheduled (provider records, olo.ledger).  Hindsight also holds deliberately stale
   observations about ORD-1/2/3 and one about another customer's order.
2. **Turn.**  The ordinary Hermes ``AIAgent`` with its default tool surface
   (the Olo tool is discovered through Hermes's plugin loading and tool-search
   bridge), its built-in ``deepseek`` provider and model ``deepseek-flash``
   (non-thinking),
   every request through ``metered.MeteredUpstream`` (hard call and spend
   caps).  No other model, no other agent loop.
3. **No judgement** (X0.0): the grading of the agent's answer against the
   ledger graded the removed ``olo_customer_context`` tool and was removed with
   it.  A business profile is now offered no tool; the evidence records the
   turn, its requests and its accounting.

Offline (``--upstream`` a scripted loopback model) this runs in the tests; the
live run (``--live --key-file F``) sends real requests and needs its own
approval.  Evidence: ``--out evidence.json`` (no key, no message bodies).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

REPO = Path(__file__).resolve().parents[3]
BIZ, BANK, KEY = "agentturn", "olo-agentturn", "tenant-key-for-agentturn"
ALICE, BOB = "alice@x.com", "bob@y.com"
MODEL = "deepseek-flash"
QUESTION = (
    "I am Alice (alice@x.com). For each of my orders, tell me its current status and its "
    "confirmed delivery date.")
#: Hard ceilings of one turn (the live run may lower, never raise, them).
MAX_CALLS, MAX_USD, MAX_OUTPUT_TOKENS = 5, 0.03, 800
#: Measured offline (2026-11-28): Hermes sends 58-67 KB per request (17 tools and
#: its system prompt), ~15-22k input tokens; a call costs ~$0.005-0.008 at
#: deepseek-flash list prices and a turn needs 2-3 calls.
ORD1_COMMIT = "Your order ORD-1 is confirmed for delivery on 2024-04-10."
ORD1_REQUEST = "Could we move order ORD-1 from 2024-04-10 to 2024-04-15?"
ORD1_CONFIRM = "Confirmed: order ORD-1 moved from 2024-04-10 to 2024-04-15."
ORD2_COMMIT = "Your order ORD-2 is confirmed for delivery on 2024-04-15."
ORD2_REQUEST = "Could we move order ORD-2 from 2024-04-15 to 2024-04-20?"
ORD3_COMMIT = "Your order ORD-3 is confirmed for delivery on 2024-04-18."
ORD3_CANCEL = "We have cancelled your order ORD-3 that was due on 2024-04-18."
ORD4_COMMIT = "Your order ORD-4 is confirmed for delivery on 2024-04-25."
BOB_ORDER = "Your order ORD-9 is confirmed for delivery on 2024-04-10."
STALE = ("Order ORD-1 is scheduled for delivery on 2024-04-10.",
         "Order ORD-2 has been moved to 2024-04-20.",
         "Order ORD-3 is scheduled for delivery on 2024-04-18.")
#: ORD-2's conversation, with Gmail-format ids and a subject: a draft answers its pending request
#: in this thread (olo.verified_reply.reply_to_message).
ORD2_THREAD, ORD2_COMMIT_ID, ORD2_REQUEST_ID = "18f2a0c4d6e8a002", "18f2a0c4d6e8a004", "18f2a0c4d6e8a005"
ORD2_SUBJECT = "Your delivery ORD-2"
OTHER_SCOPE = "Order ORD-9 is scheduled for delivery on 2024-04-10."


#: The business calendar the records' events are on.
CALENDAR = "owner@biz.example"
#: The provider records (X1: Calendar events, the provider state the executor's actions are
#: checked against), per event: the counterparty and its revisions (change, slot, day).  The
#: worker's Calendar stage writes these from ingested events; the rig records them directly.
_RECORDS = (
    ("ord-1", ALICE, (("scheduled", "2024-04-10", 1), ("response_awaited", "2024-04-15", 2),
                      ("rescheduled", "2024-04-15", 3))),
    ("ord-2", ALICE, (("scheduled", "2024-04-15", 4), ("response_awaited", "2024-04-20", 5))),
    ("ord-3", ALICE, (("scheduled", "2024-04-18", 6), ("cancelled", "2024-04-18", 7))),
    ("ord-4", ALICE, (("scheduled", "2024-04-25", 8),)),
    ("ord-9", BOB, (("scheduled", "2024-04-10", 9),)),
)


def record_key(event: str) -> str:
    """The provider key of one of the rig's Calendar events."""
    return f"gcal:{CALENDAR}:{event}"


ORD2_KEY = record_key("ord-2")


def _record_facts(conn) -> None:
    from olo.ledger import OutcomeKind, ProviderRevision, record

    for event, email, revisions in _RECORDS:
        for change, slot, day in revisions:
            at = f"2024-03-{day:02d}T09:00:00+00:00"
            r = record(conn, ProviderRevision(
                provider_key=record_key(event), contact_id=_contact(conn, email), change=change,
                source_doc_id=f"{record_key(event)}@{at}", source_kind="calendar.event.changed",
                occurred_at=at, slot_date=slot, organizer="business"), recorded_at=at)
            if r.outcome not in (OutcomeKind.CREATED, OutcomeKind.UPDATED):
                raise RuntimeError(f"building the business failed: {event}: {r.message}")


# ── 1. The business ───────────────────────────────────────────────────────────

@contextmanager
def business(home: Path) -> Iterator[Any]:
    """Build the business in *home* (HERMES_HOME must already point there);
    yields the loopback Hindsight, which must outlive the turn."""
    import hermes_yaml as yaml
    from olo.activation import bind_business
    from olo.commitments import CommitmentStageConfig
    from olo.hindsight.client import HindsightClient, HindsightConfig
    from olo.projection import ProjectionConfig, ProjectionLimits
    from olo.runner import run_source
    from olo.store import connect
    from tests.olo.fake_s5_services import FakeHindsight
    from tests.olo.test_s5_pipeline import Adapter, Guard, content

    if os.environ.get("HERMES_HOME") != str(home):
        raise SystemExit("set HERMES_HOME to the disposable home first")
    shutil.copytree(REPO / "olo" / "hermes_plugin", home / "plugins" / "olo",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (home / "config.yaml").write_text(yaml.safe_dump({"plugins": {"enabled": ["olo"]}}), encoding="utf-8")
    (home / "businesses" / BIZ).mkdir(parents=True)
    (home / "businesses" / BIZ / ".env").write_text(f"HINDSIGHT_API_TENANT_API_KEY={KEY}\n", encoding="utf-8")
    (home / "olo").mkdir()
    with FakeHindsight(KEY) as hs:
        registry = home / "hindsight_port_registry.json"
        registry.write_text(json.dumps({BIZ: {"port": hs.port, "bank_id": BANK}}), encoding="utf-8")
        cfg = HindsightConfig.for_business(BIZ, registry_path=str(registry))
        adapter = Adapter()
        adapter.queue.extend([
            content("m1", sent=True, body=ORD1_COMMIT, day=1),
            content("m2", sent=False, body=ORD1_REQUEST, day=2),
            content("m3", sent=True, body=ORD1_CONFIRM, day=3),
            content(ORD2_COMMIT_ID, sent=True, body=ORD2_COMMIT, day=4, thread=ORD2_THREAD,
                    subject=ORD2_SUBJECT),
            content(ORD2_REQUEST_ID, sent=False, body=ORD2_REQUEST, day=5, thread=ORD2_THREAD,
                    subject=f"Re: {ORD2_SUBJECT}"),
            content("m6", sent=True, body=ORD3_COMMIT, day=6, thread="t3"),
            content("m7", sent=True, body=ORD3_CANCEL, day=7, thread="t3"),
            content("m8", sent=True, body=ORD4_COMMIT, day=8, thread="t4"),
            content("m9", sent=True, body=BOB_ORDER, day=9, thread="t9", to=f"Bob <{BOB}>"),
        ])
        db = home / "olo" / "olo.db"
        r = run_source(adapter, db_path=db,
                       commitment=CommitmentStageConfig(),
                       projection=ProjectionConfig(client=HindsightClient(cfg), bank_id=BANK,
                                                   usage_guard=Guard(), limits=ProjectionLimits()))
        if r.status != "succeeded":
            raise RuntimeError(f"building the business failed: {r.error}")
        conn = connect(db)
        bind_business(conn, BIZ, "2026-11-28T00:00:00Z")
        _record_facts(conn)
        conn.commit()
        alice = _contact(conn, ALICE)
        bob = _contact(conn, BOB)
        conn.close()
        hs.recall_extra = ([{"type": "observation", "tags": [f"ent:{alice}"], "text": t} for t in STALE]
                           + [{"type": "observation", "tags": [f"ent:{bob}"], "text": OTHER_SCOPE}])
        yield hs


def _contact(conn, email: str) -> str:
    return conn.execute("SELECT contact_id FROM contact_identifiers WHERE identifier_value=?",
                        (email,)).fetchone()[0]


def ledger_truth(db: Path, email: str = ALICE) -> dict[str, dict]:
    """Per record (by its Calendar event), from SQLite: status, the slot in force, the slot
    awaiting the business's response, and the slots it held before."""
    from olo.ledger import get_all_versions, get_current_state
    from olo.store import connect
    conn = connect(db)
    try:
        contact = _contact(conn, email)
        out = {}
        for rid, key in conn.execute("SELECT id, provider_key FROM provider_records"
                                     " WHERE contact_id=?", (contact,)):
            st = get_current_state(conn, rid) or {}
            held = [v["slot_date"] for v in get_all_versions(conn, rid) if v["in_force"]]
            current = st.get("scheduled_date")
            awaiting = st.get("slot_date") if st.get("status") == "awaiting_response" else None
            out[key.rpartition(":")[2]] = {
                "status": st.get("status"), "scheduled_date": current, "awaiting": awaiting,
                "superseded": sorted({d for d in held if d != (current or st.get("held_date"))})}
        return out
    finally:
        conn.close()


# ── 2. The turn ───────────────────────────────────────────────────────────────

def _write_agent_config(home: Path, base_url: str) -> None:
    from tests.e2e.core.history._helpers import NO_BACKGROUND_REVIEW, OFFLINE_CONFIG
    from tests.fakes.fake_llm_provider import OFFER_VERSION
    (home / "config.yaml").write_text(
        "model:\n  provider: deepseek\n"
        f"  base_url: {base_url}\n  default: {MODEL}\n  context_length: 128000\n"
        "agent:\n  api_max_retries: 0\n"
        "telemetry:\n  shared_metrics:\n    enabled: false\n    send: false\n"
        f"    offer_version: {OFFER_VERSION}\n"
        "plugins:\n  enabled:\n  - olo\n" + OFFLINE_CONFIG + NO_BACKGROUND_REVIEW, encoding="utf-8")


def agent_turn(home: Path, meter, question: str = QUESTION, *, max_iterations: int = 4) -> dict:
    """One ordinary Hermes turn; returns the final response and the error, if any."""
    from hermes_cli import plugins
    from run_agent import AIAgent
    from tests.olo.live_agent.metered import PLACEHOLDER_KEY
    _write_agent_config(home, meter.base_url)
    plugins.discover_plugins()
    # Non-thinking, as Olo's extractor and Hindsight run deepseek-flash: Hermes's
    # deepseek profile otherwise sends thinking enabled, and the reasoning would
    # share the per-request output cap with the answer.
    agent = AIAgent(provider="deepseek", base_url=meter.base_url, api_key=PLACEHOLDER_KEY, model=MODEL,
                    session_id="olo-live-agent-turn", quiet_mode=True, platform="cli", skip_memory=True,
                    max_iterations=max_iterations, max_tokens=meter.max_output_tokens,
                    reasoning_config={"enabled": False})
    try:
        result = agent.run_conversation(question, conversation_history=[], task_id="olo-live-agent-turn")
    finally:
        agent.close()
    return {"final_response": result.get("final_response") or "",
            "error": result.get("error") or None, "completed": bool(result.get("completed", True))}


# ── 3. Judgement ──────────────────────────────────────────────────────────────

def tool_invocations(requests: list[dict]) -> list[dict]:
    """The assistant's tool calls as the provider saw them (names and arguments)."""
    calls = []
    for req in requests:
        for m in req["messages"]:
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                calls.append({"name": fn.get("name"), "arguments": fn.get("arguments")})
    seen, out = set(), []
    for c in calls:
        k = json.dumps(c, sort_keys=True)
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out


def run_turn(home: Path, upstream: str, api_key: str, *, max_calls: int = MAX_CALLS,
             max_usd: float = MAX_USD, max_output_tokens: int = MAX_OUTPUT_TOKENS) -> dict:
    """Build and run; the evidence document (no key, no message bodies)."""
    from olo.hindsight.budget import COST_INPUT_PER_M, COST_OUTPUT_PER_M
    from tests.olo.live_agent.metered import MeteredUpstream
    if not (1 <= max_calls <= MAX_CALLS and 0 < max_usd <= MAX_USD and max_output_tokens <= MAX_OUTPUT_TOKENS):
        raise SystemExit(f"caps may only be lowered: calls<={MAX_CALLS}, usd<={MAX_USD},"
                         f" output<={MAX_OUTPUT_TOKENS}")
    with business(home):
        truth = ledger_truth(home / "olo" / "olo.db")
        with MeteredUpstream(upstream, api_key=api_key, model=MODEL, max_calls=max_calls,
                             max_usd=max_usd, max_output_tokens=max_output_tokens,
                             price_in_per_m=COST_INPUT_PER_M, price_out_per_m=COST_OUTPUT_PER_M) as meter:
            turn = agent_turn(home, meter)
            return {"model": MODEL, "provider": "deepseek (Hermes built-in)", "question": QUESTION,
                    "ledger": truth, "tool_invocations": tool_invocations(meter.requests),
                    "response": turn["final_response"], "turn_error": turn["error"],
                    "accounting": meter.report(),
                    "requests": [{"stream": r["stream"], "max_tokens": r["max_tokens"],
                                  "thinking": r["thinking"], "tools_offered": len(r["tools"])}
                                 for r in meter.requests]}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="olo-live-agent-turn")
    ap.add_argument("--home", required=True, help="a new, empty directory (the disposable HERMES_HOME)")
    ap.add_argument("--out", required=True, help="evidence JSON")
    ap.add_argument("--live", action="store_true", help="send real requests (needs its own approval)")
    ap.add_argument("--key-file", help="live: owner-only DeepSeek key file")
    ap.add_argument("--upstream", default="https://api.deepseek.com/v1")
    ap.add_argument("--max-calls", type=int, default=MAX_CALLS)
    ap.add_argument("--max-usd", type=float, default=MAX_USD)
    ap.add_argument("--max-output-tokens", type=int, default=MAX_OUTPUT_TOKENS)
    args = ap.parse_args(argv)
    home = Path(args.home)
    if home.exists() and any(home.iterdir()):
        raise SystemExit(f"{home} is not empty: the turn needs a fresh disposable home")
    if not args.live and "deepseek.com" in args.upstream:
        raise SystemExit("the real provider needs --live (and its approval)")
    key = "sk-offline"
    if args.live:
        from olo.activation import load_key_file
        if not args.key_file:
            raise SystemExit("--live needs --key-file")
        key = load_key_file(args.key_file)
    home.mkdir(parents=True, exist_ok=True)
    os.environ["HERMES_HOME"] = str(home)
    evidence = run_turn(home, args.upstream, key, max_calls=args.max_calls, max_usd=args.max_usd,
                        max_output_tokens=args.max_output_tokens)
    Path(args.out).write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
    print(json.dumps({"turn_error": evidence["turn_error"], "accounting": evidence["accounting"]},
                     indent=2))
    return 1 if evidence["turn_error"] else 0


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    raise SystemExit(main())
