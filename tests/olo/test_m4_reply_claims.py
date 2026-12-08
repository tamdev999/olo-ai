"""A confirming reply promises nothing the approval does not do.

Approving a reschedule moves the Calendar event with ``sendUpdates=none`` (Google notifies no
one) and sends that one reply; nothing else is sent or done.  On 2026-12-08 the agent's reply to
a live reschedule said "The Google Calendar invitation for the new time is on its way to you",
and only the operator's review stopped it: the reply's check read its dates and times alone.

The check is a lexical backstop for the commonest false promises, not a reading of the reply's
meaning; the operator still reviews every reply.  The accepted replies below are the ones the
agent wrote for the live reschedules of 2026-12-06 to 2026-12-08, the customer's name and Meet
link replaced.
"""

from __future__ import annotations

import pytest

from olo.calendar_action import _reply_disagrees
from tests.olo import test_reschedule_executor as reschedule_world

world = reschedule_world.world

MEET = "https://meet.google.com/abc-defg-hij"
ASKED_AT = "2026-12-08T07:00:00Z"


def _move(old: str, new: str) -> dict:
    """A move of a 10:00-11:00 Eastern event from day *old* to day *new* (December 2026)."""
    return {
        "from": {"start": f"2026-12-{old}T10:00:00-05:00", "end": f"2026-12-{old}T11:00:00-05:00"},
        "to": {"start": f"2026-12-{new}T10:00:00-05:00", "end": f"2026-12-{new}T11:00:00-05:00"},
    }


# The reply proposed on 2026-12-08, refused here, as the operator refused it.
FALSE_INVITATION = (
    "Hi Sam,\n"
    "Thanks for letting us know. Your appointment has been moved from Tuesday, December 29 at"
    " 10:00 AM to Wednesday, December 30 at 10:00 AM (Eastern Time).\n"
    "The Google Calendar invitation for the new time is on its way to you, and the meeting link"
    " is unchanged.\n"
    "If anything changes, just reply to this email.\n"
    "Best regards,\nThe team"
)

CONFIRMED = (
    "Hi Sam,\nYour appointment has been moved from Tuesday, December 29 at 10:00 AM to"
    " Wednesday, December 30 at 10:00 AM (Eastern Time).\n"
)


@pytest.mark.parametrize("promise", [
    "You'll receive an updated calendar invite shortly.",
    "You should get an updated invitation from Google Calendar.",
    "Google Calendar will send you the updated invitation.",
    "We'll send you a reminder the day before.",
    "You will also receive a text reminder an hour before.",
    "A confirmation email will be sent separately.",
    "An updated invitation has been sent to your inbox.",
    "The new invite is being sent now.",
    "Our team will call you to confirm.",
    "I'll follow up with the meeting details.",
    "If anything changes, we'll notify you.",
    "The updated invite is headed your way.",
])
def test_a_reply_promising_what_the_approval_does_not_do_is_refused(promise) -> None:
    why = _reply_disagrees(CONFIRMED + promise, _move("29", "30"), ASKED_AT)
    assert "promises" in why and "Google notifies no one" in why, why


def test_the_false_invitation_reply_of_the_live_reschedule_is_refused() -> None:
    why = _reply_disagrees(FALSE_INVITATION, _move("29", "30"), ASKED_AT)
    assert "on its way" in why, why


# Each reply the agent wrote for a live reschedule and the operator approved (or would have).
ACCEPTED = [
    ("18", "21",
     "Hi,\nThanks for reaching out — that's no problem.\nYour appointment has been moved"
     " from Friday, December 18 to Monday, December 21 at 10:00 AM Eastern. It's still an hour"
     f" long, and the Google Meet link is the same: {MEET}\nIf that time no longer works for"
     " you, just reply and we'll find another slot.\nBest regards,\nThe team"),
    ("21", "23",
     "Hi,\nThanks for the note — that's no problem. Your appointment has been moved from"
     " Monday, December 21 to Wednesday, December 23 at 10:00 AM (Eastern Time).\nEverything"
     f" else stays the same, including the Google Meet link: {MEET}\nBest regards,"),
    ("23", "29",
     "Hi Sam,\nThanks for letting us know. No problem at all — we've moved your appointment"
     " from Wednesday, December 23 at 10:00 AM to Tuesday, December 29 at 10:00 AM.\nThe meeting"
     " details are unchanged, and you can still join at the same Google Meet link:"
     f" {MEET}\nIf that no longer works for you, just reply and we'll find another"
     " time.\nBest,\naccept"),
    ("29", "30",
     "Hi Sam,\nThanks for letting us know. Your appointment has been moved to Wednesday,"
     " December 30 at 10:00 AM (Eastern Time), instead of Tuesday, December 29.\nThe Google Meet"
     f" link is unchanged: {MEET}\nIf that slot no longer works for you, just reply to this"
     " email and we'll find another time.\nThanks,\nThe team"),
    ("29", "30",
     "Hi Sam,\nThanks for letting us know. Your appointment has been moved to Wednesday,"
     " December 30 at 10:00 AM Eastern Time.\nYou can join with the same Google Meet link as"
     f" before: {MEET}\nIf that time no longer works, just reply to this email and we'll find"
     " another time.\nThanks"),
]


@pytest.mark.parametrize("old, new, body", ACCEPTED)
def test_the_replies_approved_for_live_reschedules_are_still_accepted(old, new, body) -> None:
    assert _reply_disagrees(body, _move(old, new), ASKED_AT) == ""


@pytest.mark.parametrize("sentence", [
    "No separate invitation will be sent; this email is your confirmation.",
    "Google won't send you a separate invitation.",
    "You will not receive a calendar update from Google.",
    "Please reply to this email or call us if you need to change it.",
    "Feel free to text or email us with any questions.",
    "Let us know if you have any questions.",
    "As a reminder, the meeting link is unchanged.",
    "We look forward to seeing you then.",
])
def test_true_statements_and_instructions_to_the_customer_are_accepted(sentence) -> None:
    assert _reply_disagrees(CONFIRMED + sentence, _move("29", "30"), ASKED_AT) == ""


@pytest.mark.platforms("linux")
def test_the_executor_records_neither_half_of_a_reschedule_whose_reply_promises_more(
        world) -> None:
    refused = world.reschedule(
        f"{reschedule_world.BODY} The Google Calendar invitation for the new time is on its"
        " way to you.")
    assert not refused["ok"] and "on its way" in refused["error"], refused
    assert world.ex.db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
