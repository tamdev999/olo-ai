"""Gmail API-shaped message payloads for tests.

Shapes follow ``users.messages.get(format=full)``: a payload tree with
``partId``, ``mimeType``, ``filename``, per-part ``headers`` (including
``Content-Type`` with its charset) and ``body`` holding ``size`` and the
part's bytes as base64url ``data`` (the API has already undone the
transfer encoding), or an ``attachmentId`` for attachments.
"""
from __future__ import annotations

import base64
from typing import Optional


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def text_part(text: str, *, mime: str = "text/plain", charset: str = "UTF-8",
              part_id: str = "0", transfer: str = "quoted-printable") -> dict:
    raw = text.encode(charset)
    return {"partId": part_id, "mimeType": mime, "filename": "",
            "headers": [{"name": "Content-Type", "value": f'{mime}; charset="{charset}"'},
                        {"name": "Content-Transfer-Encoding", "value": transfer}],
            "body": {"size": len(raw), "data": _b64(raw)}}


def attachment_part(filename: str, *, mime: str = "text/plain", part_id: str = "1",
                    inline_text: Optional[str] = None) -> dict:
    """An attachment; small text attachments can carry inline data in the API."""
    body: dict = {"attachmentId": f"att-{part_id}", "size": 120}
    if inline_text is not None:
        raw = inline_text.encode()
        body = {"size": len(raw), "data": _b64(raw)}
    return {"partId": part_id, "mimeType": mime, "filename": filename,
            "headers": [{"name": "Content-Type", "value": f'{mime}; name="{filename}"'},
                        {"name": "Content-Disposition", "value": f'attachment; filename="{filename}"'}],
            "body": body}


def multipart(mime: str, parts: list[dict], *, part_id: str = "") -> dict:
    return {"partId": part_id, "mimeType": mime, "filename": "",
            "headers": [{"name": "Content-Type", "value": f'{mime}; boundary="b{part_id or 0}"'}],
            "body": {"size": 0}, "parts": parts}


def message_headers(*, frm: str, to: str, subject: str, msg_id: str, cc: str = "") -> list[dict]:
    hdrs = [{"name": "From", "value": frm}, {"name": "To", "value": to},
            {"name": "Subject", "value": subject},
            {"name": "Date", "value": "Tue, 2 Jun 2026 09:00:00 +0000"},
            {"name": "Message-ID", "value": f"<{msg_id}@mail.example>"},
            {"name": "MIME-Version", "value": "1.0"}]
    if cc:
        hdrs.append({"name": "Cc", "value": cc})
    return hdrs


def with_headers(payload: dict, headers: list[dict]) -> dict:
    """The top-level payload carries the message headers (plus its own)."""
    return {**payload, "headers": headers + list(payload.get("headers") or [])}


def alternative(plain: str, html: str, *, charset: str = "UTF-8") -> dict:
    """multipart/alternative with text/plain and text/html (Gmail's default)."""
    return multipart("multipart/alternative", [
        text_part(plain, charset=charset, part_id="0"),
        text_part(html, mime="text/html", charset=charset, part_id="1")])


def raw_message(msg_id: str, payload: dict, *, labels: list[str], thread: str = "t1",
                internal_ms: str = "1780390800000") -> dict:
    """A whole users.messages.get(format=full) response."""
    return {"id": msg_id, "threadId": thread, "labelIds": labels, "snippet": "",
            "historyId": "1", "internalDate": internal_ms, "sizeEstimate": 2048,
            "payload": payload}


