#!/usr/bin/env python3
"""X2 Stage 1 derived memory invalidation against a real, disposable Hindsight 1.2.1 with the
delayed loopback stub model: Fable's verification items 1–11 (combined ruling; report:
docs/olo/x2/HINDSIGHT_DERIVED_REAL.md).  Item 12 (a real-model run) is prepared separately and not
run here.

Driven through Olo's own paths — the projection stage, its outbox, operation and invalidation
records, the recall gate's scope check (``olo.hindsight_derived.learned_current``) and Olo's
supervisor (``olo.hindsight_service``) running the real ``hindsight-api`` — against the X1 stack's
disposable PostgreSQL database, as scripts/olo/x2/hindsight_async_probe.py is (its classes are
reused).  The server runs with short time limits of its own (``LIMIT_S``) and a small round limit
(``ROUND``), written to its home's ``.env`` as Olo's deployment would set them; every other
setting is the stack's.  Banks: ``x2dcp`` (counterparty), ``x2dbiz`` (business).

Each item's check records what was observed and reports PASS or FAIL.  Synthetic one-line
documents, the stub model: no spend, no personal data, nothing leaves the loopback.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import sqlite3
import sys
import time
import types
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hindsight_async_probe as ap  # noqa: E402

from olo import projection  # noqa: E402
from olo.hindsight.client import HindsightAPIError  # noqa: E402
from olo.hindsight_derived import learned_current  # noqa: E402
from olo.hindsight_replace import confirmed_renderings  # noqa: E402
from olo.hindsight_unsettled import unsettled_operations  # noqa: E402
from olo.projection import (PROSE_STRATEGY, ProjectionConfig, ProjectionLimits,  # noqa: E402
                            run_projection_stage)
from olo.signals import format_utc  # noqa: E402
from olo.store import connect, migrate  # noqa: E402

CP, BIZ = "x2dcp", "x2dbiz"
LIMIT_S = 40          # the server's consolidation and reflect wall-clock limits, for item 9
ROUND = 4             # memories per consolidation round, for item 4's successor
HOLD_S = 15           # longest any other item holds a model call: well inside LIMIT_S
ap.CP, ap.BIZ = CP, BIZ


def pitem(doc: str, content: str, contact: str = "cid_a", *, bank: str = CP,
          linked: bool = True) -> dict:
    """A counterparty document (verified prose of *contact*, or unlinked prose), or a business
    document; the shapes Olo projects."""
    if bank == BIZ:
        return {"document_id": doc, "content": content, "context": "Owner fact",
                "timestamp": "2026-12-15T09:00:00+00:00",
                "tags": ["olo:business", "kind:owner_fact"],
                "metadata": {"kind": "probe", "render_version": "x2derived"},
                "observation_scopes": [["olo:business"]], "strategy": projection.BUSINESS_STRATEGY}
    tags = [f"ent:{contact}", "ym:2026-12", "olo:prose"] if linked else ["ym:2026-12"]
    scopes = [[f"ent:{contact}", "ym:*"], [f"ent:{contact}"]] if linked else [["ym:*"]]
    return {"document_id": doc, "content": content, "context": f"Email · {doc}",
            "timestamp": "2026-12-15T09:00:00+00:00", "tags": tags,
            "metadata": {"kind": "probe", "render_version": "x2derived"},
            "observation_scopes": scopes, "strategy": PROSE_STRATEGY}


class DRun(ap.Run):
    """The asynchronous probe's run, with every clear, deletion and consolidation request Olo
    sends recorded, and the projection limits a scenario needs."""

    def __init__(self, a) -> None:
        super().__init__(a)
        self.hcfg.bank_id = CP
        self.sent: list[dict] = []
        for name in ("clear_observations", "clear_memory_observations", "trigger_consolidation",
                     "delete_document", "refresh_mental_model", "list_memories"):
            self._record(name)
        self.fail: dict[str, Exception] = {}

    def _record(self, name: str) -> None:
        real = getattr(self.client, name)

        def recorded(*args, **kwargs):
            self.sent.append({"call": name, "args": [str(a) for a in args],
                              "kwargs": {k: str(v) for k, v in kwargs.items()},
                              "at": format_utc(ap.now_dt())})
            if name in self.fail:
                raise self.fail.pop(name)
            return real(*args, **kwargs)
        setattr(self.client, name, recorded)

    def calls(self, name: str, since: int = 0) -> list[dict]:
        return [c for c in self.sent[since:] if c["call"] == name]

    def stage(self, bank: str, *, timeout: int = 60, client: Any = None, **limits) -> dict:
        wanted = [dict(i) for i in self.items[bank]]
        projection.desired_documents = lambda *a, **k: [dict(i) for i in wanted]
        projection.desired_all = lambda *a, **k: [dict(i) for i in wanted]
        projection.business_bank = lambda *a, **k: types.SimpleNamespace(
            items=[dict(i) for i in wanted], held=[])
        cfg = ProjectionConfig(client=client or self.client, bank_id=bank, usage_guard=self.guard,
                               limits=ProjectionLimits(operation_timeout_minutes=timeout,
                                                       **limits),
                               await_commitment=False,
                               role="business" if bank == BIZ else "counterparty")
        counts = run_projection_stage(self.conn, ap.SOURCE, cfg, ap.now_dt)
        return {k: v for k, v in counts.items() if v not in (0, None, {}, [])}

    # ── what Olo and the server hold ──
    def current(self, bank: str):
        return {i["document_id"]: projection._fingerprint(i) for i in self.items[bank]}.get

    def learned(self, bank: str, scope: str) -> bool:
        return learned_current(self.conn, bank, scope, self.current(bank))

    def owed(self, bank: str) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT scope FROM hindsight_invalidation_due WHERE bank_id=? AND discharged_at IS"
            " NULL ORDER BY scope", (bank,))]

    def olo_ops(self, bank: str, kind: str) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT operation_id FROM hindsight_operations WHERE bank_id=? AND kind=?"
            " ORDER BY rowid", (bank, kind))]

    def obs(self, bank: str, tag: str | None = None) -> list[dict]:
        return [o for o in self.observations(bank) if tag is None or tag in (o.get("tags") or [])]

    def with_text(self, bank: str, text: str) -> list[dict]:
        return [{"id": o["id"], "text": o.get("text"), "sources": o.get("source_memory_ids")}
                for o in self.observations(bank) if text in (o.get("text") or "")]

    def server_running(self, bank: str) -> list[str]:
        return [str(o.get("id")) for o in self.server_ops(bank, "consolidation")
                if o.get("status") in ("pending", "processing")]

    def settle(self, bank: str, timeout: float = 240, **limits) -> dict:
        """Stage *bank* until nothing is owed, no consolidation runs or is pending, and nothing of
        Olo's is unsettled: the quiet state every item starts from."""
        last: dict = {}

        def quiet() -> bool:
            nonlocal last
            last = self.stage(bank, **limits)
            return (not self.owed(bank) and not self.server_running(bank)
                    and not unsettled_operations(self.conn, bank, ("consolidation", "server",
                                                                   "mental_model", "retain"))
                    and not self.client.count_memories(
                        consolidation_state="pending", bank_id=bank,
                        tags=["olo:business" if bank == BIZ else "olo:prose"]))
        ok = ap.wait_until(quiet, timeout, 2)
        return {"quiet": bool(ok), "last": last}


def ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def no_cancel_sent(r: DRun, ops: list[str]) -> bool:
    return not [c for c in r.cancels if c["op"] in ops]


# ── Item 9 (first: A2 rests on it): the server's own time limits ──────────────

def item9_consolidation(r: DRun) -> None:
    r.items[CP] = [pitem("sig:x2d:t1", "The customer prefers morning calls.", "cid_t")]
    r.until_confirmed(CP, "sig:x2d:t1")
    r.stub.hold("consolidation", 1)
    r.stage(CP)
    held = ap.wait_until(lambda: r.stub.held("consolidation") == 1, 90)
    op = r.olo_ops(CP, "consolidation")[-1]
    t0 = time.monotonic()
    overdue = r.stage(CP, timeout=0)                       # past Olo's own timeout
    failed = ap.wait_until(lambda: r.op(CP, op).get("status") == "failed", LIMIT_S * 4, 1)
    elapsed = round(time.monotonic() - t0, 1)
    before = sorted(o["id"] for o in r.obs(CP))
    r.stub.release("consolidation")
    time.sleep(12)
    after = sorted(o["id"] for o in r.obs(CP))
    settled = r.stage(CP)
    r.check("9a a stalled consolidation is ended failed by the server's own limit, Olo reports it"
            " overdue and cancels nothing, and nothing is written after the failure",
            bool(held) and overdue.get("operations_overdue") == 1 and no_cancel_sent(r, [op])
            and bool(failed) and before == after and r.op(CP, op).get("status") == "failed"
            and r.olo_status(op) == "failed",
            limit_s=LIMIT_S, seconds_to_failed=elapsed, olo_overdue_run=overdue,
            server_status=r.op(CP, op).get("status"),
            server_error=(r.op(CP, op).get("error_message") or "")[:300],
            observations_before_release=len(before), observations_after_release=len(after),
            olo_status=r.olo_status(op), next_run=settled)


