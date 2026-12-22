#!/usr/bin/env python3
"""X2 Stage 1 asynchronous-operation safety against a real, disposable Hindsight 1.2.1, with the
delayed loopback stub model (scripts/olo/x2/hindsight_delay_stub.py): Fable's seven targeted
scenarios, delayed mental-model and consolidation operations, and Fable's three server
assumptions (docs/olo/x2/HINDSIGHT_ASYNC_REAL.md).  Since X2 Stage 1's derived-memory ruling,
checks C1, C2, M2 and M3 expect what ruling A2 specifies -- an overdue consolidation or refresh is
reported, never cancelled, and settles without a restart -- and D2 that Olo clears what D shows
(scripts/olo/x2/hindsight_derived_probe.py covers the ruling's own items).

Driven through Olo's own paths — the projection stage (``run_projection_stage``), its outbox and
operation records, health (``olo.health.assess``), and Olo's supervisor (``olo.hindsight_service``:
``start``, ``supervise_once``) running the real ``hindsight-api`` — against the X1 stack's
disposable PostgreSQL database (scripts/olo/x1/hindsight_probe_stack.sh up --stub-llm).  The
stack's own server is replaced, with the same environment, by one Olo's supervisor starts and
restarts, so restarts leave the supervisor's real evidence.  Three banks: ``x2acp`` (Olo's
counterparty bank), ``x2abiz`` (Olo's business bank), ``x2araw`` (direct server calls only).

Documents are synthetic one-line texts and the model is the stub: no spend, no personal data,
nothing leaves the loopback.  Each check records what was observed; a check reports PASS or FAIL,
and an assumption ESTABLISHED, REFUTED or NOT ESTABLISHED, never a pass by default.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import time
import types
import urllib.parse
import urllib.request
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import psutil

from hermes_cli.process_identity import worker_birth
from olo import projection
from olo.hindsight import lifecycle
from olo.hindsight.client import (HindsightAPIError, HindsightClient, HindsightConfig,
                                  HindsightUnavailable, _request)
from olo.hindsight_replace import confirmed_renderings
from olo.hindsight_service import (IDENTIFIED, OTHER, ServiceSpec, answering, probe, start, stop,
                                   supervise_once)
from olo.memory.mental_models import MENTAL_MODELS
from olo.projection import PROSE_STRATEGY, ProjectionConfig, ProjectionLimits, run_projection_stage
from olo.signals import format_utc
from olo.store import connect, migrate

CP, BIZ, RAW = "x2acp", "x2abiz", "x2araw"
SOURCE = "x2async"
#: How far the clock steps back in check 6d: longer than the stub takes to refresh both models.
CLOCK_STEP = timedelta(seconds=30)


def now_dt() -> datetime:
    return datetime.now(UTC)


def ahead() -> datetime:
    """A clock CLOCK_STEP ahead of the one every other run reads.  A run that must be past Olo's
    timeout reads it too: with a timeout of 0 it follows the request by less than a second, and
    WSL's clock steps back about 0.7 to 1.2 s every half minute, which put it before the request."""
    return now_dt() + CLOCK_STEP


def wait_until(fn: Callable[[], Any], timeout: float = 90.0, step: float = 0.5) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        got = fn()
        if got:
            return got
        if time.monotonic() >= deadline:
            return got
        time.sleep(step)


