"""The activity feed (olo.activity): real records in, sanitised timestamped lines out.

Every database is built by the module that owns it (olo.store, olo.ledger, the executor's
store, the agent trigger's store, Hermes' SessionDB); rows are the shapes those writers
record.  The feed must report what the records say, in order, name Hindsight only where a
record shows it was consulted, leave out every personal or secret value, never write, and
keep following through idle spells and unreadable databases.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from olo import activity
from olo.activity import Feed, Lane, Paths, format_event
from olo.executor.protocol import MOVE_OPERATION, SEND_OPERATION

T = datetime(2026, 12, 9, 2, 27, tzinfo=UTC)
CID = "cid_dc03e857175b41658a8889a45dd661af"
APPT = "3e5c533c-c997-4b73-a899-3b573f1692dc"
MOVE, REPLY = "req_dcd8d31eab78bafebf400930c3a1a6d1", "req_432e4cfac718f84756480ea92cd9d446"
#: Values that must never reach a line.
PERSONAL = ("Ada Lovelace", "ada.customer@example.com", "owner.business@example.com",
            "Secret plans for Tuesday", "my private words about the dentist", "lives at 1 Main St",
            "the week after my surgery", "ya29.SECRETTOKEN", "sk-livekey123456789")


def iso(minutes: float) -> str:
    return (T + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def exec_iso(minutes: float) -> str:
    return (T + timedelta(minutes=minutes)).isoformat()


class World:
    """One business's records under a deployment root, written as their owners write them."""

    def __init__(self, root: Path) -> None:
        from hermes_state import SessionDB
        from olo import hindsight_reconcile, hindsight_service, ledger, store
        from olo.adapters.contacts import migrate_contacts
        from olo.agent_trigger import connect_store
        from olo.executor import store as exec_store
        self.paths = Paths.under(root)
        for p in (self.paths.ledger, self.paths.executor, self.paths.trigger):
            p.parent.mkdir(parents=True, exist_ok=True)
        self.ledger = store.connect(self.paths.ledger)
        store.migrate(self.ledger)
        migrate_contacts(self.ledger)
        ledger.migrate(self.ledger)
        hindsight_service.migrate(self.ledger)
        hindsight_reconcile.migrate(self.ledger)
        self.executor = exec_store.connect(self.paths.executor)
        self.trigger = connect_store(self.paths.trigger)
        self.sessions = SessionDB(db_path=self.paths.agent)
        self.sessions.create_session("local-abc", "oneshot")
        self.ledger.execute("INSERT INTO ingest_runs (id, source, owner, started_at, status)"
                            " VALUES (?,?,?,?,?)", ("r1", "gmail_livetest", "host", iso(0), "succeeded"))
        self.ledger.execute("INSERT INTO contacts (id, display_name, source, created_at, updated_at)"
                            " VALUES (?,?,?,?,?)", (CID, PERSONAL[0], "gmail", iso(-900), iso(-900)))
        self.ledger.execute("INSERT INTO commitments (id, contact_id, event_type, business_key,"
                            " created_at) VALUES (?,?,?,?,?)", (APPT, CID, "meeting", "k", iso(-900)))
        self.ledger.commit()

    def close(self) -> None:
        for c in (self.ledger, self.executor, self.trigger):
            c.close()
        self.sessions.close()

    # ledger
    def audit(self, minutes: float, actor: str, action: str, detail: dict) -> None:
        self.ledger.execute("INSERT INTO audit_events (at, actor, action, subject_type, subject_id,"
                            " detail) VALUES (?,?,?,?,?,?)",
                            (iso(minutes), actor, action, "run", "r", json.dumps(detail)))
        self.ledger.commit()

    def email(self, minutes: float, signal_id: int, message: str, outcome: str,
              identity: str = "resolved", version: int | None = 17) -> None:
        self.ledger.execute(
            "INSERT INTO signals (id, source, external_id, kind, occurred_at, subject, payload,"
            " content_sha256, schema_version, ingested_at, run_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (signal_id, "gmail_livetest", f"c:{message}", "email.content", iso(minutes),
             PERSONAL[3], json.dumps({"from": PERSONAL[1], "body": PERSONAL[4]}), "sha", 1,
             iso(minutes), "r1"))
        self.ledger.execute(
            "INSERT INTO signal_resolution (signal_id, source, identity_status, contact_id,"
            " commitment_status, commitment_id, commitment_version, commitment_reason,"
            " commitment_outcome, processed_at, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"c:{message}", "gmail_livetest", identity, CID if identity == "resolved" else None,
             "resolved" if outcome != "rejected" else "unresolved", APPT, version,
             f"passage: {PERSONAL[4]}", outcome, iso(minutes), iso(minutes), iso(minutes)))
        self.ledger.commit()

    def version(self, minutes: float, version: int, *, confirmed: bool, start: str | None = None,
                source_kind: str = "email.content") -> None:
        self.ledger.execute(
            "INSERT INTO commitment_versions (commitment_id, version, actor_role, action,"
            " confirmed_date, proposed_date, is_confirmed, source_kind, occurred_at, recorded_at,"
            " notes, confirmed_start, source_doc_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (APPT, version, "business" if confirmed else "customer",
             "confirm_change" if confirmed else "request_change",
             start[:10] if start else None, None, int(confirmed), source_kind, iso(minutes),
             iso(minutes), "sig:x", start, f"doc:{version}"))
        self.ledger.commit()

    def hindsight_event(self, minutes: float, event: str, detail: str) -> None:
        self.ledger.execute("INSERT INTO hindsight_service_events (at, event, detail) VALUES (?,?,?)",
                            (iso(minutes), event, detail))
        self.ledger.commit()

    def health(self, minutes: float, *, gmail: str = "ok", hindsight: str = "healthy") -> None:
        for source in ("gmail_livetest", "gcal_livetest"):
            self.ledger.execute(
                "INSERT INTO pipeline_health (source, stage, last_attempt_at, status)"
                " VALUES (?,?,?,?) ON CONFLICT(source, stage) DO UPDATE SET"
                " last_attempt_at=excluded.last_attempt_at, status=excluded.status",
                (source, "ingest", iso(minutes), gmail if "gmail" in source else "ok"))
        self.ledger.execute(
            "INSERT INTO hindsight_service_state (id, status, consecutive_failures, last_check_at,"
            " detail) VALUES (1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,"
            " consecutive_failures=excluded.consecutive_failures,"
            " last_check_at=excluded.last_check_at, detail=excluded.detail",
            (hindsight, 0 if hindsight == "healthy" else 2, iso(minutes),
             "" if hindsight == "healthy" else "health check did not return 200"))
        self.ledger.commit()

    # executor
    def request(self, rid: str, action: dict, minutes: float) -> None:
        self.executor.execute(
            "INSERT INTO requests (request_id, business_id, action_json, action_hash, basis, state,"
            " created_at, updated_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (rid, "accept", json.dumps(action), "h" * 64, "b" * 64, "proposed", exec_iso(minutes),
             exec_iso(minutes), exec_iso(minutes + 120)))
        self.executor.commit()

    def exec_event(self, minutes: float, rid: str, event: str, detail: str = "", actor: str = "") -> None:
        self.executor.execute("INSERT INTO events (at, request_id, event, actor, detail)"
                              " VALUES (?,?,?,?,?)", (exec_iso(minutes), rid, event, actor, detail))
        self.executor.commit()

    # agent
    def trigger_event(self, minutes: float, event: str, detail: str) -> None:
        self.trigger.execute("INSERT INTO trigger_events (key, at, event, detail) VALUES (?,?,?,?)",
                             (f"request:{APPT}:gmail:1a258a07f09bdf40", iso(minutes), event, detail))
        self.trigger.commit()

    def tool_result(self, minutes: float, name: str, result: dict | str) -> None:
        self.sessions.append_message(
            "local-abc", "tool", content=result if isinstance(result, str) else json.dumps(result),
            tool_name=name, tool_call_id="call_1", timestamp=(T + timedelta(minutes=minutes)).timestamp())


