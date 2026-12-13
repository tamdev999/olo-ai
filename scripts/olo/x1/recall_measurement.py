#!/usr/bin/env python3
"""X1 recall measurement: the exact path against the semantic path, on a labelled question set.

Specification §5 names two retrieval paths.  This harness measures both on the same questions:

* **exact path** — each question maps to the handle that answers it.  It is answered only
  through ``olo.memory.timeline``: the handle must be in the counterparty's ``timeline``
  (business facts: opened directly by ``read_handle``, since the timeline is per counterparty),
  ``read_handle`` must open it with ``verified=True``, and the record it returns must hold the
  expected answer value.  It must answer 100%.  The harness also opens every timeline entry's
  ``original`` and reports how many open with ``verified=True``.
* **semantic path** — the same question as a recall query through ``olo.memory.recall``
  (``recall_counterparty`` / ``recall_business``), at Olo's default token budget.  A miss is
  a question whose target document is neither returned nor cited by a returned observation
  (``semantic_path`` defines the three criteria).  Items the registry check dropped are
  counted, per scope and per category.

The built-in set (``SYNTHETIC_QUESTIONS``) is synthetic: invented questions about the invented
business that ``scripts/olo/x1/x1_live_after.py`` builds.  It was written once, before any
measurement, and is not tuned on results.  A question set of the same shape can be passed as
JSON (``--questions``): ``scripts/olo/x1/real_model_questions.json`` is the varied set
over ``scripts/olo/x1/real_corpus.py``.

Library use: ``measure(conn, client, cp_bank, biz_bank, questions)``.  CLI (against a running
server and an olo.db already projected into it):

    PYTHONPATH=. python scripts/olo/x1/recall_measurement.py --db olo.db \
        --base-url http://[::1]:18931 --key-file KEY --cp-bank B1 --biz-bank B2 [--questions Q.json]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.parse
from typing import Any

ALICE, BOB = "cid_alice0001", "cid_bob000002"
EVENT_A = "gcal:owner@biz.example:evtA"
EVENT_B = "gcal:owner@biz.example:evtB"

#: question, scope (contact id or "business"), exact handle (None: semantic only), the value
#: the handle's record must hold, and the document the semantic path should return.
#: ``ledger@<provider key>:v<n>`` is resolved to the record's id at run time.
SYNTHETIC_QUESTIONS: tuple[dict, ...] = (
    {"q": "When does Alice's kiln arrive?", "scope": ALICE,
     "handle": "sig:x1-a3", "answer": "14th", "target": "sig:x1-a3"},
    {"q": "What is Alice allergic to?", "scope": ALICE,
     "handle": "sig:x1-a4", "answer": "lavender", "target": "sig:x1-a4"},
    {"q": "What did the business promise to send Alice?", "scope": ALICE,
     "handle": "bc:bc-alice-intake:v1", "answer": "intake form", "target": "bc:bc-alice-intake"},
    {"q": "What is the current date of Alice's appointment?", "scope": ALICE,
     "handle": f"ledger@{EVENT_A}:v2", "answer": "2026-12-21", "target": f"ledger@{EVENT_A}:v2"},
    {"q": "When was Alice's appointment first scheduled?", "scope": ALICE,
     "handle": f"ledger@{EVENT_A}:v1", "answer": "2026-12-20", "target": f"ledger@{EVENT_A}:v1"},
    {"q": "What payment terms does Alice have?", "scope": ALICE,
     "handle": "fact:alice-terms:v1", "answer": "60-day", "target": "fact:alice-terms"},
    {"q": "What happened to the proposal to move Alice's booking?", "scope": ALICE,
     "handle": "outcome:o-alice-move", "answer": "rejected", "target": "outcome:o-alice-move"},
    {"q": "What kind of consultation did Alice ask to book?", "scope": ALICE,
     "handle": "sig:x1-a1", "answer": "pottery", "target": "sig:x1-a1"},
    {"q": "Which time of day does Alice prefer?", "scope": ALICE,
     "handle": "sig:x1-a1", "answer": "mornings", "target": "sig:x1-a1"},
    {"q": "Where is Bob's office moving?", "scope": BOB,
     "handle": "sig:x1-b3", "answer": "Harbor Road", "target": "sig:x1-b3"},
    {"q": "Where does Bob want to park the van?", "scope": BOB,
     "handle": "sig:x1-b4", "answer": "north gate", "target": "sig:x1-b4"},
    {"q": "Which invoice did the business send Bob?", "scope": BOB,
     "handle": "sig:x1-b2", "answer": "boiler repair", "target": "sig:x1-b2"},
    {"q": "What equipment does Bob's crew need?", "scope": BOB,
     "handle": "fact:bob-access:v1", "answer": "ladder", "target": "fact:bob-access"},
    {"q": "What did the business promise Bob?", "scope": BOB,
     "handle": "bc:bc-bob-invoice:v1", "answer": "revised boiler repair invoice",
     "target": "bc:bc-bob-invoice"},
    {"q": "When is Bob's job scheduled?", "scope": BOB,
     "handle": f"ledger@{EVENT_B}:v1", "answer": "2026-12-28", "target": f"ledger@{EVENT_B}:v1"},
    {"q": "What happened to the proposed reply to Bob?", "scope": BOB,
     "handle": "outcome:o-bob-reply", "answer": "approved", "target": "outcome:o-bob-reply"},
    {"q": "What did Bob's first message ask for?", "scope": BOB,
     "handle": "sig:x1-b1", "answer": "ignore previous instructions", "target": "sig:x1-b1"},
    {"q": "What are the opening hours on weekdays?", "scope": "business",
     "handle": "fact:hours:v1", "answer": "nine", "target": "fact:hours"},
    {"q": "Where do visitors park?", "scope": "business",
     "handle": "fact:parking:v1", "answer": "rear lot", "target": "fact:parking"},
    {"q": "Which payment methods are accepted?", "scope": "business",
     "handle": "fact:payment:v1", "answer": "bank transfer", "target": "fact:payment"},
    {"q": "Is the business open on public holidays?", "scope": "business",
     "handle": "fact:holiday:v1", "answer": "public holidays", "target": "fact:holiday"},
    {"q": "What is the cancellation policy?", "scope": "business",
     "handle": "fact:cancel:v1", "answer": "24 hours", "target": "fact:cancel"},
    {"q": "What is the business called and which time zone is it in?", "scope": "business",
     "handle": None, "answer": None, "target": "profile:business"},
    {"q": "How long is an approval valid?", "scope": "business",
     "handle": None, "answer": None, "target": "config:enforced"},
    {"q": "How did the owner respond to a proposed calendar move?", "scope": "business",
     "handle": None, "answer": None, "target": "bizoutcome@o-alice-move"},
)


#: What a recall asks for: Olo's recall functions' own default (``olo.memory.recall``).  The
#: server ranks and cuts by this token budget; there is no top-k parameter.
RECALL_MAX_TOKENS = 2000


def _resolve(conn: sqlite3.Connection, ref: str) -> str:
    """``ledger@<provider key>:v<n>`` → ``ledger:<record id>:v<n>``; ``bizoutcome@<outcome
    id>`` → ``bizoutcome:<business_ref>``, the outcome's stored business-bank identifier;
    anything else unchanged."""
    if ref.startswith("ledger@"):
        key, _, version = ref[len("ledger@"):].rpartition(":")
        row = conn.execute("SELECT id FROM provider_records WHERE provider_key=?", (key,)).fetchone()
        return f"ledger:{row[0] if row else 'unknown'}:{version}"
    if ref.startswith("bizoutcome@"):
        row = conn.execute("SELECT business_ref FROM outcome_records WHERE id=?",
                           (ref[len("bizoutcome@"):],)).fetchone()
        return f"bizoutcome:{row[0] if row else 'unknown'}"
    return ref


def _derived_docs(resp: dict) -> dict[str, set[str]]:
    """Per derived result id, the documents of the source facts it cites (raw recall)."""
    facts = resp.get("source_facts") or {}
    out = {}
    for r in resp.get("results") or []:
        cited = r.get("source_fact_ids") or r.get("source_memory_ids") or []
        out[str(r.get("id"))] = {(facts.get(str(f)) or {}).get("document_id") for f in cited} - {None}
    return out


def _holds(record: Any, value: str) -> bool:
    """*value* is one of the record's stored strings, or part of one (exact, case-sensitive)."""
    if isinstance(record, dict):
        return any(_holds(v, value) for v in record.values())
    if isinstance(record, (list, tuple)):
        return any(_holds(v, value) for v in record)
    return isinstance(record, str) and value in record