def item9_refresh(r: DRun) -> None:
    keep = pitem("fact:x2d:open", "We open at nine.", bank=BIZ)
    gone = pitem("fact:x2d:park", "Parking is behind the shop.", bank=BIZ)
    r.items[BIZ] = [keep, gone]
    r.until_confirmed(BIZ, "fact:x2d:open", "fact:x2d:park", timeout=240)
    r.settle(BIZ)
    r.items[BIZ] = [keep]                                  # retired: cleared, a refresh owed
    r.stub.hold("reflect_final", 2)
    asked = r.stage(BIZ)
    held = ap.wait_until(lambda: r.stub.held("reflect_final") >= 1, 90)
    ops = [x[0] for x in r.conn.execute(
        "SELECT operation_id FROM hindsight_operations WHERE bank_id=? AND kind='mental_model'"
        " AND status='submitted' AND operation_id NOT LIKE 'intent:%'", (BIZ,))]
    t0 = time.monotonic()
    overdue = r.stage(BIZ, timeout=0)
    failed = ap.wait_until(lambda: all(r.op(BIZ, o).get("status") == "failed" for o in ops),
                           LIMIT_S * 4, 1)
    elapsed = round(time.monotonic() - t0, 1)
    models = {m: r.client.get_mental_model(m, bank_id=BIZ) or {}
              for m in ("olo-business-operations", "olo-owner-responses")}
    r.stub.release("reflect_final")
    time.sleep(12)
    unchanged = all((r.client.get_mental_model(m, bank_id=BIZ) or {}).get("last_refreshed_at")
                    == v.get("last_refreshed_at") for m, v in models.items())
    nxt = r.stage(BIZ)
    settled = ap.wait_until(lambda: r.stage(BIZ) is not None and r.conn.execute(
        "SELECT COUNT(*) FROM hindsight_refresh_due WHERE bank_id=?", (BIZ,)).fetchone()[0] == 0,
        180, 3)
    r.check("9b a stalled refresh is ended failed by the server's own limit, Olo reports it overdue"
            " and cancels nothing, nothing is written after the failure, and Olo then requests the"
            " owed refresh again without a restart",
            bool(held) and bool(ops) and overdue.get("operations_overdue", 0) >= 1
            and no_cancel_sent(r, ops) and bool(failed) and unchanged and bool(settled),
            limit_s=LIMIT_S, seconds_to_failed=elapsed, request_run=asked, olo_ops=ops,
            olo_overdue_run=overdue,
            server={o: (r.op(BIZ, o).get("status"),
                        (r.op(BIZ, o).get("error_message") or "")[:200]) for o in ops},
            models_unchanged_after_release=unchanged, next_run=nxt, refresh_settled=bool(settled))


# ── Items 1 and 3: finding D without concurrency; the recall window ───────────

def _shape(r: DRun, bank: str, wording: str, other_docs: list[str]) -> list[dict]:
    """Observations carrying *wording* that cite a fact of another document (*other_docs*):
    what survives the deletion of the document they were worded from, citing only a current
    document (F1)."""
    others = set().union(*(r.facts(bank, d) for d in other_docs))
    return [o for o in r.with_text(bank, wording) if set(o["sources"] or []) & others]


def _precondition(r: DRun, name: str, shape: list[dict], observations: list[dict]) -> None:
    r.results.append({"check": name, "verdict": "DEMONSTRATED" if shape else "NOT_DEMONSTRATED",
                      "observed": {"shape": shape, "observations": observations}})
    print(f"[{r.results[-1]['verdict']}] {name}", flush=True)