def context(status: str, **groups: int) -> dict:
    memory = {"authoritative": False, "status": status,
              **{g: [{"text": PERSONAL[5], "label": g}] * groups.get(g, 0)
                 for g in ("supporting", "no_longer_true", "unconfirmed", "uncertain", "context")}}
    return {"authority": "olo commitment ledger (olo.db)", "actions": "read_only",
            "identity": {"status": "verified", "contact_id": CID},
            "customer": {"contact_id": CID, "name": PERSONAL[0]},
            "current": [{"commitment_id": APPT, "pending_request": {"message": PERSONAL[4]}}],
            "memory": memory}


MOVE_ACTION = {"operation": MOVE_OPERATION, "commitment_id": APPT, "contact_id": CID,
               "calendar_id": PERSONAL[2], "event_id": "ev1", "confirmation": REPLY,
               "from": {"start": "2026-12-15T09:00:00-05:00", "end": "2026-12-15T10:00:00-05:00"},
               "to": {"start": "2026-12-14T09:00:00-05:00", "end": "2026-12-14T10:00:00-05:00"}}
REPLY_ACTION = {"operation": SEND_OPERATION, "commitment_id": APPT, "contact_id": CID,
                "after": MOVE, "recipient": PERSONAL[1], "subject": f"Re: {PERSONAL[3]}",
                "body": PERSONAL[4], "thread_id": "1a258a07f09bdf40"}


