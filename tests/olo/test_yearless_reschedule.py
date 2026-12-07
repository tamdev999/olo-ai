"""The live December 21 → December 23 request that names no year (extraction contract 6).

A verified customer with an appointment on Monday, December 21, 2026 wrote a new email
(no thread), on December 7: *"Could we move my appointment from Monday, December 21 to
Wednesday, December 23 at 10:00 AM?"*.  The model answered proposed_date 2025-12-23: a
guessed year, which contract 5 only rejected although the send date settles it.  Contract
6 takes a year-less date's year from the send date, and a weekday written with it must
agree; a year the author wrote is never replaced.

The appointment comes from the real Calendar path; the email goes through the real Gmail
commitment stage into the same olo.db, with the model's answer scripted.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from olo import extractor, requeue
from olo.adapters.gmail_full import build_email_content_signal
from olo.store import connect
from tests.olo.test_calendar_commitments import ALICE, calendar, event
from tests.olo.test_live_reschedule_extraction import request
from tests.olo.test_s5_pipeline import SOURCE, Pipeline, _raw

pytestmark = pytest.mark.not_integration

APPOINTMENT = "mondayapt"
ASK = "Could we move my appointment from Monday, December 21 to Wednesday, December 23 at 10:00 AM?"
LIVE_BODY = f"Hi, something has come up on Monday. {ASK}\n\nThanks!"
PASSAGE = ASK.rstrip("?")

CONFIRMED_21 = ("business", "commit", "2026-12-21", None, None, True)
PENDING_23 = ("customer", "request_change", None, "2026-12-21", "2026-12-23", False)


def email(msg_id: str, body: str):
    raw = _raw(
        msg_id,
        sent=False,
        body=body,
        day=7,
        to=f"Sam <{ALICE}>",
        subject="Moving my appointment on December 21",
        thread=msg_id,
    )
    sent = datetime(2026, 12, 7, 3, 18, 40, tzinfo=UTC)
    raw["internalDate"] = str(int(sent.timestamp() * 1000))
    return build_email_content_signal(SOURCE, raw, "1")


class Business:
    def __init__(self, cal, tmp_path) -> None:
        cal.put(
            event(
                APPOINTMENT,
                "2026-12-21",
                updated="2026-12-06T20:35:00.000Z",
                guests=((ALICE, "needsAction"),),
                summary="Sam Apt",
            )
        )
        cal.run()
        self.cal = cal
        self.appointment = cal.commitment(APPOINTMENT)
        self.mail = Pipeline(tmp_path, routes={})
        assert self.mail.db == cal.db

    def receive(self, msg_id: str, body: str, reply: str) -> dict:
        self.mail.model.routes[body.splitlines()[0][:40]] = reply
        result = self.mail.run(email(msg_id, body), projection=False)
        assert result.status in ("succeeded", "partial"), result.error
        return self.mail.resolution()[f"c:{msg_id}"]

    def versions(self) -> list[tuple]:
        return [
            (
                v["actor_role"],
                v["action"],
                v["confirmed_date"],
                v["prior_confirmed_date"],
                v["proposed_date"],
                bool(v["is_confirmed"]),
            )
            for v in self.mail.versions(self.appointment)
        ]


@pytest.fixture()
def biz(tmp_path):
    with calendar(tmp_path) as cal:
        yield Business(cal, tmp_path)


@pytest.mark.parametrize("prior", ["2025-12-21", "2026-12-21"])
def test_the_models_guessed_year_gives_way_to_the_send_dates(biz, prior) -> None:
    row = biz.receive(
        "n1", LIVE_BODY, request(PASSAGE, proposed="2025-12-23", prior=prior)
    )
    assert (row["commitment_outcome"], row["commitment_id"]) == (
        "applied",
        biz.appointment,
    )
    assert biz.versions() == [CONFIRMED_21, PENDING_23]
    # The reason records which years the send date gave, beside what the ledger did.
    assert (
        "proposed_date 2025-12-23 -> 2026-12-23 (year from the send date 2026-12-07)"
        in (row["commitment_reason"])
    )
    assert ("prior_confirmed_date" in row["commitment_reason"]) is (
        prior == "2025-12-21"
    )


def test_the_rejected_live_email_re_queued_under_contract_6_is_applied(
    biz, monkeypatch
) -> None:
    reply = request(PASSAGE, proposed="2025-12-23", prior="2026-12-21")
    with (
        monkeypatch.context() as v5
    ):  # the live history: contract 5 did not resolve years
        v5.setattr(extractor, "EXTRACTION_VERSION", "5")
        v5.setattr(
            extractor, "_resolve_years", lambda dates, passage, reference: (dates, ())
        )
        row = biz.receive("n1", LIVE_BODY, reply)
    assert row["commitment_outcome"] == "rejected"
    assert "proposed_date=2025-12-23 is not stated" in row["commitment_reason"]
    assert biz.versions() == [CONFIRMED_21]

    conn = connect(biz.cal.db)
    requeue.requeue_rejected(conn, "c:n1", "2026-12-07T04:00:00Z", actor="olo_hs")
    conn.close()
    calls = len(biz.mail.model.calls)
    biz.mail.run(projection=False)
    row = biz.mail.resolution()["c:n1"]
    assert (row["commitment_outcome"], row["commitment_id"]) == (
        "applied",
        biz.appointment,
    )
    assert biz.versions() == [CONFIRMED_21, PENDING_23]
    assert len(biz.mail.model.calls) == calls + 1  # one fresh call under contract 6


@pytest.mark.parametrize(
    "body, reply, why",
    [
        # The weekday written with the date falls on no nearby December 23.
        (
            "Could we move my appointment from Monday, December 21 to Thursday, December 23 at 10am?",
            request(
                "Could we move my appointment from Monday, December 21 to Thursday, December 23 "
                "at 10am",
                proposed="2026-12-23",
                prior="2026-12-21",
            ),
            "proposed_date=2026-12-23 is not stated",
        ),
        # A year the author wrote is never replaced.
        (
            "Could we move my appointment from Monday, December 21 to December 23, 2027 at 10am?",
            request(
                "Could we move my appointment from Monday, December 21 to December 23, 2027 at 10am",
                proposed="2026-12-23",
                prior="2026-12-21",
            ),
            "proposed_date=2026-12-23 is not stated",
        ),
        # A date the email does not write is not invented from one it does.
        (
            LIVE_BODY,
            request(PASSAGE, proposed="2026-12-24", prior="2026-12-21"),
            "proposed_date=2026-12-24 is not stated",
        ),
    ],
)
def test_a_contradicted_stated_or_unwritten_date_is_still_rejected(
    biz, body, reply, why
) -> None:
    row = biz.receive("n1", body, reply)
    assert row["commitment_outcome"] == "rejected" and why in row["commitment_reason"]
    assert biz.versions() == [CONFIRMED_21]