def item1_counterparty(r: DRun) -> None:
    a = pitem("sig:x2d:a", "Order A ships on 10 April.")
    b = pitem("sig:x2d:b", "Order A is paid by card.")
    c = pitem("sig:x2d:c", "Carol orders every week.", "cid_c")
    r.items[CP] = [b, c]                       # B consolidated first, then A recalls its
    r.until_confirmed(CP, "sig:x2d:b", "sig:x2d:c")   # observation into its own call
    r.settle(CP)
    r.items[CP] = [a, b, c]
    r.until_confirmed(CP, "sig:x2d:a")
    r.settle(CP)
    shape = _shape(r, CP, "paid by card", ["sig:x2d:a"])
    _precondition(r, "1a-pre an observation worded from sig:x2d:b also cites sig:x2d:a's fact,"
                  " so it would outlive sig:x2d:b's deletion citing only a current document",
                  shape, [{"text": o.get("text"), "sources": o.get("source_memory_ids")}
                          for o in r.obs(CP, "ent:cid_a")])
    carol = sorted(o["id"] for o in r.obs(CP, "ent:cid_c"))
    learned_before = r.learned(CP, "ent:cid_a")
    r.items[CP] = [a, pitem("sig:x2d:b", "Order A is paid in cash."), c]
    window = {"cid_a": r.learned(CP, "ent:cid_a"), "cid_c": r.learned(CP, "ent:cid_c"),
              "direct_facts_admitted": sorted(set(confirmed_renderings(r.conn, CP))
                                              & {"sig:x2d:a", "sig:x2d:c"})}
    mark = len(r.sent)
    first = r.stage(CP)
    done = r.settle(CP)
    clears = r.calls("clear_memory_observations", mark)
    r.check("3 recall window: once olo.db changes, before any projection, the counterparty's"
            " learned memory is withheld; another counterparty's and the unchanged direct facts"
            " are not",
            learned_before and window["cid_a"] is False and window["cid_c"] is True
            and window["direct_facts_admitted"] == ["sig:x2d:a", "sig:x2d:c"], **window)
    r.check("1a counterparty replacement, no concurrency: the scope's observations are cleared"
            " per memory, confirmed empty and rebuilt; nothing worded from the old document"
            " remains; the other counterparty's observations stay",
            first.get("replaced") == 1 and not r.with_text(CP, "paid by card")
            and bool(clears) and not r.calls("clear_observations", mark) and done["quiet"]
            and sorted(o["id"] for o in r.obs(CP, "ent:cid_c")) == carol
            and r.learned(CP, "ent:cid_a"),
            precondition_shape=shape, first_run=first, per_memory_clears=len(clears),
            bank_wide_clears=len(r.calls("clear_observations", mark)),
            other_counterparty_unchanged=sorted(o["id"] for o in r.obs(CP, "ent:cid_c")) == carol,
            remaining_with_old_wording=r.with_text(CP, "paid by card"), settle=done)
    # Retirement: the document leaves olo.db (its signal is gone) and is deleted.
    d = pitem("sig:x2d:d", "Order A is gift wrapped.")
    r.items[CP] = [i for i in r.items[CP] if i["document_id"] != "sig:x2d:a"] + [d]
    r.until_confirmed(CP, "sig:x2d:d")
    r.settle(CP)
    r.items[CP] = r.items[CP] + [a]
    r.until_confirmed(CP, "sig:x2d:a")
    r.settle(CP)
    shape = _shape(r, CP, "gift wrapped", ["sig:x2d:a"])
    _precondition(r, "1b-pre an observation worded from sig:x2d:d also cites sig:x2d:a's fact",
                  shape, [{"text": o.get("text"), "sources": o.get("source_memory_ids")}
                          for o in r.obs(CP, "ent:cid_a")])
    r.items[CP] = [i for i in r.items[CP] if i["document_id"] != "sig:x2d:d"]
    retired = r.stage(CP)
    done = r.settle(CP)
    r.check("1b counterparty retirement, no concurrency: the wording of the retired document is"
            " cleared with its scope",
            retired.get("retired") == 1 and not r.with_text(CP, "gift wrapped") and done["quiet"],
            precondition_shape=shape, run=retired, settle=done,
            remaining=r.with_text(CP, "gift wrapped"))


def _business_change(r: DRun, change: str, before: dict, after: list[dict], wording: str) -> None:
    keep = pitem(f"fact:x2d:keep-{change}", f"We open at nine ({change}).", bank=BIZ)
    base = [i for i in r.items[BIZ] if not i["document_id"].startswith("fact:x2d:keep-")]
    r.items[BIZ] = base + [before]
    r.until_confirmed(BIZ, before["document_id"], timeout=240)
    r.settle(BIZ)
    r.items[BIZ] = base + [before, keep]
    r.until_confirmed(BIZ, keep["document_id"], timeout=240)
    r.settle(BIZ)
    shape = _shape(r, BIZ, wording, [keep["document_id"]])
    _precondition(r, f"1c-pre ({change}) an observation worded from {before['document_id']} also"
                  f" cites {keep['document_id']}'s fact", shape,
                  [{"text": o.get("text"), "sources": o.get("source_memory_ids")}
                   for o in r.obs(BIZ)])
    r.items[BIZ] = base + [keep] + after
    withheld = not r.learned(BIZ, "*")
    mark = len(r.sent)
    run = r.stage(BIZ)
    done = r.settle(BIZ)
    r.check(f"1c business {change}, no concurrency: the bank's learned memory is withheld at once"
            " and cleared bank-wide; nothing worded from the old document remains",
            withheld and bool(r.calls("clear_observations", mark))
            and not r.with_text(BIZ, wording) and done["quiet"],
            precondition_shape=shape, withheld_before_run=withheld,
            run=run, bank_wide_clears=len(r.calls("clear_observations", mark)),
            remaining=r.with_text(BIZ, wording), settle=done)
    r.items[BIZ] = base + [keep] + after


def item1_business(r: DRun) -> None:
    hats = pitem("fact:x2d:hats", "Hats are half price on Fridays.", bank=BIZ)
    _business_change(r, "replacement", hats,
                     [pitem("fact:x2d:hats", "Hats are full price.", bank=BIZ)], "half price")
    scarves = pitem("fact:x2d:scarf", "Scarves come in red only.", bank=BIZ)
    _business_change(r, "retirement", scarves, [], "red only")


# ── Item 2: the deletion proceeds while a consolidation is held ───────────────