def flexible_reschedule(w: World) -> None:
    """The second live acceptance run, record by record (times relative to the email)."""
    w.audit(5.0, "runner:gmail_livetest", "run.started", {"run_id": "r1"})
    w.audit(5.02, "runner:gmail_livetest", "batch.committed", {"inserted": 2, "run_id": "r1"})
    w.email(5.03, 640, "1a258a07f09bdf40", "applied")
    w.version(5.04, 17, confirmed=False)
    w.trigger_event(7.5, "started", "pid 1201871; max_turns 6; turn_seconds 300")
    w.tool_result(7.6, "olo_customer_context", context("ok", supporting=1, no_longer_true=7, uncertain=5))
    w.tool_result(7.7, "olo_reschedule_slot", {
        "slot": {"start": "2026-12-14T09:00:00-05:00", "end": "2026-12-14T10:00:00-05:00"},
        "period": {"words": PERSONAL[6]}, "first_day": "2026-12-14", "last_day": "2026-12-20",
        "rules": {"time_zone": "America/New_York"}})
    w.exec_event(7.75, "", "slot_chosen", f"{APPT}: 2026-12-14T09:00:00-05:00: the earliest free slot")
    w.request(MOVE, MOVE_ACTION, 7.8)
    w.request(REPLY, REPLY_ACTION, 7.8)
    w.exec_event(7.81, MOVE, "proposed")
    w.exec_event(7.82, REPLY, "proposed")
    w.exec_event(7.83, MOVE, "availability_checked", "free")
    w.tool_result(7.84, "olo_propose_reschedule", {"status": "proposed", "request_id": MOVE,
                                                   "recipient": PERSONAL[1]})
    w.trigger_event(7.9, "proposed", json.dumps({
        "reason": "in the operator's queue", "request_ids": [MOVE], "exit_code": 0,
        "session_id": "local-abc", "tokens": 39307,
        "tools": ["olo_customer_context", "olo_reschedule_slot", "olo_propose_reschedule"]}))
    w.exec_event(8.55, MOVE, "approved", "3757578" + "8" * 57, "dev-operator")
    w.exec_event(8.56, REPLY, "approved", "3757578" + "8" * 57, "dev-operator")
    w.exec_event(8.57, MOVE, "claimed")
    w.exec_event(8.575, MOVE, "dispatched", "gcal, attempt 1")
    w.exec_event(8.58, MOVE, "draft_created", f"gcal:{PERSONAL[2]}:ev1")
    w.exec_event(8.59, MOVE, "executed", "created")
    w.version(9.0, 18, confirmed=True, start="2026-12-14T09:00:00-05:00",
              source_kind="calendar.event.changed")
    w.exec_event(9.2, REPLY, "claimed")
    w.exec_event(9.21, REPLY, "dispatched", "gmail_send, attempt 1")
    w.exec_event(9.22, REPLY, "not_created", "Gmail: could not connect: OSError")
    w.exec_event(41.2, REPLY, "dispatched", "gmail_send, attempt 2")
    w.exec_event(41.25, REPLY, "executed",
                 "created: Gmail accepted the send: message 1a258c615691a968 in thread 1a258a07f09bdf40")
    w.email(44.5, 641, "1a258c615691a968", "calendar_authoritative", version=18)


