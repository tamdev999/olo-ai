"""A customer's words never become the business's confirmation because of how the source was
formatted (independent audit V7).

Before the fix:
- in an HTML reply, the quote was found by pairing ``<blockquote>`` with the first
  ``</blockquote>``, so with a nested quote the outer quote's remaining text came out unquoted,
  as the business's own words;
- in a call transcript, ``agent:`` anywhere ("the travel agent: confirmed …") started an Agent
  turn, and a phrase said twice was attributed to whoever said it first.

Independent audit N7 (reproduced on c5ed2b21):
- ``<div id=divRplyFwdMsg>`` (Outlook's quote container, its attribute unquoted) was not seen as
  a quote, so the quoted customer's confirmation came out as the business's words;
- "Customer: I called yesterday. Agent: I confirm …" on one line made the second sentence the
  business's.  On one line that text is the same whether the agent spoke or the customer said
  it, so only a line starting with ``Agent:`` gives words to the business now: a one-line
  transcript's agent confirmation is no longer recorded (refused as unattributable).

Each case runs the real worker (``run_source``): signal content, extraction with a scripted model
reply, then the ledger.  The model is told to find a business commitment in the customer's words;
the pipeline must refuse to record one.
"""

from __future__ import annotations

import base64
from datetime import UTC, datetime

import pytest

from olo.adapters import FetchBatch
from olo.adapters.gmail_full import build_email_content_signal
from olo.extractor import _find_speaker_for_passage
from olo.signals import NormalizedSignal
from olo.store import connect
from tests.olo.test_s5_pipeline import ALICE, OWNER, Model, answer

pytestmark = pytest.mark.not_integration

CONFIRM = "Confirmed ORD-9 for 2026-07-01"
CONFIRM_REPLY = answer("commit", CONFIRM, key="ORD-9", confirmed="2026-07-01")


class Source:
    def __init__(self, source: str) -> None:
        self.source, self.queue, self.n = source, [], 0

    def fetch(self, cursor, *, limit):
        batch, self.queue = self.queue, []
        self.n += 1
        return FetchBatch(
            signals=tuple(batch), has_more=False, next_cursor=f"c{self.n}"
        )


def _run(tmp_path, signal, routes: dict[str, str]) -> dict:
    from olo.commitments import CommitmentStageConfig
    from olo.runner import run_source

    src = Source(signal.source)
    src.queue.append(signal)
    db = tmp_path / "olo.db"
    r = run_source(
        src, db_path=db, commitment=CommitmentStageConfig(model_fn=Model(routes))
    )
    assert r.status == "succeeded", r.error
    conn = connect(db)
    try:
        res = conn.execute(
            "SELECT commitment_outcome FROM signal_resolution"
        ).fetchone()
        versions = [
            dict(v)
            for v in conn.execute(
                "SELECT v.actor_role, v.is_confirmed, v.confirmed_date FROM commitment_versions v"
            )
        ]
    finally:
        conn.close()
    return {"outcome": res[0] if res else None, "versions": versions}


def _business_confirmed(seen: dict) -> list[dict]:
    return [
        v
        for v in seen["versions"]
        if v["actor_role"] == "business" and v["is_confirmed"]
    ]


# ── HTML email: the business's reply, quoting the customer ───────────────────


def _sent_html(html: str) -> NormalizedSignal:
    data = base64.urlsafe_b64encode(html.encode()).decode().rstrip("=")
    raw = {
        "id": "m1",
        "threadId": "t1",
        "historyId": "1",
        "labelIds": ["SENT"],
        "internalDate": str(
            int(datetime(2026, 6, 20, 9, tzinfo=UTC).timestamp() * 1000)
        ),
        "sizeEstimate": 100,
        "payload": {
            "mimeType": "text/html",
            "filename": "",
            "partId": "",
            "headers": [
                {"name": "From", "value": OWNER},
                {"name": "To", "value": ALICE},
                {"name": "Subject", "value": "Re: ORD-9"},
                {"name": "Message-ID", "value": "<m1@m>"},
                {"name": "Content-Type", "value": "text/html; charset=UTF-8"},
            ],
            "body": {"size": len(html), "data": data},
        },
    }
    return build_email_content_signal("gmail_biz", raw, "1")