def item2(r: DRun) -> None:
    a = pitem("sig:x2d:e1", "Order E ships on 3 May.", "cid_e")
    b = pitem("sig:x2d:e2", "Order E is paid by cheque.", "cid_e")
    r.items[CP] = [a, b]
    r.stub.merge(True)
    r.stub.hold("consolidation", 1)
    r.until_confirmed(CP, "sig:x2d:e1", "sig:x2d:e2")

    def consolidating() -> bool:
        if r.stub.held("consolidation") == 1:
            return True
        r.stage(CP)
        return False
    held = ap.wait_until(consolidating, 90, 2)
    r.items[CP] = [a, pitem("sig:x2d:e2", "Order E is paid by transfer.", "cid_e")]
    replaced = r.stage(CP)
    deleted_at_once = not r.facts(CP, "sig:x2d:e2") or replaced.get("replaced") == 1
    waiting = r.stage(CP)
    gated = [r.learned(CP, "ent:cid_e")]
    r.stub.release("consolidation")
    r.stub.merge(False)
    ap.wait_until(lambda: not r.server_running(CP), 90, 2)
    gated.append(r.learned(CP, "ent:cid_e"))
    written = r.with_text(CP, "cheque")
    done = r.settle(CP)
    r.check("2 a deletion proceeds while a consolidation is held; learned memory of the scope is"
            " withheld until the consolidation settles, then cleared; the old wording is never"
            " admitted and is gone",
            bool(held) and deleted_at_once and waiting.get("invalidation_waiting") == 1
            and gated == [False, False] and not r.with_text(CP, "cheque") and done["quiet"],
            consolidation_held=bool(held), replacement_run=replaced, next_run=waiting,
            learned_admitted_while_owed=gated, old_wording_written_after_release=written,
            remaining=r.with_text(CP, "cheque"), settle=done)


# ── Item 4: a successor consolidation Olo is never told of ────────────────────

def item4(r: DRun) -> None:
    docs = [pitem(f"sig:x2d:s{n}", f"Order S{n} ships on {n + 1} June.", "cid_s")
            for n in range(ROUND + 2)]
    r.items[CP] = docs
    r.stub.hold("consolidation", 100)                      # every call, released one by one
    r.until_confirmed(CP, *[d["document_id"] for d in docs])

    def consolidating() -> bool:
        if r.stub.held("consolidation") >= 1:
            return True
        r.stage(CP)
        return False
    first_held = ap.wait_until(consolidating, 90, 2)
    olo_op = r.olo_ops(CP, "consolidation")[-1]
    r.items[CP] = [pitem("sig:x2d:s0", "Order S0 ships on 9 June.", "cid_s")] + docs[1:]
    owing = r.stage(CP)                                    # deleted at once: the scope is owed

    def olo_round_done() -> bool:
        if r.op(CP, olo_op).get("status") == "completed":
            return True
        r.stub.release("consolidation", "oldest")          # progress: one call at a time
        return False
    olo_done = ap.wait_until(olo_round_done, 90, 1)
    successor = ap.wait_until(lambda: [o for o in r.server_running(CP) if o != olo_op], 30, 1)
    waiting = r.stage(CP)
    olo_unsettled = unsettled_operations(r.conn, CP, ("consolidation", "server"))
    owed_while_listed = r.owed(CP)
    mark = len(r.sent)
    r.stub.release("consolidation")                        # and drop the remaining holds
    done = r.settle(CP)
    r.check("4 with a round limit, the clear waits for the successor consolidation the server"
            " queued itself: Olo's own is completed and nothing of Olo's is unsettled, yet the"
            " scope is not cleared until the server lists no consolidation",
            bool(first_held) and owing.get("replaced") == 1 and bool(olo_done)
            and bool(successor) and not olo_unsettled
            and waiting.get("invalidation_waiting") == 1 and owed_while_listed == ["ent:cid_s"]
            and bool(r.calls("list_memories", mark)) and done["quiet"],
            round_limit=ROUND, olo_consolidation=olo_op,
            olo_status_on_server=r.op(CP, olo_op).get("status"),
            successor_listed=successor or [], olo_unsettled=olo_unsettled, replacement_run=owing,
            waiting_run=waiting, owed_while_listed=owed_while_listed, settle=done)


# ── Item 5: interruption at each step, a failed clear, an Olo restart ─────────

def item5(r: DRun, work: Path) -> None:
    a = pitem("sig:x2d:i1", "Order I ships on 1 July.", "cid_i")
    b = pitem("sig:x2d:i2", "Order I is collected.", "cid_i")
    r.items[CP] = [a, b]
    r.until_confirmed(CP, "sig:x2d:i1", "sig:x2d:i2")
    r.settle(CP)
    # A crash after the debt is recorded and before the deletion is sent.
    r.items[CP] = [a, pitem("sig:x2d:i2", "Order I is delivered.", "cid_i")]
    r.fail["delete_document"] = RuntimeError("power cut")
    try:
        r.stage(CP)
        crashed = False
    except RuntimeError:
        crashed = True
    r.conn.close()
    r.conn = connect(work / "olo.db")                      # Olo restarts
    owed_after_crash = r.owed(CP)
    still_held = r.held(CP, "sig:x2d:i2")
    # A clear the server refuses.
    consolidations = len(r.server_ops(CP, "consolidation"))
    r.fail["list_memories"] = HindsightAPIError("unavailable", status_code=503)  # the clear's read
    failed = r.stage(CP)
    held_back = len(r.server_ops(CP, "consolidation")) == consolidations
    r.conn.close()
    r.conn = connect(work / "olo.db")                      # and again
    done = r.settle(CP)
    r.check("5 interruption: a crash after the debt is recorded leaves it owed and the document"
            " on the server; a failed clear leaves it owed and holds consolidation; both survive"
            " Olo restarts and the next runs complete",
            crashed and owed_after_crash == ["ent:cid_i"] and still_held
            and failed.get("invalidation_failed") == 1 and held_back and r.owed(CP) == []
            and done["quiet"],
            crashed=crashed, owed_after_crash=owed_after_crash,
            document_still_on_server_after_crash=still_held, failed_clear_run=failed,
            no_consolidation_while_owed=held_back,
            settle=done)