@pytest.fixture()
def world(tmp_path):
    w = World(tmp_path / "accept")
    yield w
    w.close()


def lines(events) -> list[str]:
    return [format_event(e) for e in events]


def test_a_flexible_reschedule_reads_as_it_happened(world) -> None:
    flexible_reschedule(world)
    events = Feed(world.paths, since=None).poll()
    got = [(e.lane, e.text) for e in events]
    expected = [
        (Lane.GMAIL, "Gmail ingestion stored 2 new record(s)"),
        (Lane.GMAIL, "email gmail:1a258a07f09bdf40 from customer cid_dc03e8: recognised a request"
                     " about appointment 3e5c533c and recorded it (ledger v17)"),
        (Lane.LEDGER, "appointment 3e5c533c v17: customer asked to change (no new date named);"
                      " a request, not confirmed (from email)"),
        (Lane.AGENT, "turn started on its own for appointment 3e5c533c, message gmail:1a258a07f09bdf40"),
        (Lane.AGENT, "read customer cid_dc03e8's context: 1 commitment(s) from the ledger (authoritative)"),
        (Lane.HINDSIGHT, "recall for customer cid_dc03e8: 13 memories (1 supporting, 7 no longer true,"
                         " 5 uncertain); supporting narrative only, checked against the ledger"),
        (Lane.CALENDAR, "agent searched availability 2026-12-14 to 2026-12-20 (America/New_York):"
                        " earliest open slot Mon Dec 14 09:00-10:00"),
        (Lane.CALENDAR, "slot chosen for appointment 3e5c533c: Mon Dec 14 09:00 (the earliest free slot)"),
        (Lane.EXECUTOR, "proposed: move appointment 3e5c533c to Mon Dec 14 09:00-10:00 + confirmation"
                        " reply req_432e4cfa, sent after the move; waiting for operator approval"
                        " [req_dcd8d31e]"),
        (Lane.EXECUTOR, "proposed: email reply in the customer's thread, sent only after"
                        " req_dcd8d31e [req_432e4cfa]"),
        (Lane.CALENDAR, "availability re-checked before proposing: free [req_dcd8d31e]"),
        (Lane.AGENT, "turn finished for appointment 3e5c533c, message gmail:1a258a07f09bdf40: proposed"
                     " (in the operator's queue); requests req_dcd8d31e; tools olo_customer_context,"
                     " olo_reschedule_slot, olo_propose_reschedule; tokens 39307"),
        (Lane.OPERATOR, "dev-operator approved the Calendar move (approval 375757888888) [req_dcd8d31e]"),
        (Lane.OPERATOR, "dev-operator approved the email reply (approval 375757888888) [req_432e4cfa]"),
        (Lane.EXECUTOR, "Calendar move claimed for execution [req_dcd8d31e]"),
        (Lane.EXECUTOR, "Calendar move dispatched to Google (gcal, attempt 1) [req_dcd8d31e]"),
        (Lane.CALENDAR, "Calendar event moved: appointment 3e5c533c now Mon Dec 14 09:00-10:00"
                        " (Google accepted) [req_dcd8d31e]"),
        (Lane.LEDGER, "appointment 3e5c533c v18: confirm_change by the business: in force for"
                      " 2026-12-14T09:00:00-05:00 (from Calendar)"),
        (Lane.EXECUTOR, "email reply claimed for execution [req_432e4cfa]"),
        (Lane.EXECUTOR, "email reply dispatched to Google (gmail_send, attempt 1) [req_432e4cfa]"),
        (Lane.GMAIL, "email reply failed before reaching Google (Gmail: could not connect: OSError);"
                     " nothing was created; it waits for an operator [req_432e4cfa]"),
        (Lane.EXECUTOR, "email reply dispatched to Google (gmail_send, attempt 2) [req_432e4cfa]"),
        (Lane.GMAIL, "email sent: Gmail accepted the send: message 1a258c615691a968 in thread"
                     " 1a258a07f09bdf40 [req_432e4cfa]"),
        (Lane.GMAIL, "email gmail:1a258c615691a968 is Olo's own reply to customer cid_dc03e8: Calendar"
                     " stays authoritative, nothing recorded"),
    ]
    assert got == expected
    assert [e.at for e in events] == sorted(e.at for e in events)
    refs = [e.ref for e in events]
    assert refs[0].startswith("audit#") and refs[-1] == "signal:c:1a258c615691a968"
    assert "ledger.version#2" in refs and "exec#1" in refs