def http_json(url: str, body: Any = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="GET" if body is None else "POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read() or b"{}")


class Stub:
    """The delayed stub model's control surface."""

    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/")

    def hold(self, kind: str, count: int = 1) -> None:
        http_json(f"{self.url}/_probe/hold", {"kind": kind, "count": count})

    def release(self, kind: str, which: str = "all") -> int:
        return http_json(f"{self.url}/_probe/release", {"kind": kind, "which": which})["released"]

    def held(self, kind: str) -> int:
        return int(http_json(f"{self.url}/_probe/held").get(kind, 0))

    def merge(self, on: bool) -> None:
        http_json(f"{self.url}/_probe/merge", {"on": on})

    def calls(self) -> list[dict]:
        return http_json(f"{self.url}/_probe/calls")["calls"]


class Guard:
    """The usage guard, driven by the probe: a budget stop is a test condition here, not spend."""

    budget_usd = 8.0

    def __init__(self) -> None:
        self.exceeded = False

    def hourly_usage(self):
        from olo.hindsight.budget import TokenSnapshot
        return [("2999-01-01T00:00:00Z", TokenSnapshot(0, 10_000_000))] if self.exceeded else []

    def snapshot(self):
        from olo.hindsight.budget import TokenSnapshot
        return TokenSnapshot(0, 0)


class LossyClient:
    """The real client, except that the next retain's reply is lost (``lose``: sent, then no
    answer) or the request never arrives (``drop``)."""

    def __init__(self, real: HindsightClient) -> None:
        self.real, self.lose, self.drop = real, False, False

    def retain(self, items, *, operation_id, async_=True, bank_id=None):
        if self.drop:
            self.drop = False
            raise HindsightUnavailable("the request never arrived")
        out = self.real.retain(items, operation_id=operation_id, async_=async_, bank_id=bank_id)
        if self.lose:
            self.lose = False
            raise HindsightUnavailable("the reply was lost")
        return out

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


class Server:
    """Hindsight 1.2.1 run by Olo's supervisor, in the stack's environment, its model the
    delayed stub."""

    def __init__(self, run: Run, work: Path, venv: Path, port: int, env: dict,
                 pidfile: Path) -> None:
        self.run, self.port, self.env, self.pidfile = run, port, env, pidfile
        home = work / "server-home"
        home.mkdir(parents=True, exist_ok=True)
        self.log = work / "server.log"
        self.spec = ServiceSpec(business_id="x2async", bank_id=CP, home=home,
                                executable=venv / "bin" / "hindsight-api", port=port,
                                api_key=run.tenant, host="::1")

    def spawn(self, spec: ServiceSpec) -> tuple[int, float]:
        with open(self.log, "ab") as log:
            proc = subprocess.Popen([str(spec.executable), "--host", spec.host, "--port", str(self.port)],
                                    cwd=str(spec.home), env=self.env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.pidfile.write_text(str(proc.pid), encoding="utf-8")          # the stack's `down` stops it by this pid
        return proc.pid, worker_birth(psutil.Process(proc.pid))

    def healthy(self) -> bool:
        try:
            host = f"[{self.spec.host}]" if ":" in self.spec.host else self.spec.host
            with urllib.request.urlopen(f"http://{host}:{self.port}/health", timeout=3) as r:
                return r.status == 200
        except OSError:
            return False

    @property
    def conn(self):
        return self.run.conn                          # scenario 7 reopens it

    def pass_(self) -> str:
        return supervise_once(self.conn, self.spec, now_dt(), spawn=self.spawn)

    def start(self) -> int:
        pid = start(self.conn, self.spec, format_utc(now_dt()), spawn=self.spawn)
        wait_until(self.healthy, 240, 1.0)
        self.pass_()
        return pid

    def pid(self) -> int | None:
        row = self.conn.execute("SELECT pid FROM hindsight_service_state WHERE id=1").fetchone()
        return row[0] if row else None

    def crash_and_recover(self) -> dict:
        """The server process dies (SIGKILL); the supervisor's next pass restarts it; once it
        answers, a pass records it healthy.  Returns what was seen."""
        old = self.pid()
        os.kill(old, signal.SIGKILL)  # windows-footgun: ok — the probe runs in WSL only
        gone = wait_until(lambda: not psutil.pid_exists(old) or
                          psutil.Process(old).status() == psutil.STATUS_ZOMBIE, 30)
        status = self.pass_()
        wait_until(self.healthy, 240, 1.0)
        healthy = self.pass_()
        return {"old_pid_gone": bool(gone), "supervisor_pass": status, "after": healthy,
                "new_pid_differs": self.pid() != old}


class Run:
    def __init__(self, a) -> None:
        u = urllib.parse.urlsplit(a.base_url)
        with open(a.key_file, encoding="utf-8-sig") as fh:
            self.tenant = fh.read().strip()
        self.hcfg = HindsightConfig(host=u.hostname or "", port=u.port or 80, api_key=self.tenant,
                                    bank_id=CP, timeout_s=60.0)
        self.client = HindsightClient(self.hcfg)
        self.cancels: list[dict] = []
        self._log_cancels()
        self.lossy = LossyClient(self.client)
        self.stub = Stub(a.stub_url)
        self.work = Path(a.work_dir)
        self.work.mkdir(parents=True, exist_ok=True)
        self.conn = connect(self.work / "olo.db")
        migrate(self.conn)
        from olo.hindsight_service import migrate as migrate_service
        from olo.memory.schema import migrate as migrate_memory
        migrate_service(self.conn)
        migrate_memory(self.conn)
        self.guard = Guard()
        self.items: dict[str, list[dict]] = {CP: [], BIZ: []}
        self.results: list[dict] = []
        self.assumptions: list[dict] = []
        self.marks: dict[str, Any] = {}

    def _log_cancels(self) -> None:
        """Record every cancellation request Olo or the probe sends, with its outcome."""
        real = self.client.cancel_operation

        def logged(operation_id, bank_id=None):
            t0 = time.monotonic()
            entry = {"op": operation_id, "bank": bank_id, "at": format_utc(now_dt())}
            try:
                out = real(operation_id, bank_id=bank_id)
                entry.update(outcome="ok", seconds=round(time.monotonic() - t0, 3))
                return out
            except Exception as exc:
                entry.update(outcome=f"{type(exc).__name__}: {exc}"[:300],
                             status=getattr(exc, "status_code", None),
                             seconds=round(time.monotonic() - t0, 3))
                print(f"    cancel {operation_id} failed: {entry['outcome']}", flush=True)
                raise
            finally:
                self.cancels.append(entry)
        self.client.cancel_operation = logged

    # ── Olo's projection, over the items this probe states as olo.db's desired set ──
    def stage(self, bank: str, *, timeout: int = 60, client: Any = None,
              clock: Callable[[], datetime] = now_dt) -> dict:
        wanted = [dict(i) for i in self.items[bank]]
        projection.desired_documents = lambda *a, **k: [dict(i) for i in wanted]
        projection.desired_all = lambda *a, **k: [dict(i) for i in wanted]
        projection.business_bank = lambda *a, **k: types.SimpleNamespace(
            items=[dict(i) for i in wanted], held=[])
        cfg = ProjectionConfig(client=client or self.client, bank_id=bank, usage_guard=self.guard,
                               limits=ProjectionLimits(operation_timeout_minutes=timeout),
                               await_commitment=False,
                               role="business" if bank == BIZ else "counterparty")
        counts = run_projection_stage(self.conn, SOURCE, cfg, clock)
        return {k: v for k, v in counts.items() if v not in (0, None, {}, [])}

    def cancel_runs(self, bank: str, ops: list[str], tries: int = 5) -> dict:
        """Stage *bank* past the timeout until Olo records each of *ops* cancelled, as the
        scheduler's next runs would: a cancel request that fails is tried again next run.
        Returns the first run's counts merged with every later run's, and the attempts."""
        merged: dict = {}
        for n in range(1, tries + 1):
            for k, v in self.stage(bank, timeout=0).items():
                merged[k] = merged.get(k, 0) + v if isinstance(v, int) and not isinstance(
                    v, bool) else v
            if all(self.olo_status(op) == "cancelled" for op in ops):
                break
        merged["cancel_runs"] = n
        return merged

    def ops_of(self, bank: str, doc: str) -> list[str]:
        return [r[0] for r in self.conn.execute(
            "SELECT o.operation_id FROM hindsight_operations o JOIN hindsight_operation_docs d"
            " ON d.operation_id=o.operation_id WHERE o.bank_id=? AND d.document_id=?"
            " ORDER BY o.rowid", (bank, doc))]

    def olo_status(self, op: str) -> str | None:
        row = self.conn.execute("SELECT status FROM hindsight_operations WHERE operation_id=?",
                                (op,)).fetchone()
        return row[0] if row else None

    def outbox(self, bank: str, doc: str) -> tuple | None:
        row = self.conn.execute("SELECT status, server_basis IS NOT NULL FROM hindsight_projection"
                                " WHERE bank_id=? AND signal_id=?", (bank, doc)).fetchone()
        return tuple(row) if row else None

    # ── server reads ──
    def bp(self, bank: str, suffix: str = "") -> str:
        return f"/v1/default/banks/{urllib.parse.quote(bank, safe='')}{suffix}"

    def op(self, bank: str, op: str) -> dict:
        return self.client.get_operation_status(op, bank_id=bank) or {}

    def child_statuses(self, bank: str, op: str) -> list[str]:
        return [c.get("status") for c in self.op(bank, op).get("child_operations") or []]

    def units(self, bank: str, doc: str | None = None) -> list[dict]:
        out, offset = [], 0
        while True:
            page = _request(self.hcfg, "GET", self.bp(bank, "/memories/list"),
                            params=[("limit", "500"), ("offset", str(offset))]) or {}
            items = page.get("items") or []
            out += items
            if len(items) < 500:
                break
            offset += 500
        return [u for u in out if doc is None or u.get("document_id") == doc]

    def facts(self, bank: str, doc: str) -> set[str]:
        return {u["id"] for u in self.units(bank, doc) if u.get("fact_type") != "observation"}

    def observations(self, bank: str) -> list[dict]:
        return [u for u in self.units(bank) if u.get("fact_type") == "observation"]

    def held(self, bank: str, doc: str) -> bool:
        try:
            self.client.get_document(doc, bank_id=bank)
            return True
        except HindsightAPIError as exc:
            if exc.status_code == 404:
                return False
            raise

    def server_ops(self, bank: str, task_type: str) -> list[dict]:
        out, offset = [], 0
        while True:
            page = self.client.list_operations(limit=100, offset=offset, bank_id=bank,
                                               task_type=task_type) or {}
            items = page.get("operations") or []
            out += items
            if len(items) < 100:
                return out
            offset += 100

    def extractions(self, line: str, since: int = 0) -> int:
        return sum(1 for c in self.stub.calls()[since:]
                   if c["kind"] == "extraction" and line in c["line"])

    def olo_model_requests(self) -> int:
        """Mental-model requests Olo recorded (its own, not the server's automatic ones)."""
        return self.conn.execute("SELECT COUNT(*) FROM hindsight_operations WHERE bank_id=? AND"
                                 " kind='mental_model'", (BIZ,)).fetchone()[0]

    def until_confirmed(self, bank: str, *docs: str, timeout: float = 120) -> bool:
        """Stage *bank* until every one of *docs* is confirmed."""
        def done() -> bool:
            self.stage(bank)
            return all(self.outbox(bank, d) == ("confirmed", 1) for d in docs)
        return bool(wait_until(done, timeout, 2))

    def health(self) -> list[str]:
        from olo.health import assess
        return [f"{c.severity} {c.stage}: {c.message}" for c in assess(self.conn, now_dt())]

    # ── reporting ──
    def check(self, name: str, ok: bool, **seen) -> bool:
        self.results.append({"check": name, "verdict": "PASS" if ok else "FAIL", "observed": seen})
        print(f"[{'PASS' if ok else 'FAIL'}] {name}", flush=True)
        if not ok:
            print("    observed: " + json.dumps(seen, default=str)[:3000], flush=True)
        return ok

    def assume(self, name: str, verdict: str, **seen) -> None:
        self.assumptions.append({"assumption": name, "verdict": verdict, "observed": seen})
        print(f"[{verdict}] {name}", flush=True)


def item(doc: str, content: str, context: str, *, bank: str = CP) -> dict:
    tags = ["olo:business", "kind:owner_fact"] if bank == BIZ else ["ent:cid_x2a", "olo:prose"]
    return {"document_id": doc, "content": content, "context": context,
            "timestamp": "2026-12-15T09:00:00+00:00", "tags": tags,
            "metadata": {"kind": "probe", "render_version": "x2async"},
            "observation_scopes": [["olo:business"]] if bank == BIZ else [["ent:cid_x2a"]],
            "strategy": projection.BUSINESS_STRATEGY if bank == BIZ else PROSE_STRATEGY}


def capture_stack_env(pid: int, stub_url: str) -> dict:
    """The stack server's environment (its database and tenant key, never printed), with the
    delayed stub as its model."""
    raw = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    env = dict(e.decode().split("=", 1) for e in raw if b"=" in e)
    env["HINDSIGHT_API_LLM_BASE_URL"] = f"{stub_url.rstrip('/')}/v1"
    return env


# ── Fable's assumption 1: one supervised writer; restart evidence ─────────────

def single_writer(r: Run, server: Server) -> None:
    pid = server.pid()
    proc = psutil.Process(pid)
    listeners = sorted({c.pid for c in psutil.net_connections("tcp")
                        if c.laddr and c.laddr.port == server.port and c.status == "LISTEN"})
    env = server.env
    r.marks["single_writer"] = {
        "server_pid_is_listener": listeners == [pid], "child_processes": len(proc.children(True)),
        "threads": proc.num_threads(),
        "workers_setting": env.get("HINDSIGHT_API_WORKERS", "unset (default 1)"),
        "worker_enabled_setting": env.get("HINDSIGHT_API_WORKER_ENABLED", "unset (default on)"),
        "worker_id_setting": "set" if env.get("HINDSIGHT_API_WORKER_ID") else "unset (hostname)"}


def settled(r: Run, op: str) -> bool:
    """Whether a restart has settled the cancelled *op*, by the order of Olo's records."""
    row = r.conn.execute(f"SELECT {lifecycle.STAMP_COLUMNS} FROM hindsight_operations o WHERE"
                         " o.operation_id=?", (op,)).fetchone()
    return lifecycle.History(r.conn).settled(lifecycle.Stamp(*row))


def attribution(r: Run, server: Server) -> None:
    """A38, with the supervisor's own ``answering``: the operating system names Olo's process for
    its own answers and for no other process's, on the address the probes use and on the one Olo
    uses in service, 127.0.0.1 (there WSL sends an ordinary connection out through Windows)."""
    seen: dict[str, Any] = {}
    for host in ("::1", "127.0.0.1"):
        if server.spec.host != host:
            stop(r.conn, format_utc(now_dt()), reason=f"probe: serve on {host}")
            server.spec = replace(server.spec, host=host)
            server.start()
        pid = server.pid()
        birth = worker_birth(psutil.Process(pid))
        answers = [answering(server.spec, pid, birth) for _ in range(40)]
        seen[host] = {"identified": answers.count(IDENTIFIED), "asked": len(answers),
                      "probe": probe(server.spec).status,
                      "this process named instead": answering(
                          server.spec, os.getpid(), worker_birth(psutil.Process())),
                      "last_record": r.conn.execute(
                          "SELECT event FROM hindsight_service_events ORDER BY id DESC LIMIT 1"
                      ).fetchone()[0]}
    r.check("8 every answer of the real server is attributed to the process Olo started, and none"
            " to another, on ::1 and on 127.0.0.1",
            all(s["identified"] == s["asked"] and s["probe"] == "healthy"
                and s["this process named instead"] == OTHER
                and s["last_record"] == lifecycle.CONFIRMED for s in seen.values()),
            hosts=seen, boot_identity=bool(lifecycle.boot_identity()))


def db_backends() -> int:
    out = subprocess.run(["su", "postgres", "-c", "psql -p 5432 -At -c \"SELECT count(*) FROM"
                          " pg_stat_activity WHERE datname='olo_x1_probe'\""],
                         capture_output=True, text=True, check=True, timeout=60).stdout.strip()
    return int(out or 0)


# ── Scenarios before the restart ──────────────────────────────────────────────

def s1_cancel_mid_extraction(r: Run) -> None:
    """Fable 1: cancel a retain mid-extraction; the document appears after the acknowledgment
    and the status stays cancelled.  And the same with only the parent cancelled (the id Olo
    names): its child runs to completion."""
    doc = "x2a:s1"
    r.items[CP] = [item(doc, "Order S1 ships on 10 April.", "Email · recipient: Alyce Abel")]
    r.stub.hold("extraction", 1)
    r.stage(CP)
    op = r.ops_of(CP, doc)[-1]
    held = wait_until(lambda: r.stub.held("extraction") == 1, 60)
    r.items[CP] = []                                             # no retry beside it
    counts = r.cancel_runs(CP, [op])                             # past its timeout: cancelled
    ack = now_dt()
    parent, children = r.op(CP, op).get("status"), r.child_statuses(CP, op)
    before = len(r.facts(CP, doc))
    r.stub.release("extraction")
    wrote = wait_until(lambda: len(r.facts(CP, doc)) > 0, 60)
    time.sleep(2)
    r.marks["s1"] = {"op": op, "late_fact_ids": sorted(r.facts(CP, doc))}
    r.check("1 cancel mid-extraction: Olo cancels the retain and its child; the document appears"
            " after the acknowledgment and both stay cancelled",
            bool(held) and counts.get("cancelled") == 1 and parent == "cancelled"
            and children == ["cancelled"] and before == 0 and bool(wrote)
            and r.op(CP, op).get("status") == "cancelled"
            and r.child_statuses(CP, op) == ["cancelled"] and r.olo_status(op) == "cancelled",
            extraction_held=bool(held), olo_counts=counts, parent_after_cancel=parent,
            children_after_cancel=children, facts_before_release=before,
            facts_after_release=len(r.facts(CP, doc)), cancel_acknowledged_at=format_utc(ack),
            parent_now=r.op(CP, op).get("status"), children_now=r.child_statuses(CP, op))
    # Only the parent cancelled, directly: the child is not stopped.
    raw = str(uuid.uuid4())
    r.client.ensure_bank(RAW)
    r.stub.hold("extraction", 1)
    r.client.retain([item("raw:s1b", "Order S1B ships on 11 April.", "raw")], operation_id=raw,
                    async_=True, bank_id=RAW)
    wait_until(lambda: r.stub.held("extraction") == 1, 60)
    r.client.cancel_operation(raw, bank_id=RAW)
    r.stub.release("extraction")
    done = wait_until(lambda: r.child_statuses(RAW, raw) == ["completed"], 60)
    r.check("1b cancelling only the parent (the id Olo supplies) stops nothing: its child"
            " completes and the parent stays cancelled",
            bool(done) and r.op(RAW, raw).get("status") == "cancelled"
            and len(r.facts(RAW, "raw:s1b")) > 0,
            parent=r.op(RAW, raw).get("status"), children=r.child_statuses(RAW, raw),
            facts=len(r.facts(RAW, "raw:s1b")))


def s2_changed_rendering_waits(r: Run) -> None:
    """Fable 2: with a cancelled retain outstanding, a changed rendering is neither deleted nor
    retained; recall admits nothing of it; health reports it."""
    doc = "x2a:s1"
    ids = set(r.marks["s1"]["late_fact_ids"])
    r.items[CP] = [item(doc, "Order S1 ships on 10 April.", "Email · recipient: Alice Able")]
    n_ops = len(r.server_ops(CP, "batch_retain"))
    counts = r.stage(CP)
    health = r.health()
    r.check("2 changed rendering with a cancelled retain outstanding: not deleted, not retained,"
            " not admitted, reported",
            counts.get("replace_waiting") == 1 and r.facts(CP, doc) == ids
            and len(r.server_ops(CP, "batch_retain")) == n_ops
            and doc not in confirmed_renderings(r.conn, CP)
            and any(doc in h and "restart" in h for h in health),
            olo_counts=counts, server_fact_ids_unchanged=r.facts(CP, doc) == ids,
            retains_on_server_before=n_ops, after=len(r.server_ops(CP, "batch_retain")),
            admitted_by_recall_gate=doc in confirmed_renderings(r.conn, CP),
            health=[h for h in health if doc in h])


def s7_olo_restart(r: Run, repo: Path) -> None:
    """Fable 7: restart Olo while documents are waiting: the state survives (a new process,
    reading olo.db only)."""
    r.conn.close()
    code = ("import json,sys; from pathlib import Path; from olo.store import connect; "
            "from olo.hindsight_unsettled import unsettled_retains, open_retirements; "
            "c=connect(Path(sys.argv[1])); print(json.dumps({'waiting': sorted(unsettled_retains(c,"
            f" '{CP}')), 'open': open_retirements(c, '{BIZ}')}}))")
    out = subprocess.run([sys.executable, "-c", code, str(r.work / "olo.db")], cwd=repo,
                         capture_output=True, text=True, check=False, timeout=120,
                         env={**os.environ, "PYTHONPATH": str(repo)})
    r.conn = connect(r.work / "olo.db")
    seen = json.loads(out.stdout or "{}")
    counts = r.stage(CP)
    r.check("7 a new Olo process finds the waiting document still waiting",
            "x2a:s1" in seen.get("waiting", []) and counts.get("replace_waiting") == 1,
            new_process=seen, stderr=out.stderr[-300:], next_stage=counts)


def s3_prepare(r: Run) -> None:
    """Fable 3, before the restart: an operation Olo cancelled mid-extraction, one it did not
    cancel (both held mid-extraction), and, directly, one whose parent alone was cancelled
    (claimed by the worker)."""
    r.items[CP] = [item("x2a:s3a", "Order S3A ships on 12 April.", "Email · s3a")]
    r.stub.hold("extraction", 1)
    r.stage(CP)
    a = r.ops_of(CP, "x2a:s3a")[-1]
    wait_until(lambda: r.stub.held("extraction") == 1, 60)
    r.items[CP] = []
    r.cancel_runs(CP, [a])                                       # Olo cancels it (and its child)
    r.items[CP] = [item("x2a:s3b", "Order S3B ships on 13 April.", "Email · s3b")]
    r.stub.hold("extraction", 1)
    r.stage(CP)
    b = r.ops_of(CP, "x2a:s3b")[-1]
    wait_until(lambda: r.stub.held("extraction") == 2, 60)
    c = str(uuid.uuid4())
    r.stub.hold("extraction", 1)
    r.client.retain([item("raw:s3c", "Order S3C ships on 14 April.", "raw")], operation_id=c,
                    async_=True, bank_id=RAW)
    # Two model calls at a time (the deployed template): this one is claimed, waiting its turn.
    wait_until(lambda: r.child_statuses(RAW, c) == ["processing"], 60)
    r.client.cancel_operation(c, bank_id=RAW)
    r.marks["s3"] = {"olo_cancelled": a, "uncancelled": b, "parent_only": c,
                     "olo_status_a": r.olo_status(a), "parent_a": r.op(CP, a).get("status"),
                     "before_restart": {"a": r.child_statuses(CP, a), "b": r.child_statuses(CP, b),
                                        "c": r.child_statuses(RAW, c)}}


def s5_budget_stop(r: Run) -> None:
    """Fable 5: a budget stop with a retain in flight: it is not cancelled, it completes and
    confirms, and nothing new is submitted."""
    r.items[CP] = [item("x2a:s5", "Order S5 ships on 15 April.", "Email · s5")]
    r.stub.hold("extraction", 1)
    r.stage(CP)
    op = r.ops_of(CP, "x2a:s5")[-1]
    wait_until(lambda: r.stub.held("extraction") >= 1, 60)
    r.guard.exceeded = True
    r.items[CP].append(item("x2a:s5b", "Order S5B ships on 16 April.", "Email · s5b"))
    stopped = r.stage(CP)
    during = (r.op(CP, op).get("status"), r.child_statuses(CP, op))
    r.stub.release("extraction", "newest")
    done = wait_until(lambda: r.child_statuses(CP, op) == ["completed"], 90)
    after = r.stage(CP)
    r.guard.exceeded = False
    # The stop was the probe's own guard reporting an hour bucket far ahead, which olo.db keeps
    # (as it keeps every observed hour): removed from this disposable olo.db so later scenarios
    # are not stopped too.
    r.conn.execute("DELETE FROM hindsight_usage_hours WHERE hour LIKE '2999-%'")
    r.conn.commit()
    r.check("5 budget stop with a retain in flight: not cancelled, completes, confirms; nothing"
            " new submitted",
            stopped.get("budget_exceeded") == 1 and during[0] != "cancelled"
            and "cancelled" not in during[1] and bool(done)
            and r.outbox(CP, "x2a:s5") == ("confirmed", 1) and not r.ops_of(CP, "x2a:s5b"),
            at_stop=stopped, statuses_during_stop=during, after=after,
            s5_outbox=r.outbox(CP, "x2a:s5"), s5b_submitted=bool(r.ops_of(CP, "x2a:s5b")))


def s4_lost_reply(r: Run) -> None:
    """Fable 4: a lost reply is tracked to its terminal status; a request that never arrived is
    settled by "not found" only in a later run."""
    r.items[CP] = [item("x2a:s4a", "Order S4A ships on 17 April.", "Email · s4a")]
    r.lossy.lose = True
    first = r.stage(CP, client=r.lossy)
    op = r.ops_of(CP, "x2a:s4a")[-1]
    tracked = r.olo_status(op)
    wait_until(lambda: r.op(CP, op).get("status") == "completed", 60)
    second = r.stage(CP)
    r.check("4a lost reply: tracked as submitted, polled to completed, confirmed",
            first.get("failed") is None and tracked in ("submitted", "completed")
            and r.outbox(CP, "x2a:s4a") == ("confirmed", 1),
            first=first, olo_status_after_first=tracked, second=second,
            outbox=r.outbox(CP, "x2a:s4a"))
    r.items[CP] = [item("x2a:s4b", "Order S4B ships on 18 April.", "Email · s4b")]
    r.lossy.drop = True
    first = r.stage(CP, client=r.lossy)
    op = r.ops_of(CP, "x2a:s4b")[-1]
    same_run = r.olo_status(op)
    server = r.op(CP, op).get("status")
    later = r.stage(CP)
    r.until_confirmed(CP, "x2a:s4b")
    r.check("4b request never received: not settled in its own run; 'not found' in a later run"
            " settles it lost and it is retried",
            same_run == "submitted" and server == "not_found" and r.olo_status(op) == "lost"
            and r.outbox(CP, "x2a:s4b") == ("confirmed", 1),
            first=first, olo_status_same_run=same_run, server_status=server, later=later,
            olo_status_later=r.olo_status(op), outbox=r.outbox(CP, "x2a:s4b"))


def s6_prepare(r: Run) -> None:
    """Fable 6, before the restart: a document whose retain is cancelled mid-extraction is
    retired: deleted at once and held open; the late write lands; the next run waits."""
    doc = "fact:s6"
    r.items[CP] = [item(doc, "Parking is behind the shop.", "Owner fact · s6")]
    r.stub.hold("extraction", 1)
    r.stage(CP)
    op = r.ops_of(CP, doc)[-1]
    held = wait_until(lambda: r.stub.held("extraction") == 1, 60)
    r.items[CP] = []                                             # retracted
    counts = r.cancel_runs(CP, [op])                             # cancelled, then retired
    opened = r.conn.execute("SELECT reason FROM hindsight_pending_retirements WHERE"
                            " document_id=?", (doc,)).fetchone()
    after_cancel = {"olo": r.olo_status(op), "parent": r.op(CP, op).get("status"),
                    "children": r.child_statuses(CP, op),
                    "held_calls": [c["line"] for c in r.stub.calls() if c["held"]][-3:]}
    r.stub.release("extraction")
    landed = wait_until(lambda: len(r.facts(CP, doc)) > 0, 60)
    again = r.stage(CP)
    r.marks["s6"] = {"op": op}
    r.check("6a retirement with a cancelled retain outstanding: deleted at once and held open;"
            " the late write lands and the next run waits",
            bool(held) and counts.get("retire_waiting", 0) >= 1 and opened is not None
            and bool(landed) and again.get("retire_waiting") == 1 and r.held(CP, doc)
            and doc not in confirmed_renderings(r.conn, CP),
            extraction_held=bool(held), first=counts, open_reason=opened[0] if opened else None,
            after_cancel=after_cancel, late_write_landed=bool(landed), next_run=again,
            held_on_server=r.held(CP, doc))


def s6b_prepare(r: Run) -> None:
    """Fable 6, the business bank: a business document's retain (stored as chunks, no model call)
    waits for a worker slot — eight retains whose extraction the probe holds fill the server's
    shared slots — and is cancelled while pending, then retired: held open, its refresh owed and
    not requested."""
    keep = item("fact:s6keep", "We open at nine.", "Owner fact", bank=BIZ)
    r.items[BIZ] = [keep]
    r.until_confirmed(BIZ, "fact:s6keep", timeout=240)
    r.stub.hold("extraction", 8)
    fillers = []
    for n in range(8):
        fillers.append(str(uuid.uuid4()))
        r.client.retain([item(f"raw:slot{n}", f"Slot {n} is busy.", "raw")],
                        operation_id=fillers[-1], async_=True, bank_id=RAW)
    busy = wait_until(lambda: all(r.child_statuses(RAW, f) == ["processing"] for f in fillers), 90)
    r.items[BIZ] = [keep, item("fact:s6b", "Parking is behind the shop.", "Owner fact", bank=BIZ)]
    r.stage(BIZ)
    op = r.ops_of(BIZ, "fact:s6b")[-1]
    queued = r.child_statuses(BIZ, op)
    requests = r.olo_model_requests()
    r.items[BIZ] = [keep]                                        # retracted
    counts = r.cancel_runs(BIZ, [op])                            # cancelled, then retired
    opened = r.conn.execute("SELECT reason FROM hindsight_pending_retirements WHERE"
                            " document_id='fact:s6b'").fetchone()
    owed = r.conn.execute("SELECT reason FROM hindsight_refresh_due WHERE bank_id=?",
                          (BIZ,)).fetchone()

    def drained() -> bool:
        r.stub.release("extraction")                         # and every hold not yet used
        return all(r.child_statuses(RAW, f) == ["completed"] for f in fillers)
    wait_until(drained, 120, 1)
    again = r.stage(BIZ)
    r.marks["s6b"] = {"op": op, "requests": requests}
    r.check("6b business-bank retirement with a cancelled retain outstanding: held open, its"
            " mental-model refresh owed and not requested",
            bool(busy) and queued == ["pending"] and counts.get("retire_waiting", 0) >= 1
            and opened is not None and owed is not None and again.get("retire_waiting") == 1
            and again.get("mental_models_refresh") == "waiting"
            and r.olo_model_requests() == requests,
            shared_slots_busy=bool(busy), child_when_submitted=queued, first=counts,
            open_reason=opened[0] if opened else None, owed=owed[0] if owed else None,
            next_run=again, child_now=r.child_statuses(BIZ, op),
            olo_model_requests=r.olo_model_requests(), before=requests)


def mental_model_prepare(r: Run) -> None:
    """A refresh Olo requested is cancelled on timeout while its model call is held: it still
    writes, and Olo requests no other until a restart.  And directly: a cancelled refresh that
    finishes last overwrites a newer refresh's content."""
    mid = "x2a-model"
    r.client.create_mental_model({"id": mid, "name": "probe", "source_query": "What is stated?",
                                  "tags": ["olo:prose"], "max_tokens": 512,
                                  "trigger": {"refresh_after_consolidation": False}},
                                 bank_id=RAW)
    wait_until(lambda: (r.client.get_mental_model(mid, bank_id=RAW) or {}).get("content"), 90)
    r.stub.hold("reflect_final", 1)
    first = r.client.refresh_mental_model(mid, bank_id=RAW).get("operation_id")
    wait_until(lambda: r.stub.held("reflect_final") == 1, 90)
    r.client.cancel_operation(first, bank_id=RAW)
    r.client.retain([item("raw:mm-new", "Deliveries arrive on Tuesdays.", "raw")],
                    operation_id=str(uuid.uuid4()), async_=True, bank_id=RAW)
    wait_until(lambda: len(r.facts(RAW, "raw:mm-new")) > 0, 60)
    second = r.client.refresh_mental_model(mid, bank_id=RAW).get("operation_id")
    wait_until(lambda: r.op(RAW, second).get("status") == "completed", 90)
    newer = r.client.get_mental_model(mid, bank_id=RAW)
    r.stub.release("reflect_final")
    wait_until(lambda: r.client.get_mental_model(mid, bank_id=RAW).get("last_refreshed_at")
               != newer.get("last_refreshed_at"), 60)
    last = r.client.get_mental_model(mid, bank_id=RAW)
    r.check("M1 a cancelled refresh still writes, and finishing last it overwrites a newer"
            " refresh's content (why Olo requests no other while one is unsettled)",
            "Tuesdays" in (newer.get("content") or "")
            and "Tuesdays" not in (last.get("content") or "")
            and r.op(RAW, first).get("status") == "cancelled",
            newer_content=newer.get("content"), newer_at=newer.get("last_refreshed_at"),
            final_content=last.get("content"), final_at=last.get("last_refreshed_at"),
            cancelled_status=r.op(RAW, first).get("status"))


def consolidation_prepare(r: Run) -> None:
    """A consolidation Olo triggered runs past Olo's own timeout while its model call is held:
    Olo reports it overdue and cancels nothing (Hindsight ends a stalled one itself), and
    triggers no other while it runs; once it ends Olo records it and, with new prose pending,
    triggers the next -- no restart needed (X2 Stage 1 ruling A2; replaces the expectations of
    C1 and C2 at f3ad8e925b)."""
    r.stub.hold("consolidation", 1)                         # the next consolidation is held
    r.items[CP] = [item("x2a:c1", "The customer prefers morning calls.", "Email · c1")]
    r.until_confirmed(CP, "x2a:c1")
    counts = r.stage(CP)
    held = wait_until(lambda: r.stub.held("consolidation") == 1, 90)
    ops = [x[0] for x in r.conn.execute("SELECT operation_id FROM hindsight_operations WHERE"
                                        " bank_id=? AND kind='consolidation' ORDER BY rowid",
                                        (CP,))]
    cancels = len(r.cancels)
    overdue = r.stage(CP, timeout=0, clock=ahead)
    n = len(r.server_ops(CP, "consolidation"))
    obs_before = len(r.observations(CP))
    r.stub.release("consolidation")
    wrote = wait_until(lambda: len(r.observations(CP)) > obs_before, 60)
    r.check("C1 a consolidation past Olo's timeout is reported overdue, never cancelled, and Olo"
            " triggers no other while it runs",
            bool(held) and overdue.get("operations_overdue") == 1 and len(r.cancels) == cancels
            and overdue.get("consolidation_in_flight") == 1
            and len(r.server_ops(CP, "consolidation")) == n,
            trigger_run=counts, olo_consolidations=ops, overdue_run=overdue,
            cancel_requests=r.cancels[cancels:], observations_written=bool(wrote))
    wait_until(lambda: r.op(CP, ops[-1]).get("status") == "completed", 60)
    r.items[CP].append(item("x2a:c2", "The customer pays by card.", "Email · c2"))
    r.until_confirmed(CP, "x2a:c2")                         # new prose memories pending
    wait_until(lambda: r.stage(CP) is not None and len(r.server_ops(CP, "consolidation")) > n,
               60, 2)
    r.check("C2 once it ends Olo records it completed and triggers the next consolidation, with"
            " no restart",
            r.olo_status(ops[-1]) == "completed" and len(r.server_ops(CP, "consolidation")) > n,
            olo_status=r.olo_status(ops[-1]),
            server_consolidations=len(r.server_ops(CP, "consolidation")), before=n)


def deletion_during_consolidation(r: Run) -> None:
    """Not specific to cancellation: a document Olo deletes while a consolidation's model call
    over its facts is in flight.  Hindsight re-checks the cited facts when it writes the
    observation and keeps those that survive, so text drawn from the deleted fact can remain,
    citing only surviving documents — which Olo's recall gate would admit."""
    r.items[CP] = [item("x2a:dA", "Order D ships on 10 April.", "Email · dA"),
                   item("x2a:dB", "Order D is paid.", "Email · dB")]
    r.stub.merge(True)
    r.stub.hold("consolidation", 1)
    r.until_confirmed(CP, "x2a:dA", "x2a:dB")

    def consolidating() -> bool:
        if r.stub.held("consolidation") == 1:
            return True
        r.stage(CP)
        return False
    held = wait_until(consolidating, 90, 2)
    old_a = r.facts(CP, "x2a:dA")
    r.items[CP] = [item("x2a:dA", "Order D ships on 12 April.", "Email · dA"),
                   item("x2a:dB", "Order D is paid.", "Email · dB")]
    replaced = r.stage(CP)                                    # deletes dA, retains it anew
    r.stub.release("consolidation")
    time.sleep(8)
    r.stub.merge(False)
    b_ids = r.facts(CP, "x2a:dB")
    stale = [{"text": o.get("text"), "sources": o.get("source_memory_ids")}
             for o in r.observations(CP) if "10 April" in (o.get("text") or "")
             and set(o.get("source_memory_ids") or []) <= b_ids | r.facts(CP, "x2a:dA")
             and not set(o.get("source_memory_ids") or []) & old_a]
    admitted = [s for s in stale if all(
        (u := next((x for x in r.units(CP) if x["id"] == sid), None)) is not None
        and u.get("document_id") in confirmed_renderings(r.conn, CP) for sid in s["sources"])]
    r.results.append({
        "check": "D deletion while a consolidation over its facts is in flight",
        "verdict": "DEMONSTRATED" if admitted else ("NOT_EXERCISED" if not held else
                                                     "NOT_DEMONSTRATED"),
        "observed": {"consolidation_held": bool(held), "replacement_run": replaced,
                     "observations_with_deleted_wording_citing_only_surviving_facts": stale,
                     "of_which_every_cited_document_is_confirmed": admitted}})
    print(f"[{r.results[-1]['verdict']}] D deletion during consolidation", flush=True)
    cleared = wait_until(lambda: not r.stage(CP).get("invalidation_owed") and not any(
        "Order D ships on 10 April" in (o.get("text") or "") for o in r.observations(CP)), 120, 3)
    r.check("D2 Olo then clears the scope's observations (derived invalidation): nothing worded"
            " from the deleted rendering remains",
            bool(cleared), remaining=[o.get("text") for o in r.observations(CP)
                                      if "Order D ships on 10 April" in (o.get("text") or "")])


# ── After the restart ─────────────────────────────────────────────────────────

def s3_after(r: Run, restart: dict, mark: int) -> None:
    m = r.marks["s3"]
    a, b, c = m["olo_cancelled"], m["uncancelled"], m["parent_only"]
    r.stub.release("extraction")                     # requests of the killed server: answer them
    b_done = wait_until(lambda: r.child_statuses(CP, b) == ["completed"], 120)
    c_done = wait_until(lambda: r.child_statuses(RAW, c) == ["completed"], 120)
    time.sleep(3)
    r.check("3a after the restart the cancelled operation never runs again",
            r.child_statuses(CP, a) == ["cancelled"] and not r.facts(CP, "x2a:s3a")
            and r.extractions("Order S3A", mark) == 0,
            children=r.child_statuses(CP, a), facts=len(r.facts(CP, "x2a:s3a")),
            before_restart={k: m[k] for k in ("olo_status_a", "parent_a", "before_restart")},
            extraction_requests_after_restart=r.extractions("Order S3A", mark))
    r.items[CP] = [item("x2a:s3a", "Order S3A ships on 12 April.", "Email · s3a"),
                   item("x2a:s3b", "Order S3B ships on 13 April.", "Email · s3b")]
    counts = r.stage(CP)
    r.check("3b an uncancelled processing operation runs again after the restart and Olo"
            " confirms it",
            bool(b_done) and r.extractions("Order S3B", mark) >= 1
            and r.outbox(CP, "x2a:s3b") == ("confirmed", 1),
            children=r.child_statuses(CP, b), outbox=r.outbox(CP, "x2a:s3b"), stage=counts,
            extraction_requests_after_restart=r.extractions("Order S3B", mark))
    r.check("3c a retain whose parent alone was cancelled runs again after the restart (so Olo"
            " cancels the children)",
            bool(c_done) and len(r.facts(RAW, "raw:s3c")) > 0
            and r.op(RAW, c).get("status") == "cancelled",
            parent=r.op(RAW, c).get("status"), children=r.child_statuses(RAW, c),
            facts=len(r.facts(RAW, "raw:s3c")))
    # The waiting replacement (scenario 2) proceeds: one extraction, no surviving fact ids.
    doc = "x2a:s1"
    old = set(r.marks["s1"]["late_fact_ids"])
    r.items[CP] = [item(doc, "Order S1 ships on 10 April.", "Email · recipient: Alice Able")]
    since = len(r.stub.calls())
    replaced = r.stage(CP)
    r.until_confirmed(CP, doc)
    new = r.facts(CP, doc)
    r.check("3d after the restart Olo replaces the waiting document: deleted, confirmed absent,"
            " retained with one extraction and no surviving fact ids",
            restart["old_pid_gone"] and restart["new_pid_differs"] and replaced.get("replaced") == 1
            and r.extractions("Order S1", since) == 1 and bool(new) and not new & old
            and r.outbox(CP, doc) == ("confirmed", 1),
            restart=restart, stage=replaced, extractions=r.extractions("Order S1", since),
            surviving_fact_ids=sorted(new & old), new_fact_ids=len(new),
            outbox=r.outbox(CP, doc))


def s6_after(r: Run, restarted_at: str) -> None:
    counts = r.stage(CP)                         # the first run after the restart may have done it
    final = [x[0] for x in r.conn.execute("SELECT retired_at FROM hindsight_retirements WHERE"
                                          " document_id='fact:s6'")]
    r.check("6c after the restart the retirement is final: deleted again and confirmed absent",
            len(final) == 1 and final[0] > restarted_at and not r.held(CP, "fact:s6")
            and not r.conn.execute("SELECT 1 FROM hindsight_pending_retirements WHERE"
                                   " document_id='fact:s6'").fetchone(),
            stage=counts, retired_at=final, restarted_at=restarted_at,
            held_now=r.held(CP, "fact:s6"))
    # The clock steps back once the refresh is requested (Fable, A36): the requesting run reads one
    # that is ahead, so by the clock the refresh is written before it was requested.  WSL's clock
    # does this by itself, and failed this check when it fell here.
    counts = r.stage(BIZ, clock=ahead)
    requested = r.olo_model_requests() > r.marks["s6b"]["requests"]
    asked_at = r.conn.execute("SELECT requested_at FROM hindsight_refresh_due").fetchone()

    def settled() -> bool:
        r.stage(BIZ)
        return r.conn.execute("SELECT COUNT(*) FROM hindsight_refresh_due").fetchone()[0] == 0
    done = wait_until(settled, 180, 3)
    written = [(r.client.get_mental_model(m["id"], bank_id=BIZ) or {}).get("last_refreshed_at")
               for m in MENTAL_MODELS]
    stepped = bool(asked_at and asked_at[0]) and all(
        w and datetime.fromisoformat(w) < datetime.fromisoformat(asked_at[0]) for w in written)
    r.check("6d after the restart the business retirement is final and its owed refresh is"
            " requested, then settled, though the clock stepped back between the two",
            counts.get("retired") == 1 and not r.held(BIZ, "fact:s6b") and requested and bool(done)
            and stepped,
            stage=counts, requested_at_by_the_clock=asked_at and asked_at[0],
            models_written_at=written, written_before_requested_by_the_clock=stepped, held_now=r.held(BIZ, "fact:s6b"), refresh_requested=requested,
            refresh_settled=bool(done), olo_model_requests=r.olo_model_requests())


def olo_refresh_phase(r: Run) -> None:
    """Olo's own refresh runs past Olo's timeout while its model call is held: reported overdue,
    never cancelled; Olo requests no other while it runs; once it ends the owed refresh settles
    with no restart (X2 Stage 1 ruling A2; replaces the expectations of M2 and M3 at
    f3ad8e925b)."""
    keep = r.items[BIZ]
    r.items[BIZ] = keep + [item("fact:m1", "We close at five.", "Owner fact", bank=BIZ)]
    r.until_confirmed(BIZ, "fact:m1")

    def quiet() -> bool:
        # No consolidation or refresh of the bank running: the retirement's clear proceeds at
        # once and the held model calls are Olo's refresh, not one the server started itself.
        r.stage(BIZ)
        return not [o for t in ("consolidation", "refresh_mental_model")
                    for o in r.server_ops(BIZ, t) if o.get("status") in ("pending", "processing")]
    wait_until(quiet, 180, 3)
    r.items[BIZ] = keep                                       # retired: a refresh is owed
    r.stub.hold("reflect_final", 2)
    asked = r.stage(BIZ)
    held = wait_until(lambda: r.stub.held("reflect_final") >= 1, 120)
    ops = [x[0] for x in r.conn.execute("SELECT operation_id FROM hindsight_operations WHERE"
                                        " bank_id=? AND kind='mental_model' AND status='submitted'",
                                        (BIZ,))]
    cancels, n = len(r.cancels), r.olo_model_requests()
    wait = r.stage(BIZ, timeout=0, clock=ahead)
    r.check("M2 Olo's refresh past its timeout is reported overdue, never cancelled; Olo requests"
            " no other while it runs",
            bool(held) and wait.get("operations_overdue", 0) >= 1 and len(r.cancels) == cancels
            and r.olo_model_requests() == n and wait.get("mental_models_refresh") == "waiting",
            request_run=asked, olo_requests=ops, overdue_run=wait,
            cancel_requests=r.cancels[cancels:])
    events = r.conn.execute("SELECT COUNT(*) FROM hindsight_service_events").fetchone()[0]
    r.stub.release("reflect_final")
    runs: list[dict] = []
    settled = wait_until(lambda: runs.append(r.stage(BIZ)) is None and r.conn.execute(
        "SELECT COUNT(*) FROM hindsight_refresh_due").fetchone()[0] == 0, 180, 3)
    r.check("M3 once it ends the owed refresh settles, with no restart",
            bool(settled) and r.conn.execute("SELECT COUNT(*) FROM hindsight_service_events"
                                             ).fetchone()[0] == events,
            refresh_settled=bool(settled), olo_statuses={o: r.olo_status(o) for o in ops},
            runs=runs[-3:], owed=[tuple(x) for x in r.conn.execute(
                "SELECT since, reason, requested_at, operations FROM hindsight_refresh_due")],
            invalidations=[tuple(x) for x in r.conn.execute(
                "SELECT bank_id, scope, since, reason, discharged_at FROM"
                " hindsight_invalidation_due ORDER BY since DESC LIMIT 5")],
            server_refreshes=[(o.get("id"), o.get("status")) for o in r.server_ops(
                BIZ, "refresh_mental_model")][:8])


# ── Assumptions 2 and 3 ───────────────────────────────────────────────────────

def assumptions(r: Run, restart: dict, backends: dict) -> None:
    sw = r.marks["single_writer"]
    r.assume(
        "1 one supervised writer, and restart evidence that proves the earlier worker stopped",
        "ESTABLISHED" if (sw["server_pid_is_listener"] and sw["child_processes"] == 0
                          and backends["after_stop"] == 0 and restart["old_pid_gone"]
                          and restart["new_pid_differs"] and r.marks["evidence_after"]
                          and not r.marks["evidence_before"])
        else "NOT ESTABLISHED",
        process=sw, database_backends=backends, restart=restart,
        evidence_before_restart=r.marks["evidence_before"],
        evidence_after_restart=r.marks["evidence_after"],
        scope=("this deployment shape (one hindsight-api process, its in-process worker, one "
               "database); Hindsight names its worker by host name, so a second process on the "
               "same host or database is not excluded by anything Olo reads"))
    r.assume(
        "2 a worker's terminal status means the operation writes nothing more",
        "REFUTED for 'failed' (source); held for 'completed' here" if r.marks.get(
            "completed_quiet") else "NOT ESTABLISHED",
        completed_quiet=r.marks.get("completed_quiet"),
        source=("Hindsight 1.2.1 writes 'completed' after its handler returns (every write "
                "done); it writes a retain's 'failed' after cancelling the sub-batches still "
                "running and waiting a bounded 30 s for them, one that outlives the wait only "
                "logged (memory_engine.py, _SUBBATCH_CANCEL_SETTLE_SECONDS).  Olo therefore "
                "settles a worker-failed retain only on restart evidence (fail closed)."))
    unknown = r.marks["unknown_status"]
    r.assume(
        "3 an operation the server does not know on a later poll was never accepted",
        "ESTABLISHED (with the source's condition)" if unknown == "not_found" else
        "NOT ESTABLISHED",
        unknown_id_status=unknown, lost_reply="see check 4a (found and completed)",
        never_received="see check 4b (not_found, settled lost in a later run)",
        source=("the operation rows commit in the request's transaction before the reply; only "
                "a request still queued for admission is dropped when its client goes; a "
                "terminal row is pruned only with operation retention configured (off by "
                "default and in Olo's template)"))


def completed_is_quiet(r: Run) -> None:
    doc = "x2a:s4a"
    first = r.facts(CP, doc)
    time.sleep(5)
    r.marks["completed_quiet"] = {"document": doc, "facts_then": len(first),
                                  "facts_5s_later": len(r.facts(CP, doc)),
                                  "unchanged": r.facts(CP, doc) == first}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base-url", default="http://[::1]:18931")
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--stub-url", default="http://[::1]:18933")
    ap.add_argument("--stack-work", default="/var/tmp/olo-x1-probe")
    ap.add_argument("--hs-venv", default="/root/olo_m3_hindsight_venv")
    ap.add_argument("--work-dir", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--json-out", required=True)
    a = ap.parse_args()
    stack = Path(a.stack_work)
    stack_pid = int((stack / "server.pid").read_text(encoding="utf-8-sig"))
    env = capture_stack_env(stack_pid, a.stub_url)
    os.killpg(stack_pid, signal.SIGTERM)  # windows-footgun: ok — WSL only; the stack's server
    wait_until(lambda: not psutil.pid_exists(stack_pid), 60)
    r = Run(a)
    port = urllib.parse.urlsplit(a.base_url).port or 18931
    server = Server(r, r.work, Path(a.hs_venv), port, env, stack / "server.pid")
    server.start()
    single_writer(r, server)
    r.marks["unknown_status"] = r.op(CP, str(uuid.uuid4())).get("status")
    out: dict[str, Any] = {"candidate": a.candidate, "started_at": format_utc(now_dt())}
    try:
        s1_cancel_mid_extraction(r)
        s2_changed_rendering_waits(r)
        s7_olo_restart(r, Path(a.repo))
        consolidation_prepare(r)
        s4_lost_reply(r)
        completed_is_quiet(r)
        s5_budget_stop(r)
        s6_prepare(r)
        s6b_prepare(r)
        mental_model_prepare(r)
        s3_prepare(r)
        r.marks["evidence_before"] = settled(r, r.marks["s1"]["op"])
        before = {"while_running": db_backends()}
        mark = len(r.stub.calls())
        restarted_at = format_utc(now_dt())
        restart = server.crash_and_recover()
        r.marks["evidence_after"] = settled(r, r.marks["s1"]["op"])
        s3_after(r, restart, mark)
        s6_after(r, restarted_at)
        olo_refresh_phase(r)
        deletion_during_consolidation(r)
        attribution(r, server)
        stop(r.conn, format_utc(now_dt()))           # Olo's stop: terminate, wait for the exit
        wait_until(lambda: db_backends() == 0, 30)
        before["after_stop"] = db_backends()
        assumptions(r, restart, before)
    finally:
        out.update(results=r.results, assumptions=r.assumptions, cancellations=r.cancels,
                   supervisor_events=[dict(zip(("at", "event", "detail"), x)) for x in
                                      r.conn.execute("SELECT at, event, detail FROM"
                                                     " hindsight_service_events ORDER BY id")],
                   stub_calls={k: sum(1 for c in r.stub.calls() if c["kind"] == k)
                               for k in ("extraction", "consolidation", "reflect",
                                         "reflect_final")},
                   finished_at=format_utc(now_dt()))
        Path(a.json_out).write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    fails = [x for x in r.results if x["verdict"] == "FAIL"]
    print(f"[probe] {len(r.results) - len(fails)}/{len(r.results)} checks without FAIL;"
          f" results in {a.json_out}", flush=True)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