# ── Item 6: rebuilding after a retirement with the attempt limit reached ──────

def item6(r: DRun) -> None:
    a = pitem("sig:x2d:r1", "Order R ships on 2 August.", "cid_r")
    b = pitem("sig:x2d:r2", "Order R is fragile.", "cid_r")
    r.items[CP] = [a, b]
    r.until_confirmed(CP, "sig:x2d:r1", "sig:x2d:r2")
    r.settle(CP, max_consolidation_attempts=1)
    before = len(r.olo_ops(CP, "consolidation"))
    r.items[CP] = [a]                                      # retired; no new prose
    done = r.settle(CP, max_consolidation_attempts=1)
    rebuilt = len(r.olo_ops(CP, "consolidation")) > before
    r.check("6 after a retirement with no new prose and the attempt limit reached, the clear"
            " resets the attempts and the scope is consolidated again",
            rebuilt and done["quiet"] and bool(r.obs(CP, "ent:cid_r")),
            consolidations_before=before, consolidations_after=len(r.olo_ops(CP, "consolidation")),
            observations_rebuilt=len(r.obs(CP, "ent:cid_r")), settle=done)


# ── Item 7: the business refresh order ────────────────────────────────────────

def item7(r: DRun) -> None:
    keep = pitem("fact:x2d:open", "We open at nine.", bank=BIZ)
    f1 = pitem("fact:x2d:wifi", "Guests may use the wifi.", bank=BIZ)
    f2 = pitem("fact:x2d:dogs", "Dogs are welcome.", bank=BIZ)
    r.items[BIZ] = [keep, f1, f2]
    r.until_confirmed(BIZ, "fact:x2d:wifi", "fact:x2d:dogs", timeout=240)
    r.settle(BIZ)
    r.stub.hold("reflect_final", 2)
    r.items[BIZ] = [keep, f2]                               # first clear: refresh R1 requested
    r.stage(BIZ)
    held = ap.wait_until(lambda: r.stub.held("reflect_final") >= 1, 60)
    r1 = [c["at"] for c in r.calls("refresh_mental_model")][-2:]
    r.items[BIZ] = [keep]                                   # second clear while R1 is held
    second = ap.wait_until(lambda: "invalidation_cleared" in r.stage(BIZ), HOLD_S, 2)
    cleared_at = r.conn.execute("SELECT MAX(discharged_at) FROM hindsight_invalidation_due WHERE"
                                " bank_id=?", (BIZ,)).fetchone()[0]
    asked_while_held = len(r.calls("refresh_mental_model"))
    r.stub.release("reflect_final")
    done = r.settle(BIZ)
    after = [c["at"] for c in r.calls("refresh_mental_model")]
    r.check("7 a refresh held over earlier content finishes before Olo's post-clear refresh,"
            " which is requested after the last clear and settles the debt",
            bool(held) and bool(second) and asked_while_held == len(after) - 2
            and min(ts(x) for x in after[-2:]) > ts(cleared_at) and done["quiet"],
            first_refresh_requests=r1, second_clear_at=cleared_at,
            requests_while_held=asked_while_held, all_requests=after, settle=done)


# ── Item 8: a budget stop cancels nothing ─────────────────────────────────────