@pytest.mark.parametrize("status, expected", [
    ("unavailable: URLError", "recall for customer cid_dc03e8 failed (unavailable: URLError);"
                              " the agent had the ledger only"),
    ("not_configured", "not consulted for customer cid_dc03e8 (not_configured)"),
])
def test_hindsight_is_named_only_as_the_context_record_shows(world, status, expected) -> None:
    world.tool_result(1, "olo_customer_context", context(status))
    hindsight = [e.text for e in Feed(world.paths, since=None).poll() if e.lane is Lane.HINDSIGHT]
    assert hindsight == [expected]


def test_no_context_call_means_no_hindsight_line(world) -> None:
    world.trigger_event(1, "started", "pid 1; max_turns 6; turn_seconds 300")
    world.tool_result(2, "olo_customer_context", {"identity": {"status": "disputed"}})
    events = Feed(world.paths, since=None).poll()
    assert [e.lane for e in events] == [Lane.AGENT, Lane.AGENT]
    assert events[1].text == "customer lookup: identity disputed; no customer data returned"


def test_nothing_personal_or_secret_reaches_a_line(world) -> None:
    flexible_reschedule(world)
    world.email(50, 642, "1a2599", "rejected", version=None)
    world.exec_event(51, REPLY, "rejected", f"ask {PERSONAL[1]} with Bearer {PERSONAL[7]}\x1b[2J",
                     "dev-operator")
    world.audit(52, "runner:gmail_livetest", "run.failed", {"error": f"token={PERSONAL[8]} failed"})
    world.trigger_event(53, "review", f"from {PERSONAL[1]}\x07 ‮ reversed")
    text = "\n".join(lines(Feed(world.paths, since=None).poll()))
    for value in PERSONAL:
        assert value not in text
    assert "<address>" in text and "<redacted>" in text
    assert not any(ord(c) < 32 and c != "\n" or 0x7f <= ord(c) <= 0x9f or c == "‮" for c in text)