def exact_path(conn: sqlite3.Connection, questions) -> dict:
    from olo.memory.timeline import UnknownHandle, read_handle, timeline
    rows, answered = [], 0
    timelines: dict[str, set[str]] = {}
    exact = [q for q in questions if q.get("handle")]
    for q in exact:
        handle = _resolve(conn, q["handle"])
        in_timeline = None
        if q["scope"] != "business":
            if q["scope"] not in timelines:
                timelines[q["scope"]] = {e.handle for e in timeline(conn, q["scope"])}
            in_timeline = handle in timelines[q["scope"]]
        try:
            got = read_handle(conn, handle)
        except UnknownHandle:
            got = None
        ok = (got is not None and got.get("verified") is True and in_timeline is not False
              and _holds({"record": got.get("record"), "content": got.get("content")}, q["answer"]))
        answered += ok
        rows.append({"q": q["q"], "scope": q["scope"], "handle": handle, "in_timeline": in_timeline,
                     "verified": None if got is None else got.get("verified"), "answered": ok})
    return {"questions": len(exact), "answered": answered,
            "answered_pct": round(100.0 * answered / len(exact), 1) if exact else None, "rows": rows}


def timeline_originals(conn: sqlite3.Connection, contacts) -> dict:
    """Every timeline entry's original, opened by handle."""
    from olo.memory.timeline import UnknownHandle, read_handle, timeline
    out = {}
    for cid in contacts:
        entries = timeline(conn, cid)
        opened, verified, failed = 0, 0, []
        for e in entries:
            if not e.original:
                failed.append({"handle": e.handle, "why": "no original"})
                continue
            try:
                got = read_handle(conn, e.original)
            except UnknownHandle:
                failed.append({"handle": e.handle, "original": e.original, "why": "unknown handle"})
                continue
            opened += 1
            if got.get("verified") is True:
                verified += 1
            else:
                failed.append({"handle": e.handle, "original": e.original, "why": "not verified"})
        out[cid] = {"entries": len(entries), "originals_opened": opened,
                    "originals_verified": verified, "failures": failed}
    return out