def item8(r: DRun) -> None:
    keep = pitem("fact:x2d:open", "We open at nine.", bank=BIZ)
    cups = pitem("fact:x2d:cups", "Bring your own cup.", bank=BIZ)
    r.items[BIZ] = [keep, cups]
    r.until_confirmed(BIZ, "fact:x2d:cups", timeout=240)
    r.settle(BIZ)
    events = r.conn.execute("SELECT COUNT(*) FROM hindsight_service_events").fetchone()[0]
    r.stub.hold("reflect_final", 2)
    r.stub.hold("consolidation", 1)
    r.items[BIZ] = [keep]                                   # cleared: refresh and rebuild
    r.stage(BIZ)
    both = ap.wait_until(lambda: r.stub.held("reflect_final") >= 1
                         and r.stub.held("consolidation") == 1, HOLD_S, 1)
    running = [x[0] for x in r.conn.execute(
        "SELECT operation_id FROM hindsight_operations WHERE bank_id=? AND status='submitted'"
        " AND kind IN ('consolidation','mental_model')", (BIZ,))]
    r.guard.exceeded = True
    r.items[BIZ] = [keep, pitem("fact:x2d:new", "We sell gift cards.", bank=BIZ)]
    mark, cancels = len(r.sent), len(r.cancels)
    stopped = r.stage(BIZ, timeout=0)
    r.stub.release("reflect_final")
    r.stub.release("consolidation")
    finished = ap.wait_until(lambda: all(r.op(BIZ, o).get("status") == "completed"
                                         for o in running), 90, 1)
    after = r.stage(BIZ)
    r.guard.exceeded = False
    r.conn.execute("DELETE FROM hindsight_usage_hours WHERE hour LIKE '2999-%'")
    r.conn.commit()
    r.check("8 a budget stop with a consolidation and a refresh running cancels nothing and"
            " submits nothing; both finish and settle without a restart",
            bool(both) and stopped.get("budget_exceeded") == 1 and len(r.cancels) == cancels
            and not r.calls("trigger_consolidation", mark)
            and not r.calls("refresh_mental_model", mark) and not r.ops_of(BIZ, "fact:x2d:new")
            and bool(finished) and all(r.olo_status(o) == "completed" for o in running)
            and r.conn.execute("SELECT COUNT(*) FROM hindsight_service_events").fetchone()[0]
            == events,
            held=bool(both), running=running, stop_run=stopped,
            cancels_sent=r.cancels[cancels:], after=after,
            olo_status={o: r.olo_status(o) for o in running},
            supervisor_events_during=r.conn.execute(
                "SELECT COUNT(*) FROM hindsight_service_events").fetchone()[0] - events)
    r.items[BIZ] = [keep]
    r.settle(BIZ)


# ── Item 11: unlinked prose is never consolidated; every request is scoped ────

def item11(r: DRun) -> None:
    u = pitem("sig:x2d:u1", "Someone asked about opening hours.", linked=False)
    r.items[CP] = r.items[CP] + [u]
    r.until_confirmed(CP, "sig:x2d:u1")
    r.settle(CP)
    facts = r.facts(CP, "sig:x2d:u1")
    done = {str(m["id"]) for m in r.client.list_memories(
        consolidation_state="done", limit=1000, bank_id=CP).get("items") or []}
    cited = {str(s) for o in r.obs(CP) for s in o.get("source_memory_ids") or []}
    scopes = [c["kwargs"].get("observation_scopes") for c in r.calls("trigger_consolidation")]
    r.check("11 unlinked prose is retained but never consolidated, and every consolidation Olo"
            " requested was scoped",
            bool(facts) and not facts & done and not facts & cited and bool(scopes)
            and all(s in ("[['olo:prose']]", "[['olo:business']]") for s in scopes),
            unlinked_facts=len(facts), consolidated=sorted(facts & done),
            cited_by_observations=sorted(facts & cited), olo_requests=len(scopes),
            scopes=sorted(set(map(str, scopes))))


# ── Item 10: start-up refused; the one-time upgrade clear ─────────────────────

def item10_supervisor(r: DRun, server: ap.Server, good_env: str) -> None:
    from olo.hindsight_service import HindsightMisconfigured, start, supervise_once
    env_file = server.spec.home / ".env"
    spawned: list[int] = []

    def counting(spec):
        spawned.append(1)
        return server.spawn(spec)
    env_file.write_text(good_env + "HINDSIGHT_API_WORKERS=2\n", encoding="utf-8")
    old = server.pid()
    os.kill(old, signal.SIGKILL)  # windows-footgun: ok — WSL only; the server crashes
    ap.wait_until(lambda: not psutil.pid_exists(old) or
                  psutil.Process(old).status() == psutil.STATUS_ZOMBIE, 30)
    passes = [supervise_once(r.conn, server.spec, ap.now_dt(), check=server.check,
                             spawn=counting) for _ in range(2)]
    seen: dict[str, str] = {}
    for bad in ("HINDSIGHT_API_WORKERS=2", "HINDSIGHT_API_OPERATION_RETENTION_DAYS=3",
                "HINDSIGHT_API_CONSOLIDATION_WALL_TIMEOUT=0", "HINDSIGHT_API_REFLECT_WALL_TIMEOUT=0"):
        env_file.write_text(good_env + bad + "\n", encoding="utf-8")
        try:
            start(r.conn, server.spec, format_utc(ap.now_dt()), spawn=counting)
            seen[bad] = "started"
        except HindsightMisconfigured as exc:
            seen[bad] = f"refused: {exc}"[:200]
    env_file.write_text(good_env, encoding="utf-8")
    restored = supervise_once(r.conn, server.spec, ap.now_dt(), check=server.check,
                              spawn=server.spawn)
    ap.wait_until(server.healthy, 240, 1.0)
    server.pass_()
    r.check("10a Olo's supervisor neither restarts nor starts Hindsight under any setting Olo"
            " cannot rely on, never spawning it, and restarts it once the configuration is"
            " restored",
            passes == ["misconfigured", "misconfigured"] and not spawned
            and all(v.startswith("refused") for v in seen.values())
            and restored == "restarting" and server.healthy(),
            supervisor_passes_after_crash=passes, starts=seen, spawned_while_misconfigured=len(spawned),
            pass_once_restored=restored, healthy=server.healthy())


