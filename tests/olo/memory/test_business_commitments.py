"""Business commitments (olo.memory.business_commitments): store and validation only (X1)."""
from __future__ import annotations

import pytest

from olo.memory.business_commitments import (
    CommitmentRefused,
    commitment_history,
    commitments_of,
    record_commitment,
)
from tests.olo.memory.world import ALICE, BOB, NOW, build

pytestmark = pytest.mark.not_integration


@pytest.fixture
def conn(tmp_path):
    c = build(tmp_path)
    yield c
    c.close()


def promise(conn, **kw):
    args = dict(contact_id=ALICE, promise="Send the intake form", status="open",
                source_handle="sig:gmail_biz:m-a2", derived_by="test fixture", recorded_at=NOW,
                due_at="2026-12-04T17:00:00-05:00")
    args.update(kw)
    return record_commitment(conn, "bc1", **args)


def test_production_holds_none(tmp_path) -> None:
    """No writer exists before X2: a fresh business has no commitment."""
    conn = build(tmp_path)
    assert commitments_of(conn) == []
    conn.close()


def test_a_correction_is_a_new_version(conn) -> None:
    v1 = promise(conn)
    assert promise(conn) == v1                     # a repeat writes nothing
    v2 = promise(conn, due_at="2026-12-05T17:00:00-05:00")
    v3 = promise(conn, due_at="2026-12-05T17:00:00-05:00", status="fulfilled")
    assert [(v.version, v.status, v.due_at) for v in commitment_history(conn, "bc1")] == [
        (1, "open", "2026-12-04T17:00:00-05:00"), (2, "open", "2026-12-05T17:00:00-05:00"),
        (3, "fulfilled", "2026-12-05T17:00:00-05:00")]
    assert v2.provenance == v3.provenance == "derived"
    assert [c.status for c in commitments_of(conn, ALICE)] == ["fulfilled"]
    assert commitments_of(conn, BOB) == []


@pytest.mark.parametrize("change, message", [
    (dict(source_handle="sig:gmail_biz:m-a1"), "business-side"),          # Alice wrote it
    (dict(source_handle="sig:gmail_biz:m-b2"), "this counterparty"),       # the business wrote to Bob
    (dict(source_handle="owner:x"), "sig:"),
    (dict(contact_id="cid_nobody"), "rolodex"),
    (dict(status="pending"), "status"),
    (dict(promise=" "), "promise"),
    (dict(due_at="Friday"), "due_at"),
    (dict(derived_by=""), "derived"),
])
def test_refusals_write_nothing(conn, change, message) -> None:
    with pytest.raises(CommitmentRefused, match=message):
        promise(conn, **change)
    assert conn.execute("SELECT COUNT(*) FROM business_commitment_versions").fetchone()[0] == 0


def test_the_counterparty_does_not_change(conn) -> None:
    promise(conn)
    with pytest.raises(CommitmentRefused, match="does not change"):
        promise(conn, contact_id=BOB, source_handle="sig:gmail_biz:m-b2")