@pytest.mark.parametrize(
    "html",
    [
        # Neon's reproduction: a nested quote with the customer's words after the inner one.
        "Thanks, checking now.<blockquote>On Mon Alice wrote:<blockquote>prev</blockquote>"
        f"{CONFIRM}.</blockquote>",
        # Three levels deep.
        "Thanks.<blockquote>Alice wrote:<blockquote>x<blockquote>y</blockquote>z</blockquote>"
        f"{CONFIRM}.</blockquote>",
        # A stray close tag inside the quoted customer message ends no quote.
        f"Thanks.<blockquote>Alice wrote:<br>see below</blockquote></blockquote>{CONFIRM}.",
        # Upper case, attributes, a Gmail container holding a nested quote.
        f'Thanks.<BLOCKQUOTE style="x"><div>a</div><blockquote>b</blockquote>{CONFIRM}.</BLOCKQUOTE>',
        '<div dir="ltr">Thanks.</div><div class="gmail_quote"><blockquote class="gmail_quote">'
        f"<blockquote>b</blockquote>{CONFIRM}.</blockquote></div>",
        # N7: quote containers with unquoted or spaced attribute values.
        f"Thanks, checking.<div id=divRplyFwdMsg>Alice wrote: {CONFIRM}.</div>",
        f"Thanks.<div class=gmail_quote>On Mon Alice wrote: {CONFIRM}.</div>",
        f"Thanks.<div ID = 'appendonsend'></div><div>Alice: {CONFIRM}.</div>",
        f'Thanks.<hr><div id=divRplyFwdMsg dir="ltr"><b>From:</b> Alice</div><div>{CONFIRM}.</div>',
        # Outlook desktop (Word HTML): no container, a header block in the text.
        '<div class=WordSection1><p class=MsoNormal>Thanks.</p><div style="border:none;'
        'border-top:solid #E1E1E1 1.0pt"><p class=MsoNormal><b>From:</b> Alice Smith '
        "&lt;alice@customer.test&gt;<br><b>Sent:</b> Monday, June 15, 2026 9:00 AM<br>"
        "<b>To:</b> Owner<br><b>Subject:</b> ORD-9</p></div>"
        f"<p class=MsoNormal>{CONFIRM}.</p></div>",
    ],
)
def test_quoted_customer_text_never_becomes_a_business_confirmation(
    tmp_path, html
) -> None:
    seen = _run(tmp_path, _sent_html(html), {CONFIRM: CONFIRM_REPLY})
    assert _business_confirmed(seen) == [] and seen["versions"] == []
    assert seen["outcome"] != "applied"


def test_the_business_confirmation_above_the_quote_is_still_recorded(tmp_path) -> None:
    html = (
        f"<div>{CONFIRM}.</div><blockquote>Alice wrote:<blockquote>can you do July?"
        "</blockquote>please confirm</blockquote>"
    )
    seen = _run(tmp_path, _sent_html(html), {CONFIRM: CONFIRM_REPLY})
    assert seen["outcome"] == "applied"
    assert [
        (v["actor_role"], v["is_confirmed"], v["confirmed_date"])
        for v in seen["versions"]
    ] == [("business", 1, "2026-07-01")]


def test_the_confirmation_above_an_unquoted_outlook_container_is_still_recorded(
    tmp_path,
) -> None:
    html = f"<div>{CONFIRM}.</div><div id=divRplyFwdMsg>Alice wrote: can you do July?</div>"
    seen = _run(tmp_path, _sent_html(html), {CONFIRM: CONFIRM_REPLY})
    assert seen["outcome"] == "applied"
    assert [(v["actor_role"], v["is_confirmed"]) for v in seen["versions"]] == [
        ("business", 1)
    ]


def test_a_confirmation_written_below_a_quote_is_not_taken_as_authored(
    tmp_path,
) -> None:
    """The cost of not pairing quote tags: an inline reply under the quote loses authority
    (it is not recorded), never the other way round."""
    html = f"<blockquote>Alice wrote: can you do July?</blockquote>{CONFIRM}."
    seen = _run(tmp_path, _sent_html(html), {CONFIRM: CONFIRM_REPLY})
    assert seen["versions"] == []


