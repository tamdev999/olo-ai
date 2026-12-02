"""Nothing a customer, the ledger or the executor puts in a field can control the operator's
terminal (independent audit V8).

Before the fix, ``olo-operator`` escaped the recipient, subject and body only: the commitment's
business key (taken from a customer's email or calendar data), the context values, the outcome,
the history's details and the executor's error messages reached the terminal raw, so ANSI
sequences and bidirectional overrides could recolour, clear or reorder what the operator reads
just before typing the passphrase.  Now every line goes through one function.
"""

from __future__ import annotations

import unicodedata

import pytest

from olo.executor import operator as op

INVISIBLE = {"Cc", "Cf", "Co", "Cn", "Zl", "Zp"}
#: ESC sequences (colour, clear screen, window title), CR, bidi override and isolate,
#: zero-width space, line separator, NEL, and a newline forging an operator-looking line.
HOSTILE = (
    "\x1b[31mRED\x1b[2J\x1b]0;title\x07\r\u202eevil\u2066\u200b\u2028\x85"
    "\nTo          mallory@evil.test"
)


def _rv(**over) -> dict:
    """A request as the executor returns it (Neon's reproduction's shape)."""
    action = {
        "business_id": "acme",
        "commitment_id": "00000000-0000-0000-0000-000000000001",
        "basis": "c" * 64,
        "recipient": "alice@example.com",
        "subject": "Re: meeting",
        "body": "OK",
        "thread_id": "",
        "request_id": "req_" + "a" * 32,
    }
    context = {
        "customer": "cid_" + "1" * 20,
        "commitment": "MTG\x1b[31mFAKE\u202e",
        "type": "meeting",
        "status": "reschedule_pending",
        "in_force": "2026-12-10",
        "requested": "2026-12-12",
        "requested_start": None,
        "requested_by": "customer",
        "requested_at": "2026-12-01",
        "confirmed_version": 1,
        "latest_version": 2,
        "pending_reschedule": True,
        "basis": "c" * 64,
        "recipient": "alice@example.com",
    }
    rv = {
        "request_id": action["request_id"],
        "state": "proposed",
        "created_at": "2026-12-01",
        "action_hash": "b" * 64,
        "result": None,
        "ledger_current": True,
        "action": action,
        "context": context,
        "history": [],
    }
    for key, value in over.items():
        target = (
            rv["context"] if key in context else rv["action"] if key in action else rv
        )
        target[key] = value
    return rv


def _clean(text: str) -> None:
    bad = [
        hex(ord(c)) for c in text if c != "\n" and unicodedata.category(c) in INVISIBLE
    ]
    assert bad == [], bad


def test_neons_reproduction_reaches_the_terminal_escaped(capsys) -> None:
    op.show(_rv())
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\u202e" not in out
    assert "MTG\\u{001b}[31mFAKE\\u{202e}" in out


@pytest.mark.parametrize(
    "field",
    [
        "commitment",
        "type",
        "status",
        "in_force",
        "requested",
        "requested_by",
        "requested_at",
        "customer",
        "result",
        "recipient",
        "subject",
        "business_id",
        "thread_id",
        "state",
        "created_at",
        "action_hash",
        "request_id",
    ],
)
def test_no_field_of_a_request_can_control_the_terminal(capsys, field: str) -> None:
    op.show(_rv(**{field: HOSTILE}))
    out = capsys.readouterr().out
    _clean(out)
    assert sum(line.startswith("To          ") for line in out.splitlines()) == 1


def test_a_changed_address_or_an_unreadable_ledger_is_shown_escaped(capsys) -> None:
    rv = _rv()
    rv["context"]["recipient"] = HOSTILE
    op.show(rv)
    rv = _rv()
    rv["context"], rv["ledger_error"] = None, HOSTILE
    op.show(rv)
    _clean(capsys.readouterr().out)


def test_status_pending_and_refusals_are_shown_escaped(capsys) -> None:
    class Session:
        business_id = "acme"

        def review(self, request_id):
            return _rv(
                result=HOSTILE,
                approved_by=HOSTILE,
                history=[
                    {
                        "at": "t",
                        "event": "executed",
                        "actor": HOSTILE,
                        "detail": HOSTILE,
                    }
                ],
            )

        def call(self, payload):
            return {
                "requests": [_rv(recipient=HOSTILE, subject=HOSTILE, state=HOSTILE)]
            }

    class Args:
        request_id = "req_" + "a" * 32

    op._status(Session(), Args())
    op._pending(Session(), Args())
    with pytest.raises(SystemExit):
        op._fail("refused", HOSTILE)
    captured = capsys.readouterr()
    _clean(captured.out)
    _clean(captured.err)
    assert "\\u{001b}" in captured.out and "\\u{001b}" in captured.err


def test_the_drafts_layout_stays_and_its_invisible_characters_are_counted(
    capsys,
) -> None:
    op.show(_rv(body="Line one\nLine\ttwo\r\nLine \u200bthree", subject="Re:\u202eok"))
    out = capsys.readouterr().out
    assert "  | Line one\n" in out
    assert "  | Line\\u{0009}two\\u{000d}\n" in out
    assert "  | Line \\u{200b}three\n" in out
    assert "Subject     Re:\\u{202e}ok\n" in out
    assert "WARNING     4 invisible or formatting character(s)" in out


def test_typed_escape_text_is_not_mistaken_for_an_escaped_character(capsys) -> None:
    op.show(_rv(body="price \\u{200b} 10"))
    out = capsys.readouterr().out
    assert "  | price \\\\u{200b} 10\n" in out and "WARNING" not in out