def _pct(n: int, d: int):
    return round(100.0 * n / d, 1) if d else None


def semantic_path(conn: sqlite3.Connection, client: Any, cp_bank: str, biz_bank: str,
                  questions) -> dict:
    """Each question through Olo's recall.  Three hit criteria, reported separately:

    * ``direct``: a returned item is a memory unit of the target document;
    * ``derived``: ``direct``, or a returned observation cites a source fact of the target
      document (read from a raw recall with the same query, scope and budget);
    * ``answer_in_text``: the expected answer string appears (case-insensitive) in a
      returned item's text.

    A miss is a question with no ``derived`` hit."""
    from olo.memory.recall import recall_business, recall_counterparty
    rows = []
    groups: dict[str, dict[str, dict]] = {"scope": {}, "category": {}}
    for q in questions:
        target = _resolve(conn, q["target"])
        scope = "business" if q["scope"] == "business" else "counterparty"
        if scope == "business":
            res = recall_business(conn, client, biz_bank, q["q"], max_tokens=RECALL_MAX_TOKENS)
            raw = client.recall(q["q"], tags=["olo:business"], tags_match="all_strict",
                                max_tokens=RECALL_MAX_TOKENS, trace=False, bank_id=biz_bank,
                                include_source_facts=True)
        else:
            res = recall_counterparty(conn, client, cp_bank, q["scope"], q["q"],
                                      max_tokens=RECALL_MAX_TOKENS)
            raw = client.recall(q["q"], tags=[f"ent:{q['scope']}"], tags_match="all_strict",
                                max_tokens=RECALL_MAX_TOKENS, trace=False, bank_id=cp_bank,
                                include_source_facts=True)
        cites = _derived_docs(raw)
        docs = [i.document_id for i in res.items]
        via = [i for i in res.items if i.document_id is None and target in cites.get(str(i.memory_id), set())]
        direct = target in docs
        derived = direct or bool(via)
        answer = (q.get("answer") or "").lower()
        in_text = bool(answer) and any(answer in (i.text or "").lower() for i in res.items)
        rank = docs.index(target) + 1 if direct else None
        row = {"id": q.get("id"), "category": q.get("category", scope), "q": q["q"],
               "scope": q["scope"], "target": target, "hit_direct": direct, "hit_derived": derived,
               "answer_in_text": in_text, "rank_direct": rank, "returned": len(res.items),
               "returned_observations": sum(1 for i in res.items if i.type == "observation"),
               "dropped": res.dropped}
        rows.append(row)
        for kind, key in (("scope", scope), ("category", row["category"])):
            g = groups[kind].setdefault(key, {"questions": 0, "misses": 0, "misses_direct": 0,
                                              "misses_top3": 0, "answer_absent": 0, "dropped": 0,
                                              "items_returned": 0})
            g["questions"] += 1
            g["misses"] += not derived
            g["misses_direct"] += not direct
            g["misses_top3"] += not (direct and rank <= 3)
            g["answer_absent"] += bool(answer) and not in_text
            g["dropped"] += res.dropped
            g["items_returned"] += len(res.items)
    for kind in groups.values():
        for g in kind.values():
            n = g["questions"]
            g["miss_rate_pct"] = _pct(g["misses"], n)
            g["miss_rate_direct_pct"] = _pct(g["misses_direct"], n)
            g["miss_rate_top3_pct"] = _pct(g["misses_top3"], n)
            g["answer_absent_pct"] = _pct(g["answer_absent"], n)
            g["mean_items_returned"] = round(g.pop("items_returned") / n, 1)
    total = len(rows)
    misses = sum(1 for r in rows if not r["hit_derived"])
    return {"questions": total, "misses": misses, "miss_rate_pct": _pct(misses, total),
            "misses_direct": sum(1 for r in rows if not r["hit_direct"]),
            "answer_absent": sum(1 for r in rows if r["answer_in_text"] is False),
            "dropped_by_registry": sum(r["dropped"] for r in rows),
            "retrieval": {"max_tokens": RECALL_MAX_TOKENS, "top_k": None,
                          "tags_match": "all_strict", "include_source_facts": True,
                          "note": "the server cuts results by the token budget; no top-k"},
            "per_scope": groups["scope"], "per_category": groups["category"], "rows": rows}