def _fingerprint(root: Path) -> dict[str, tuple]:
    return {str(p.relative_to(root)): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_the_feed_never_writes(world, tmp_path) -> None:
    flexible_reschedule(world)
    world.close()
    for p in tmp_path.rglob("*"):                 # writers gone: settle each database to one file
        if p.suffix == ".db":
            c = sqlite3.connect(p)
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            c.close()
    before = _fingerprint(tmp_path)
    feed = Feed(world.paths, since=None)
    for _ in range(3):
        feed.poll()
    activity.main(["--root", str(tmp_path / "accept"), "--since", "2d"])
    assert _fingerprint(tmp_path) == before


def test_following_shows_each_new_record_once_and_says_when_it_is_quiet(world) -> None:
    world.health(0)
    feed = Feed(world.paths, since=None)
    assert feed.poll() == []
    out: list[str] = []
    clock = iter([T + timedelta(minutes=m) for m in (0, 1, 2, 3, 13, 14, 25)])
    inserts = {1: lambda: world.exec_event(1, MOVE, "approved", "a" * 64, "dev-operator")}
    n = {"i": 0}

    def sleep(_):
        n["i"] += 1
        inserts.get(n["i"], lambda: None)()

    activity.follow(feed, out.append, interval=0, clock=lambda: next(clock), sleep=sleep, rounds=6)
    assert sum("approved" in line for line in out) == 1
    quiet = [line for line in out if "no new activity" in line]
    assert len(quiet) == 2                       # after 10 quiet minutes, then again 10 later
    assert "Gmail checked" in quiet[0] and "Calendar checked" in quiet[0]
    assert "Hindsight healthy" in quiet[0]


def test_a_hindsight_health_change_is_reported_not_the_first_reading(world) -> None:
    world.health(0)
    feed = Feed(world.paths, since=None)
    assert feed.poll() == []
    world.health(1, hindsight="unhealthy")
    assert [e.text for e in feed.poll()] == [
        "health healthy -> unhealthy (2 failed checks): health check did not return 200"]
    assert feed.poll() == []


def test_an_unreadable_database_is_reported_once_and_picked_up_again(world) -> None:
    trigger = world.paths.trigger
    world.trigger.close()
    good = trigger.read_bytes()
    trigger.write_bytes(b"not a database" * 100)
    feed = Feed(world.paths, since=None)
    first = feed.poll()
    assert [e.lane for e in first] == [Lane.VIEWER]
    assert "cannot read the trigger records" in first[0].text and "will keep trying" in first[0].text
    assert feed.poll() == []                      # said once
    trigger.unlink()
    assert "does not exist" in feed.poll()[0].text  # a different reason is said
    trigger.write_bytes(good)
    from olo.agent_trigger import connect_store
    world.trigger = connect_store(trigger)
    world.trigger_event(5, "started", "pid 1; max_turns 6; turn_seconds 300")
    back = feed.poll()
    assert back[0].text == "reading the trigger records again"
    assert back[1].lane is Lane.AGENT


@pytest.mark.platforms("linux")
def test_without_permission_the_feed_says_how_to_run_it(world) -> None:
    if os.geteuid() != 0:
        pytest.skip("needs root to drop to another user")
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:                                  # the child: an ordinary user
        try:
            os.close(read)
            os.setgid(65534)
            os.setuid(65534)
            texts = [e.text for e in Feed(world.paths, since=None).poll()]
            os.write(write, json.dumps(texts).encode())
        finally:
            os._exit(0)
    os.close(write)
    with os.fdopen(read) as f:
        texts = json.loads(f.read() or "[]")
    os.waitpid(pid, 0)
    assert texts and all("no permission to read" in t and "run it as root" in t for t in texts)


@pytest.mark.platforms("linux")
def test_the_olo_command_runs_only_the_feed_through_the_trusted_interpreter(tmp_path) -> None:
    if os.geteuid() != 0:
        pytest.skip("installing needs root")
    from olo.executor.install import install_activity_command
    owner = tmp_path / "owner"
    (owner / "bin").mkdir(parents=True)
    python3 = owner / "bin" / "python3"
    python3.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    python3.chmod(0o755)
    olo = install_activity_command(tmp_path / "olo", owner, Path("/var/lib/olo/accept"))
    st = olo.stat()
    assert (st.st_uid, st.st_gid, stat.S_IMODE(st.st_mode)) == (0, 0, 0o755)
    ran = subprocess.run([str(olo), "activity", "--follow"], capture_output=True, text=True, check=True)
    assert ran.stdout.split() == ["-m", "olo.activity", "--root", "/var/lib/olo/accept", "--follow"]
    refused = subprocess.run([str(olo), "approve", "req_1"], capture_output=True, text=True, check=False)
    assert refused.returncode == 2 and "usage: olo activity" in refused.stderr and not refused.stdout


def test_the_command_prints_the_legend_history_and_current_state(world, capsys) -> None:
    flexible_reschedule(world)
    world.health(42)
    assert activity.main(["--root", str(world.paths.ledger.parents[1]), "--since", "3650d"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("Olo activity (read-only). LEDGER lines are Olo's authoritative record")
    assert any("Calendar event moved" in line for line in out)
    assert "  viewer     now | " in out[-1]
    assert all(part in out[-1] for part in ("Gmail checked", "Calendar checked", "Hindsight healthy"))