def google_ics(uid: str, *, method: str = "REQUEST", start: str = "20270115T200000Z",
               summary: str = "Site visit", extra: str = "") -> bytes:
    """A Google Calendar invitation's iCalendar, as Google writes it (folded
    ATTENDEE lines, a reminder VALARM); *extra* adds VEVENT properties."""
    lines = [
        "BEGIN:VCALENDAR", "PRODID:-//Google Inc//Google Calendar 70.9054//EN", "VERSION:2.0",
        "CALSCALE:GREGORIAN", f"METHOD:{method}", "BEGIN:VEVENT", f"DTSTART:{start}",
        "DTEND:20270115T210000Z", "DTSTAMP:20261129T070400Z",
        "ORGANIZER;CN=alice@customer.example:mailto:alice@customer.example", f"UID:{uid}",
        "ATTENDEE;CUTYPE=INDIVIDUAL;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=",
        " TRUE;CN=owner@biz.example;X-NUM-GUESTS=0:mailto:owner@biz.example",
        "X-MICROSOFT-CDO-OWNERAPPTID:-1489374615", "CREATED:20261129T070400Z",
        "LAST-MODIFIED:20261129T070400Z", "LOCATION:", "SEQUENCE:0", "STATUS:CONFIRMED",
        f"SUMMARY:{summary}", "TRANSP:OPAQUE", *([extra] if extra else []),
        "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:This is an event reminder",
        "TRIGGER:-P0DT0H30M0S", "END:VALARM", "END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(lines) + "\r\n").encode()


def google_invitation(text: str, ics: bytes, *, method: str = "REQUEST",
                      ids: tuple[str, str] = ("att-cal", "att-ics")) -> dict:
    """A Google Calendar invitation exactly as users.messages.get(format=full)
    returned it on 2026-11-30 (sanitized): both calendar parts are named
    ``invite.ics`` and carry only an ``attachmentId`` (ids: text/calendar's,
    invite.ics's), never inline data."""
    def att(part_id: str, mime: str, ctype: str, att_id: str, disposition: bool,
            transfer: str) -> dict:
        headers = [{"name": "Content-Type", "value": ctype}]
        if disposition:
            headers.append({"name": "Content-Disposition",
                            "value": 'attachment; filename="invite.ics"'})
        headers.append({"name": "Content-Transfer-Encoding", "value": transfer})
        return {"partId": part_id, "mimeType": mime, "filename": "invite.ics",
                "headers": headers, "body": {"attachmentId": att_id, "size": len(ics)}}
    plain = text_part(text, part_id="0.0", transfer="base64")
    plain["headers"][0]["value"] = 'text/plain; charset="UTF-8"; format=flowed; delsp=yes'
    return multipart("multipart/mixed", [
        multipart("multipart/alternative", [
            plain,
            text_part(f"<p>{text}</p>", mime="text/html", part_id="0.1"),
            att("0.2", "text/calendar", f'text/calendar; charset="UTF-8"; method={method}',
                ids[0], False, "7bit")], part_id="0"),
        att("1", "application/ics", 'application/ics; name="invite.ics"', ids[1], True, "base64"),
    ])


def invitation(text: str, uid: str, *, method: str = "REQUEST", start: str = "20270115T200000Z",
               summary: str = "Site visit") -> dict:
    """A calendar invitation as Gmail delivers it: the readable text and an
    iCalendar ``text/calendar`` alternative carrying the event's UID, plus
    the same calendar as an ``invite.ics`` attachment."""
    ics = ("BEGIN:VCALENDAR\r\nPRODID:-//Google Inc//Google Calendar 70.9054//EN\r\n"
           f"VERSION:2.0\r\nMETHOD:{method}\r\nBEGIN:VEVENT\r\nDTSTART:{start}\r\n"
           f"UID:{uid}\r\nSUMMARY:{summary}\r\nSTATUS:CONFIRMED\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    cal = text_part(ics, mime="text/calendar", part_id="2", transfer="7bit")
    cal["headers"][0]["value"] = f'text/calendar; charset="UTF-8"; method={method}'
    return multipart("multipart/mixed", [
        multipart("multipart/alternative", [
            text_part(text, part_id="0.0"),
            text_part(f"<p>{text}</p>", mime="text/html", part_id="0.1"), cal], part_id="0"),
        attachment_part("invite.ics", mime="application/ics", part_id="1", inline_text=ics)])