# ── Call transcripts ──────────────────────────────────────────────────────────

PASSAGE = "confirmed delivery for ORD-7 on 2026-08-01"
COMMIT_7 = answer("commit", PASSAGE, key="ORD-7", confirmed="2026-08-01")


def _call(transcript: str, direction: str = "inbound") -> NormalizedSignal:
    return NormalizedSignal(
        source="calls_biz",
        external_id="call1",
        kind="call.transcript",
        occurred_at=datetime(2026, 7, 1, 10, tzinfo=UTC),
        subject=None,
        payload={
            "direction": direction,
            "transcript": transcript,
            "phone": "+15551234567",
        },
    )


@pytest.mark.parametrize(
    "transcript",
    [
        # Neon's reproduction.
        f"Customer: The travel agent: {PASSAGE}.",
        f"Customer: My travel Agent: {PASSAGE}.",
        # One turn per line; a second label inside the customer's line may be a missed line break,
        # or the customer's words.
        f"Agent: Hello.\nCustomer: Sure. Agent: {PASSAGE}.\nAgent: Thanks.",
        # The phrase is said by both: attributing it to the first speaker is a guess.
        f"Agent: You said {PASSAGE}?\nCustomer: Yes, {PASSAGE}.",
        # N7, Neon's reproduction: one line, the customer's words or the agent's turn.
        f"Customer: I called yesterday. Agent: I {PASSAGE}.",
        # The one-line forms audit task 1 still recorded: the same text either way.
        f"Customer: When does it arrive? Agent: I {PASSAGE}. Customer: Thanks.",
        f'Customer: "When?" Agent: I {PASSAGE}.',
    ],
)
def test_a_customers_words_are_never_attributed_to_the_business(
    tmp_path, transcript
) -> None:
    seen = _run(tmp_path, _call(transcript), {PASSAGE: COMMIT_7})
    assert _business_confirmed(seen) == []


@pytest.mark.parametrize(
    "transcript",
    [
        f"Customer: When does it arrive?\nAgent: I {PASSAGE}.",
        f"Customer: When?\r\nAgent: I {PASSAGE}.\r\nCustomer: Thanks.",
        # One line, but the agent's turn is the line's own start.
        f"Agent: I {PASSAGE}. Customer: Thanks.",
    ],
)
def test_the_business_agents_confirmation_is_still_recorded(
    tmp_path, transcript
) -> None:
    seen = _run(tmp_path, _call(transcript), {PASSAGE: COMMIT_7})
    assert seen["outcome"] == "applied"
    assert [(v["actor_role"], v["is_confirmed"]) for v in seen["versions"]] == [
        ("business", 1)
    ]


@pytest.mark.parametrize(
    "transcript, passage, expected",
    [
        ("Customer: The travel agent: confirmed it.", "confirmed it", "customer"),
        (
            "Agent: Hi.\nCustomer: please confirm\nAgent: delivery on 2026-08-01",
            "please confirm\nAgent: delivery",
            None,
        ),  # crosses a turn
        ("Agent: on 2026-08-01.\nCustomer: on 2026-08-01.", "on 2026-08-01", None),
        (
            "Agent: on 2026-08-01.\nAgent: yes, on 2026-08-01.",
            "on 2026-08-01",
            "business",
        ),
        (
            "Agent: Fine.\nCustomer: ok. Agent: done.",
            "done",
            None,
        ),  # label inside a line
        ("Agent: Fine.\nCustomer: ok. Customer: done.", "done", "customer"),
        (
            "Agent: Fine. Customer: ok. Agent: done.",
            "done",
            None,
        ),  # one line: the second "Agent:" may be the customer's words (N7)
        ("Agent: done. Customer: ok.", "done", "business"),  # the line's own start
        ("Agent: Fine. Customer: ok, done.", "ok, done", "customer"),
        ("Preamble on 2026-08-01.\nAgent: Hello.", "Preamble on 2026-08-01", None),
    ],
)
def test_speaker_attribution_needs_every_reading_to_agree(
    transcript, passage, expected
) -> None:
    assert _find_speaker_for_passage(transcript, passage) == expected