def item10_upgrade(r: DRun, work: Path) -> None:
    before = {b: len(r.obs(b)) for b in (CP, BIZ)}
    r.conn.close()
    c = sqlite3.connect(work / "olo.db")
    c.executescript("DROP TABLE hindsight_invalidation_due;"
                    " ALTER TABLE hindsight_projection DROP COLUMN retained_scope;")
    c.commit()
    c.close()
    r.conn = connect(work / "olo.db")
    from olo.hindsight_derived import learned_current as gate
    withheld = not gate(r.conn, CP, "ent:cid_c", r.current(CP))  # before migration
    migrate(r.conn)
    owed = {b: r.owed(b) for b in (CP, BIZ)}
    mark = len(r.sent)
    done = {b: r.settle(b) for b in (CP, BIZ)}
    wide = sorted({c["kwargs"].get("bank_id") for c in r.calls("clear_observations", mark)})
    r.check("10b the upgrade owes one full clear of each bank, withheld before the migration even"
            " runs; each bank is cleared bank-wide and rebuilt",
            withheld and owed == {CP: ["*"], BIZ: ["*"]} and wide == sorted([CP, BIZ])
            and all(d["quiet"] for d in done.values()),
            observations_before=before, withheld_before_migration=withheld, owed=owed,
            bank_wide_clears=wide, observations_after={b: len(r.obs(b)) for b in (CP, BIZ)},
            settle=done)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--base-url", default="http://[::1]:18931")
    p.add_argument("--key-file", required=True)
    p.add_argument("--stub-url", default="http://[::1]:18933")
    p.add_argument("--stack-work", default="/var/tmp/olo-x1-probe")
    p.add_argument("--hs-venv", default="/root/olo_m3_hindsight_venv")
    p.add_argument("--work-dir", required=True)
    p.add_argument("--candidate", required=True)
    p.add_argument("--json-out", required=True)
    a = p.parse_args()
    stack = Path(a.stack_work)
    stack_pid = int((stack / "server.pid").read_text(encoding="utf-8-sig"))
    env = ap.capture_stack_env(stack_pid, a.stub_url)
    os.killpg(stack_pid, signal.SIGTERM)  # windows-footgun: ok — WSL only; the stack's server
    ap.wait_until(lambda: not psutil.pid_exists(stack_pid), 60)
    r = DRun(a)
    port = urllib.parse.urlsplit(a.base_url).port or 18931
    server = ap.Server(r, r.work, Path(a.hs_venv), port, env, stack / "server.pid")
    good_env = (f"HINDSIGHT_API_CONSOLIDATION_WALL_TIMEOUT={LIMIT_S}\n"
                f"HINDSIGHT_API_REFLECT_WALL_TIMEOUT={LIMIT_S}\n"
                f"HINDSIGHT_API_CONSOLIDATION_MAX_MEMORIES_PER_ROUND={ROUND}\n")
    (server.spec.home / ".env").write_text(good_env, encoding="utf-8")
    server.start()
    out: dict[str, Any] = {"candidate": a.candidate, "started_at": format_utc(ap.now_dt()),
                           "server_limits": {"wall_timeout_s": LIMIT_S, "round": ROUND}}
    try:
        item9_consolidation(r)
        item9_refresh(r)
        item1_counterparty(r)
        item1_business(r)
        item2(r)
        item4(r)
        item5(r, r.work)
        item6(r)
        item7(r)
        item8(r)
        item11(r)
        item10_supervisor(r, server, good_env)
        item10_upgrade(r, r.work)
    finally:
        from olo.hindsight_service import stop
        stop(r.conn, format_utc(ap.now_dt()))
        out.update(results=r.results, cancellations=r.cancels,
                   olo_calls={k: sum(1 for c in r.sent if c["call"] == k)
                              for k in {c["call"] for c in r.sent}},
                   supervisor_events=[dict(zip(("at", "event", "detail"), x)) for x in
                                      r.conn.execute("SELECT at, event, detail FROM"
                                                     " hindsight_service_events ORDER BY id")],
                   stub_calls={k: sum(1 for c in r.stub.calls() if c["kind"] == k)
                               for k in ("extraction", "consolidation", "reflect",
                                         "reflect_final")},
                   finished_at=format_utc(ap.now_dt()))
        Path(a.json_out).write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    fails = [x for x in r.results if x["verdict"] == "FAIL"]
    print(f"[probe] {len(r.results) - len(fails)}/{len(r.results)} checks without FAIL;"
          f" results in {a.json_out}", flush=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
