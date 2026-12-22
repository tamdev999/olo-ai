"""The scheduled worker as it runs: ``olo.runner.main`` over a synthetic mailbox, its models read
from a ``config.yaml`` and served by loopback endpoints that record every request.

A message's own text scripts what the generative model answers of it: ``PROMISE <words> | <day>``
is a promise, ``KEPT`` keeps every commitment it is matched with, ``NOTHING`` is no work.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
from datetime import UTC, datetime
from typing import Optional

from olo import runner
from olo.adapters import ADAPTERS, MonitorAdapter, _ensure_registry
from tests.olo.activation import activate
from tests.olo.loopback_models import (
    GENERATIVE_MODEL,
    JevScript,
    Loopback,
    Reply,
    TriageScript,
    key_file,
    payload,
)
from tests.olo.promise_doubles import Business
from tests.olo.test_x2_participants import SOURCE
from tests.olo.test_x2_promise_models import reply

JEV = "jev-1.16.0"
BOUNDARY = "2024-03-05T00:00:00+00:00"


class Brain:
    """The generative service: triage, extraction and matching, from the message's own words."""

    def __init__(self) -> None:
        self.down = False
        #: Called once, with the request, before it is answered.
        self.during = None
        self._triage = TriageScript(self._judged)

    @staticmethod
    def _judged(kind: str, p: dict) -> Optional[dict]:
        text = p.get("context", {}).get("signal", {}).get("text", "")
        if kind == "restate":
            return {"statement": "Restated: " + " / ".join(s["text"] for s in p["signals"])[:200]}
        if "NOTHING" in text and kind == "shared":
            return {"work": "no_work", "statement": ""}
        return None

    def __call__(self, seen) -> Reply:
        if self.during:
            hook, self.during = self.during, None
            hook(payload(seen))
        if self.down:
            return Reply(500, {"error": "down"})
        p = payload(seen)
        if "parties" in p:
            return reply({"promises": [
                {"promise": words.strip(), "due": day.strip(), "promisees": "cannot_tell"}
                for words, day in re.findall(r"PROMISE ([^|\n]+)\|([^\n.]*)",
                                             p["context"]["signal"]["text"])]})
        if "commitments" in p:
            return reply({"commitments": self._matched(p), "unknown_promise": "no"})
        return self._triage(seen)

    @staticmethod
    def _matched(p: dict) -> list[dict]:
        kept = "KEPT" in p["context"]["signal"]["text"]
        same = {q["promise"]: q["ref"] for q in p["promises"]}
        return [{"commitment_id": c["commitment_id"],
                 "answer": "fulfilled" if kept else
                 "repeats" if c["promise"] in same else
                 "not_in_message" if "not_in_message" in c["answers"] else "unchanged",
                 "promise": "" if kept else same.get(c["promise"], "")}
                for c in p["commitments"]]


class Worker(MonitorAdapter):
    """One business and the worker's entry point over it.  *at* is the pass's own clock."""

    source = SOURCE

    def __init__(self, tmp_path, monkeypatch) -> None:
        self.b = Business(tmp_path)
        self.tmp, self.home = tmp_path, tmp_path / "home"
        self.home.mkdir()
        self.at = "2024-03-20T12:00:00+00:00"
        self.queue: list = []
        self.mailbox = None
        self.fetches, self.failing = 0, None
        self.brain, self.jev = Brain(), JevScript(model=JEV)
        self.servers = {"generative": Loopback(lambda s: self.brain(s)),
                        "jev": Loopback(lambda s: self.jev(s))}
        monkeypatch.setenv("HERMES_HOME", str(self.home))
        monkeypatch.setattr("olo.store.db_path", lambda: self.b.p.db)
        monkeypatch.setattr(runner, "utc_now",
                            lambda: datetime.fromisoformat(self.at).astimezone(UTC))
        _ensure_registry()
        monkeypatch.setitem(ADAPTERS, "gmail", lambda options: self)
        self.configure()

    # ── The adapter ──────────────────────────────────────────────────────────

    def fetch(self, cursor, *, limit):
        from olo.adapters import FetchBatch
        if self.failing:
            raise self.failing
        batch, self.queue = tuple(self.queue), []
        self.fetches += 1
        return FetchBatch(signals=batch, has_more=False, next_cursor=f"w{self.fetches}")

    def retriever(self):
        return self.mailbox

    # ── Settings ─────────────────────────────────────────────────────────────

    def section(self, name: str, **changed) -> dict:
        common = {"key_file": key_file(self.tmp, name=f"{name}.key"),
                  "endpoint": self.servers[name].url, "allowed_hosts": ["127.0.0.1"],
                  "attempts": 1, "timeout_s": 5.0}
        own = {"model": JEV, "calls_per_day": 1000, "input_tokens_per_day": 10_000_000,
               "input_usd_per_mtok": 0.042} if name == "jev" else {
            "model": GENERATIVE_MODEL, "input_usd_per_mtok": 0.3, "output_usd_per_mtok": 1.2,
            "budget_usd_per_day": 50.0, "request_options": {"thinking": {"type": "disabled"}}}
        return {**common, **own, **changed}

    def configure(self, **models) -> None:
        """The ``olo.models`` sections; both services as they are unless told otherwise."""
        models = models or {"generative": self.section("generative"), "jev": self.section("jev")}
        (self.home / "config.yaml").write_text(json.dumps({"olo": {"models": models}}),
                                               encoding="utf-8")        # JSON is YAML

    def unconfigure(self) -> None:
        (self.home / "config.yaml").write_text("{}\n", encoding="utf-8")

    # ── Running ──────────────────────────────────────────────────────────────

    def run(self, *signals) -> tuple[int, str]:
        """One scheduled run: the exit code, and what it said."""
        self.queue += signals
        said = io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            code = runner.main(["--source", "gmail", "--option", "account=biz"])
        return code, said.getvalue()

    def activated(self, at: str = BOUNDARY) -> Worker:
        self.b.ask(lambda c: activate(c, SOURCE, at=at))
        return self

    def unactivated(self) -> Worker:
        """The rig's people are met under a boundary; take it away (no present path does this)."""
        self.b.ask(lambda c: (c.execute("DROP TRIGGER source_activations_no_delete"),
                              c.execute("DELETE FROM source_activations")))
        return self

    def asked(self, name: str = "generative") -> list[dict]:
        """Every request the service has been sent, and forgets them."""
        seen, self.servers[name].seen = self.servers[name].seen, []
        return [payload(s) if name == "generative" else s.body for s in seen]

    def health(self) -> dict:
        [(detail,)] = self.b.sql("SELECT detail FROM pipeline_health WHERE stage='work'")
        return json.loads(detail)

    def decisions(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for msg, said in self.b.sql("SELECT canonical_id, decision FROM processed_signals ORDER"
                                    " BY canonical_id, seq"):
            out.setdefault(msg, []).append(said)
        return out

    def due_signals(self) -> list[tuple]:
        return self.b.sql("SELECT canonical_id, contact_id, due_at, late FROM clock_firings"
                          " ORDER BY due_at, canonical_id")

    def close(self) -> None:
        for server in self.servers.values():
            server.close()
