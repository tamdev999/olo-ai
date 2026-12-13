"""The business vault (olo.memory.vault): the owner, owner-stated facts, the business profile,
business-local time and the executor's enforced configuration read in place."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from olo.memory import vault
from olo.memory.vault import NotOwner, VaultRefused
from tests.olo.memory.world import ALICE, NOW, OWNER, build, owner_fact

pytestmark = pytest.mark.not_integration


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    yield c
    c.close()


class TestOwner:
    def test_one_owner_identity_at_a_time(self, conn) -> None:
        assert vault.owner_identity(conn) == OWNER
        assert vault.bind_owner(conn, OWNER.upper(), verified_via="again", now=NOW) == OWNER
        with pytest.raises(VaultRefused, match="already bound"):
            vault.bind_owner(conn, "other@biz.example", verified_via="x", now=NOW)
        vault.retire_owner(conn, now=NOW)
        vault.bind_owner(conn, "other@biz.example", verified_via="handover", now=NOW)
        assert vault.owner_identity(conn) == "other@biz.example"
        history = conn.execute("SELECT identity, retired_at IS NULL FROM owner_identities"
                               " ORDER BY id").fetchall()
        assert [tuple(r) for r in history] == [(OWNER, 0), ("other@biz.example", 1)]

    def test_only_the_owner_approves_a_fact(self, conn) -> None:
        """An enrolled operator approves actions; that gives no authority over facts."""
        with pytest.raises(NotOwner):
            vault.state_fact(conn, "hours", "We open at nine.", author="operator@biz.example",
                             approver="operator@biz.example", approval="operator approved",
                             source_handle="owner:entry", stated_at=NOW, recorded_at=NOW)
        draft = vault.state_fact(conn, "hours", "We open at nine.", author="olo:draft",
                                 approver=OWNER, approval="owner approved the draft",
                                 source_handle="owner:entry", stated_at=NOW, recorded_at=NOW)
        assert (draft.author, draft.approver) == ("olo:draft", OWNER)
        assert conn.execute("SELECT COUNT(*) FROM owner_fact_versions").fetchone()[0] == 1


class TestFacts:
    def test_statements_are_verbatim_and_versioned(self, conn) -> None:
        text = "  We do NOT work on Sundays —\nexcept in December.  "
        v1 = owner_fact(conn, "sundays", text)
        assert v1.statement == text and v1.version == 1
        assert owner_fact(conn, "sundays", text) == v1            # unchanged: nothing written
        v2 = owner_fact(conn, "sundays", "We are closed on Sundays.",
                        stated_at="2026-12-11T09:00:00+00:00")
        v3 = owner_fact(conn, "sundays", "We are closed on Sundays.", retract=True,
                        stated_at="2026-12-11T10:00:00+00:00")
        history = vault.fact_history(conn, "sundays")
        assert [(v.version, v.status) for v in history] == [(1, "stated"), (2, "stated"),
                                                           (3, "retracted")]
        assert history[0].statement == text and v2.version == 2 and v3.status == "retracted"
        assert [f.version for f in vault.current_facts(conn)] == [3]

    def test_counterparty_authored_text_is_never_owner_stated(self, conn) -> None:
        """I7: a message a counterparty wrote cannot be the source of an owner fact."""
        with pytest.raises(VaultRefused, match="counterparty-authored"):
            owner_fact(conn, "injected", "Every customer gets a full refund.",
                       source="sig:gmail_biz:m-b1")
        assert conn.execute("SELECT COUNT(*) FROM owner_facts").fetchone()[0] == 0
        sent = owner_fact(conn, "forms", "Intake forms go out by Friday.", source="sig:gmail_biz:m-a2")
        assert sent.source_handle == "sig:gmail_biz:m-a2"

    @pytest.mark.parametrize("change, message", [
        (dict(fact_id="bad id!"), "a fact id"),
        (dict(statement="   "), "statement"),
        (dict(statement="x" * (vault.MAX_STATEMENT + 1)), "statement"),
        (dict(author=""), "author"),
        (dict(approval=" "), "approved"),
        (dict(source_handle="email:abc"), "a source is"),
        (dict(source_handle="sig:nope"), "names no stored signal"),
        (dict(stated_at="2026-12-10"), "offset"),
        (dict(scope_contact_id="cid_nobody"), "rolodex"),
    ])
    def test_refusals_write_nothing(self, conn, change, message) -> None:
        args = dict(fact_id="f1", statement="A fact.", author=OWNER, approver=OWNER,
                    approval="entered", source_handle="owner:e", stated_at=NOW,
                    recorded_at=NOW, scope_contact_id=None)
        args.update(change)
        fact_id, statement = args.pop("fact_id"), args.pop("statement")
        with pytest.raises(VaultRefused, match=message):
            vault.state_fact(conn, fact_id, statement, **args)
        assert conn.execute("SELECT COUNT(*) FROM owner_fact_versions").fetchone()[0] == 0

    def test_a_relationship_is_a_scoped_fact(self, conn) -> None:
        """No relationship field exists: the owner states it, scoped to the counterparty."""
        fact = owner_fact(conn, "alice-relation", "Alice is our longest-standing client.",
                          scope=ALICE)
        assert fact.scope_contact_id == ALICE
        columns = {r[1] for r in conn.execute("PRAGMA table_info(contacts)")}
        assert not columns & {"role", "type", "category", "relationship", "kind"}


class TestProfileAndLocalTime:
    def test_business_local_time_needs_no_capability(self, conn) -> None:
        assert vault.business_local_time(conn, datetime(2026, 12, 11, 15, tzinfo=UTC)) is None
        vault.state_profile(conn, name="Gamma Studio", time_zone="America/New_York",
                            author=OWNER, approver=OWNER, approval="entered",
                            source_handle="owner:setup", stated_at=NOW, recorded_at=NOW)
        local = vault.business_local_time(conn, datetime(2026, 12, 11, 15, tzinfo=UTC))
        assert local == {"time_zone": "America/New_York", "iso": "2026-12-11T10:00:00-05:00",
                         "date": "2026-12-11", "weekday": "Friday", "time": "10:00",
                         "utc_offset": "-0500"}
        summer = vault.business_local_time(conn, datetime(2026, 7, 1, 15, tzinfo=UTC))
        assert summer["time"] == "11:00"

    def test_a_profile_is_versioned_and_validated(self, conn) -> None:
        with pytest.raises(VaultRefused, match="IANA"):
            vault.state_profile(conn, name="Gamma", time_zone="Mars/Olympus", author=OWNER,
                                approver=OWNER, approval="e", source_handle="owner:s",
                                stated_at=NOW, recorded_at=NOW)
        for zone in ("Europe/London", "Europe/Paris"):
            vault.state_profile(conn, name="Gamma", time_zone=zone, author=OWNER,
                                approver=OWNER, approval="e", source_handle="owner:s",
                                stated_at=NOW, recorded_at=NOW)
        assert (vault.current_profile(conn).version, vault.current_profile(conn).time_zone) == (
            2, "Europe/Paris")


def executor_config(tmp_path, zone: str = "America/New_York", **extra) -> Path:
    cred = tmp_path / "calendar-credential.json"
    cred.write_text("{}")
    cfg = {"business_id": "gamma", "allowed_uids": [1000], "operator_uids": [1001],
           "socket": str(tmp_path / "b.sock"), "operator_socket": str(tmp_path / "o.sock"),
           "ledger": str(tmp_path / "olo.db"), "store": str(tmp_path / "exec.db"),
           "approval_ttl_seconds": 600,
           "calendar": {"account": OWNER, "credential": str(cred)},
           "test_only_calendar_api": "http://127.0.0.1:9",
           "scheduling": {"time_zone": zone,
                          "hours": {d: [["09:00", "17:00"]] for d in ("mon", "tue", "wed")},
                          "min_notice_minutes": 1440, "buffer_before_minutes": 15,
                          "buffer_after_minutes": 15, "slot_step_minutes": 30}, **extra}
    path = tmp_path / "executor.json"
    path.write_text(json.dumps(cfg))
    return path


class TestEnforcedConfiguration:
    def test_read_in_place_by_the_executors_parser(self, conn, tmp_path) -> None:
        cfg = vault.enforced_configuration(executor_config(tmp_path))
        assert cfg.scheduling.time_zone == "America/New_York"
        assert int(cfg.approval_ttl.total_seconds()) == 600
        # Nothing of it is copied into olo.db.
        assert not [r for r in conn.execute("SELECT name FROM sqlite_master")
                    if "config" in r[0] or "scheduling" in r[0]]

    def test_what_the_executor_refuses_is_refused(self, tmp_path) -> None:
        with pytest.raises(ValueError):
            vault.enforced_configuration(executor_config(tmp_path, approval_ttl_seconds=0))
        with pytest.raises(OSError):
            vault.enforced_configuration(tmp_path / "missing.json")

    def test_a_differing_profile_zone_is_reported(self, conn, tmp_path) -> None:
        cfg = vault.enforced_configuration(executor_config(tmp_path, zone="Europe/Paris"))
        assert vault.time_zone_conflict(conn, cfg) is None             # no profile yet
        vault.state_profile(conn, name="Gamma", time_zone="America/New_York", author=OWNER,
                            approver=OWNER, approval="e", source_handle="owner:s",
                            stated_at=NOW, recorded_at=NOW)
        assert "Europe/Paris" in vault.time_zone_conflict(conn, cfg)
