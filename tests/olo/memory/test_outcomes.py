"""Outcome records (olo.memory.outcomes): the full record and its de-identified rendering."""
from __future__ import annotations

import pytest

from olo.memory import outcomes
from olo.memory.outcomes import OutcomeRefused, business_statement, counterparty_text
from tests.olo.memory.world import ALICE, NOW, build

pytestmark = pytest.mark.not_integration

REASON = "Alice Archer asked for mornings, but Thursday 8am clashes with the school run."


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    yield c
    c.close()


def move(conn, oid="o1", **kw):
    args = dict(contact_id=ALICE, action_type="calendar.move",
                facets={"day_kind": "weekday", "local_time": "08:00", "notice": "next_day"},
                proposal="Move Alice Archer's consultation to Thursday 8:00 am",
                decision="rejected", result="not_executed", source_handle="sig:gmail_biz:m-a1",
                decided_at="2026-12-09T15:30:00+00:00", recorded_at=NOW, owner_reason=REASON)
    args.update(kw)
    return outcomes.record_outcome(conn, oid, **args)


def test_the_business_form_is_rendered_from_the_vocabulary_alone(conn) -> None:
    o = move(conn)
    text = business_statement(o)
    assert text == ("A proposed calendar move to a weekday 08:00 slot with next-day notice "
                    "was rejected by the owner.")
    for private in ("Alice", "Archer", "Thursday", "school", ALICE, "2026-12-09", "sig:"):
        assert private not in text


def test_the_counterparty_form_keeps_everything(conn) -> None:
    text = counterparty_text(move(conn))
    assert REASON in text and ALICE in text and "Thursday 8:00 am" in text
    assert "sig:gmail_biz:m-a1" in text


def test_amendment_and_result_are_fixed_sentences(conn) -> None:
    o = move(conn, decision="approved_after_edit", result="verified",
             amended_after_counterparty=True)
    assert business_statement(o).endswith(
        "was approved by the owner after an edit. It was executed and verified. "
        "It was amended after the counterparty responded.")


@pytest.mark.parametrize("change, message", [
    (dict(action_type="calendar.delete"), "unknown action type"),
    (dict(facets={"day_kind": "weekday", "local_time": "08:00"}), "declares the facets"),
    (dict(facets={"day_kind": "Thursday with Alice", "local_time": "08:00",
                  "notice": "next_day"}), "vocabulary"),
    (dict(facets={"day_kind": "weekday", "local_time": "8am", "notice": "next_day"}),
     "vocabulary"),
    (dict(decision="maybe"), "decision"),
    (dict(result="done"), "result"),
    (dict(source_handle="free text"), "stored signal or a provider-record version"),
    # NB3: a source the exact path cannot open, or another counterparty's, is refused.
    (dict(source_handle="proposal:p1"), "stored signal or a provider-record version"),
    (dict(source_handle="sig:no-such-message"), "no stored record"),
    (dict(source_handle="ledger:no-such-record:v1"), "no stored record"),
    (dict(source_handle="sig:gmail_biz:m-b1"), "its counterparty's"),
    (dict(contact_id="cid_nobody"), "rolodex"),
    (dict(decided_at="yesterday"), "decided_at"),
])
def test_refusals_write_nothing(conn, change, message) -> None:
    with pytest.raises(OutcomeRefused, match=message):
        move(conn, **change)
    assert conn.execute("SELECT COUNT(*) FROM outcome_records").fetchone()[0] == 0


def test_an_outcome_is_recorded_once(conn) -> None:
    first = move(conn)
    assert move(conn) == first
    with pytest.raises(OutcomeRefused, match="differently"):
        move(conn, decision="approved")


def test_a_provider_record_version_of_theirs_is_a_source(conn) -> None:
    from olo.memory.timeline import read_handle
    from tests.olo.memory.world import schedule
    rid = schedule(conn)
    o = move(conn, source_handle=f"ledger:{rid}:v2")
    assert read_handle(conn, o.source_handle)["verified"] is True


def test_a_record_gets_a_random_business_identifier_and_keeps_it(conn) -> None:
    import re
    move(conn)
    ref = conn.execute("SELECT business_ref FROM outcome_records WHERE id='o1'").fetchone()[0]
    assert re.fullmatch(r"[0-9a-f]{32}", ref)
    move(conn)                                           # the identical repeat
    assert [r[0] for r in conn.execute("SELECT business_ref FROM outcome_records")] == [ref]
    assert "business_ref" not in outcomes.Outcome.__dataclass_fields__


def test_records_written_before_the_identifier_existed_are_given_one(tmp_path) -> None:
    """B2 backfill: an outcome table without the column gains it, each existing record a
    distinct random identifier in the migration's transaction, and a rerun changes none."""
    import re
    import sqlite3

    from olo.memory.schema import migrate
    conn = sqlite3.connect(tmp_path / "old.db")
    conn.execute("""CREATE TABLE outcome_records (
        id TEXT NOT NULL PRIMARY KEY, contact_id TEXT NOT NULL, action_type TEXT NOT NULL,
        facets TEXT NOT NULL, proposal TEXT NOT NULL, decision TEXT NOT NULL,
        owner_reason TEXT NOT NULL DEFAULT '', result TEXT NOT NULL,
        amended_after_counterparty INTEGER NOT NULL DEFAULT 0, source_handle TEXT NOT NULL,
        decided_at TEXT NOT NULL, recorded_at TEXT NOT NULL)""")
    conn.execute("CREATE TABLE olo_bindings (name TEXT NOT NULL PRIMARY KEY, value TEXT NOT NULL,"
                 " bound_at TEXT NOT NULL)")
    for oid in ("o1", "o2", "o3"):
        conn.execute("INSERT INTO outcome_records VALUES (?, 'cid_x', 'message.reply', '{}', 'p',"
                     " 'approved', '', 'verified', 0, 'sig:m', ?, ?)", (oid, NOW, NOW))
    conn.commit()
    migrate(conn)
    refs = dict(conn.execute("SELECT id, business_ref FROM outcome_records").fetchall())
    assert len(set(refs.values())) == 3
    assert all(re.fullmatch(r"[0-9a-f]{32}", r) for r in refs.values())
    migrate(conn)
    assert dict(conn.execute("SELECT id, business_ref FROM outcome_records").fetchall()) == refs
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE outcome_records SET business_ref=? WHERE id='o2'", (refs["o1"],))
    conn.close()
