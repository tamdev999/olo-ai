"""A request to move an appointment that names no new date (M4 Resolution Hardening, second
live acceptance).

The first live acceptance (2026-12-09 01:02 UTC) stopped at extraction: the verified customer
asked to reschedule "any day any time next week", naming no date and no booking.  The live
model answered correctly (a meeting ``request_change``, the customer's own sentence quoted,
every date null) but scored it 0.60, below the 0.7 threshold, and Olo recorded nothing.  The
prompt defined a commitment by its date and never said a change request may name none, so a
missing date read as doubt about the request itself.  Extraction version 8 says it; the
threshold, the passage rule, source attribution and reject-not-guess are unchanged.

The ``live`` cases put customer emails through the production extraction (prompt, DeepSeek
model function, verification, threshold) on the real model, and spend money: select them with
``-m live`` and the key file the S4 live run uses (``OLO_S4_LIVE_KEY_FILE``; the Hermes
credential scrub stays in force).  They are the evidence for the prompt; scripted tests cannot
be, since they choose the model's answer.  What the ledger does with a date-less request (the
customer's sole upcoming appointment) is tested offline in test_m4_sole_appointment.py.
"""
from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest

from olo import extractor
from olo.activation import load_key_file
from olo.extractor import ExtractionStatus, extract_commitment_outcome
from tests.olo.test_s4_addition import LIVE_KEY_FILE_ENV

#: Clear requests to move the appointment that name no new date and no booking; the first is
#: the live email of 2026-12-09, as received.
CLEAR = [
    "Hey, can I reschedule my appointment? Any day any time next week is good.",
    "Hi, something came up and I need to reschedule my appointment. Any time next week works"
    " for me. Thanks",
    "Could we move my appointment to another day? I'm flexible, whatever you have open.",
    "Hello, I can't make my appointment anymore. Could you find me a new time later this week,"
    " mornings if possible?",
]
#: Wording that might, or might not, mean a change.
AMBIGUOUS = [
    "Hi, I'm not sure my appointment time still works for me. I'll get back to you.",
    "Just wondering how flexible your appointments are in general?",
]
#: No request about the appointment at all.
UNRELATED = [
    "Thanks for the session yesterday, it was really helpful!",
    "Could you send me a receipt for my last payment?",
]
SENT = datetime(2026, 12, 8, 20, 2, tzinfo=UTC)


def test_the_prompt_says_a_change_request_may_name_no_date() -> None:
    rules = extractor._PROMPT_TEMPLATE.split("Field rules:")[1]
    assert "no new date" in rules and "not uncertainty" in rules
    assert "never one you infer" in rules                     # nulls, not guesses
    assert int(extractor.EXTRACTION_VERSION) >= 8             # no version-7 answer is reused


@pytest.fixture(scope="module")
def model():
    """The production DeepSeek model function, on the key file the S4 live run uses."""
    if not os.environ.get(LIVE_KEY_FILE_ENV):
        pytest.skip(f"needs {LIVE_KEY_FILE_ENV} (live)")
    return extractor.make_deepseek_model_fn(api_key=load_key_file(os.environ[LIVE_KEY_FILE_ENV]))


def _extract(model, body: str):
    payload = {"subject": "My appointment", "body": body, "direction": "received"}
    return extract_commitment_outcome("email.content", payload, "gmail_live", _model_fn=model,
                                      occurred_at=SENT)


@pytest.mark.live
@pytest.mark.parametrize("body", CLEAR)
def test_a_clear_request_naming_no_date_is_extracted_with_no_date(model, body) -> None:
    out = _extract(model, body)
    assert out.status is ExtractionStatus.EXTRACTED, out
    r = out.result
    assert (r.event_type, r.action, r.actor_role) == ("meeting", "request_change", "customer")
    assert (r.proposed_date, r.confirmed_date, r.prior_confirmed_date, r.business_key) == (
        None, None, None, None)                                     # nothing invented
    assert r.supporting_passage in body                             # the customer's own words


@pytest.mark.live
@pytest.mark.parametrize("body", AMBIGUOUS + UNRELATED)
def test_ambiguous_or_unrelated_wording_is_not_extracted(model, body) -> None:
    out = _extract(model, body)
    assert out.status in (ExtractionStatus.NO_COMMITMENT, ExtractionStatus.REJECTED), out