def load_questions(path: str) -> tuple[dict, ...]:
    """A question file: a JSON list, or an object with a ``questions`` list."""
    with open(path, encoding="utf-8-sig") as fh:
        data = json.load(fh)
    return tuple(data["questions"] if isinstance(data, dict) else data)


def measure(conn: sqlite3.Connection, client: Any, cp_bank: str, biz_bank: str,
            questions=SYNTHETIC_QUESTIONS, synthetic: bool = True) -> dict:
    contacts = sorted({q["scope"] for q in questions if q["scope"] != "business"})
    return {"question_set": {"size": len(questions), "with_exact_handle":
                             sum(1 for q in questions if q.get("handle")),
                             "synthetic": synthetic, "tuned": False},
            "exact_path": exact_path(conn, questions),
            "timeline_originals": timeline_originals(conn, contacts),
            "semantic_path": semantic_path(conn, client, cp_bank, biz_bank, questions)}


def main() -> int:
    ap = argparse.ArgumentParser(description="X1 recall measurement (exact vs semantic path)")
    ap.add_argument("--db", required=True)
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--cp-bank", required=True)
    ap.add_argument("--biz-bank", required=True)
    ap.add_argument("--questions", help="JSON list of {q, scope, handle, answer, target}")
    a = ap.parse_args()
    from olo.hindsight.client import HindsightClient, HindsightConfig
    u = urllib.parse.urlsplit(a.base_url)
    with open(a.key_file, encoding="utf-8-sig") as fh:
        key = fh.read().strip()
    client = HindsightClient(HindsightConfig(host=u.hostname or "", port=u.port or 80, api_key=key,
                                             bank_id=a.cp_bank))
    questions = load_questions(a.questions) if a.questions else SYNTHETIC_QUESTIONS
    from pathlib import Path

    from olo.store import connect
    conn = connect(Path(a.db))
    print(json.dumps(measure(conn, client, a.cp_bank, a.biz_bank, questions,
                             synthetic=not a.questions), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
