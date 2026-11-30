"""The loopback fake Google server against real Google response shapes (pre-M4 D).

``google_api_shapes.json`` holds the key/type schemas (no values) of the
responses the M3 Workstream A live acceptance recorded from Google.  Every
field the fake returns must exist, with the same JSON type, somewhere in a
real response at the same path: a fake that invents a field or changes a
type lets the adapters be tested against an API that does not exist.  The
recorder kept the first element of each list only, so inside a list a field
the samples never show is not reported (it may sit in a later element);
fields they do show must keep their type.  The invitation message itself is
a sanitized real response (gmail_fixtures.google_invitation) and must be
served unchanged.

Behaviour observed live and pinned here as well:
* messages.list leaves Spam and Trash out unless ``includeSpamTrash=true``
  (a cross-account message filed in Spam, 2026-11-30);
* a Google invitation's calendar parts come back by ``attachmentId`` alone
  and ``attachments.get`` returns ``{size, data}``;
* the calendar authority probe's event copies (tests/olo/google_probe_shapes).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.olo import gmail_fixtures as gf
from tests.olo import google_probe_shapes as probe
from tests.olo.fake_google import FakeGoogleServer

pytestmark = pytest.mark.not_integration

SHAPES = json.loads((Path(__file__).parent / "google_api_shapes.json").read_text(encoding="utf-8"))
OWNER = "owner@biz.example"
ALICE = "alice@customer.example"


def _merge(a, b):
    """Union of two recorded schemas.  An object is a dict, a list is
    ``{"item": schema, "list": n}``, a scalar a type name ("str", "int",
    "enum:<value>"); a field recorded as an object in one response and a
    scalar in another keeps both (the scalar kinds under ``"__scalar__"``)."""
    if a is None or b is None:
        return a if b is None else b
    if isinstance(a, dict) and isinstance(b, dict):
        if "item" in a and "list" in a and "item" in b:
            return {"item": _merge(a["item"], b["item"]), "list": 0}
        return {k: _merge(a.get(k), b.get(k)) for k in {*a, *b}}
    if isinstance(a, dict) or isinstance(b, dict):
        obj, scalar = (a, b) if isinstance(a, dict) else (b, a)
        return {**obj, "__scalar__": _merge(obj.get("__scalar__"), scalar)}
    return set(a if isinstance(a, set) else {a}) | set(b if isinstance(b, set) else {b})


def _real(endpoint: str):
    merged = None
    for sample in SHAPES[endpoint]:
        merged = _merge(merged, sample)
    return merged


def _kind(value) -> str:
    return {bool: "bool", int: "int", float: "float", str: "str"}.get(type(value), type(value).__name__)


def _differences(fake, real, path: str = "", in_list: bool = False) -> list[str]:
    """Fields the fake returns that no real response has (or with another type)."""
    if real is None:
        return [] if in_list else [f"{path or '/'}: never in a real response"]
    if isinstance(fake, dict):
        if not isinstance(real, dict) or ("item" in real and "list" in real):
            return [f"{path}: object where Google returned {real}"]
        return [d for k, v in fake.items()
                for d in _differences(v, real.get(k), f"{path}/{k}", in_list)]
    if isinstance(fake, list):
        if not (isinstance(real, dict) and "item" in real):
            return [f"{path}: list where Google returned {real}"]
        return [d for v in fake for d in _differences(v, real["item"], f"{path}[]", True)]
    if isinstance(real, dict):
        real = real.get("__scalar__")
        if real is None:
            return [f"{path}: {_kind(fake)} where Google returned an object"]
    kinds = {"str" if k.startswith("enum:") else k for k in (real if isinstance(real, set) else {real})}
    return [] if _kind(fake) in kinds else [f"{path}: {_kind(fake)} where Google returned {sorted(kinds)}"]


@pytest.fixture()
def google():
    from olo.google.http import GoogleClient
    with FakeGoogleServer(email=OWNER) as fake:
        client = GoogleClient(fake.make_credentials("biz", gmail_readonly=True))
        client._access_token = fake.tokens.access_token
        ics = gf.google_ics("probe@google.com")
        payload = gf.with_headers(gf.google_invitation("Alice has invited you.", ics),
                                  gf.message_headers(frm=f"Alice <{ALICE}>", to=f"Owner <{OWNER}>",
                                                     subject="Invitation", msg_id="m1"))
        fake.gmail.add_message("m1", labels=["INBOX", "UNREAD"], payload=payload,
                               subject="Invitation", from_=ALICE, to=OWNER)
        fake.gmail.attachments[("m1", "att-cal")] = ics
        fake.calendar.put_event(probe.ACCEPTED)
        yield fake, client


@pytest.mark.parametrize("endpoint, base, path, params", [
    ("gmail GET /users/me/messages/{id}", "gmail", "/users/me/messages/m1", [("format", "full")]),
    ("gmail GET /users/me/messages/{id}", "gmail", "/users/me/messages/m1",
     [("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Subject")]),
    ("gmail GET /users/me/messages/{id}/attachments/{id}", "gmail",
     "/users/me/messages/m1/attachments/att-cal", []),
    ("gmail GET /users/me/profile", "gmail", "/users/me/profile", []),
    ("calendar GET /users/me/calendarList", "calendar", "/users/me/calendarList", []),
])
def test_the_fake_returns_only_fields_google_returns(google, endpoint, base, path, params) -> None:
    _, client = google
    got = client.get_json(base, path, params)
    assert got, endpoint
    assert _differences(got, _real(endpoint)) == []


def test_the_invitation_is_served_exactly_as_google_returned_it(google) -> None:
    fake, client = google
    got = client.get_message_full("m1")
    assert got["payload"] == fake.gmail.messages["m1"].payload
    cal = got["payload"]["parts"][0]["parts"][2]
    assert set(cal["body"]) == {"attachmentId", "size"}      # never inline data
    att = client.get_attachment("m1", cal["body"]["attachmentId"])
    assert set(att) == {"data", "size"}


def test_history_and_event_list_envelopes_match_google(google) -> None:
    fake, client = google
    start = client.get_json("gmail", "/users/me/profile", [])["historyId"]
    # The recorded history samples are message additions (no label changes).
    fake.gmail.add_message("m2", labels=["INBOX"], subject="Next", from_=ALICE, to=OWNER)
    history = client.get_json("gmail", "/users/me/history", [("startHistoryId", start)])
    assert _differences(history, _real("gmail GET /users/me/history")) == []
    events = client.get_json("calendar", "/calendars/primary/events", [("singleEvents", "false")])
    envelope = {k: v for k, v in events.items() if k != "items"}
    assert _differences(envelope, _real("calendar GET /calendars/{id}/events")) == []
    [item] = events["items"]
    # The probe's real event copy is served with its own keys and content
    # (the fake assigns its own etag and htmlLink, as Google does).
    assert set(item) == set(probe.ACCEPTED)
    own = ("etag", "htmlLink")
    assert {k: v for k, v in item.items() if k not in own} == {
        k: v for k, v in probe.ACCEPTED.items() if k not in own}


def test_messages_list_leaves_spam_and_trash_out_by_default(google) -> None:
    fake, client = google
    fake.gmail.add_message("spam1", labels=["SPAM", "UNREAD"], subject="Hi", from_=ALICE, to=OWNER)
    fake.gmail.add_message("trash1", labels=["TRASH"], subject="Old", from_=ALICE, to=OWNER)
    ids = lambda params: {m["id"] for m in client.list_messages(params).get("messages", [])}
    assert ids([("maxResults", "50")]) == {"m1"}
    assert ids([("maxResults", "50"), ("includeSpamTrash", "false")]) == {"m1"}
    assert ids([("maxResults", "50"), ("includeSpamTrash", "true")]) == {"m1", "spam1", "trash1"}


def test_the_shapes_fixture_holds_no_personal_data_or_credentials() -> None:
    import re
    text = (Path(__file__).parent / "google_api_shapes.json").read_text(encoding="utf-8")
    for pattern in (r"[\w.+-]+@[\w-]+\.[\w.]+", r"ya29\.", r"\bsk-[A-Za-z0-9]", r"(?i)bearer\s",
                    r"refresh_token", r"access_token", r"client_secret"):
        assert not re.search(pattern, text), pattern
