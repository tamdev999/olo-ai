"""Workstream A through Google's API: two genuine accounts, no mail client.

The business account (the seeder's existing authorization of the dedicated
test account) and the customer account (the seeder client's authorization of
a second, real Google account) act on each other through Gmail and Calendar:

  round1   business emails the customer [OLO-G1]; the customer replies; the
           business replies; the customer sends [OLO-G4] with a .txt and the
           first G1 email attached as message/rfc822; the customer invites the
           business to [OLO-C4] and [OLO-L1] (Google sends the invitations)
  round2   the business accepts C4 and L1 (Google sends the responses)
  round3   the business declines C4; the customer deletes L1 (Google sends
           the cancellation)
  cleanup  trashes this run's messages in both accounts and deletes the
           customer's remaining C4 event without notifying anyone

One round per invocation, in order: Olo's sync and the checks run between
rounds (google_acceptance/run.py), so nothing advances on its own.

What is genuine and what is built here.  Delivery between the accounts,
Gmail's own Message-IDs and threading, Calendar's invitations, iCalendar
UIDs, attendee responses and cancellation emails are Google's.  The quoted
text in a reply and the forward-as-attachment are constructed by this
module in Gmail web's shape, never produced by Gmail web, so the checks
record G1 and G4 ``--by api-identity`` as ``passed_simulated`` at best
(scenarios.evaluate).  Every message carries ``X-Olo-Cross-Account: <run>``
and no seeder Message-ID, and every event gets a Google-assigned id.

Guards: each token must belong to the address it is used as (one profile read
each); the customer must be a real address other than the business's; the run
id must be the seeder's form; writes and reads are budgeted per invocation;
the waits for Google's delivery are bounded.  State (message and event ids
only, no addresses or content) goes to ``$OLO_ACCEPTANCE_EVIDENCE/cross_account_<run>.json``.

  python -m tests.olo.live_seed.cross_account --run-id R round1|round2|round3|cleanup|status
"""

from __future__ import annotations

import argparse
import base64
import email
import json
import os
import sys
import time
import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import format_datetime, parseaddr
from pathlib import Path
from typing import Callable, Optional, Protocol

from tests.olo.live_seed import acceptance_fixtures as af

HEADER = "X-Olo-Cross-Account"
ROUNDS = ("round1", "round2", "round3", "cleanup")
WAIT_TRIES, WAIT_SECONDS = 12, 10.0  # at most 2 minutes per delivery
ATTACHMENT = ("olo-attachment.txt", "OLO-ATTACHMENT-TEXT\n")


class Account(Protocol):
    """One Google account's Gmail and primary Calendar."""

    def profile_email(self) -> str: ...
    def search(self, q: str) -> list[str]: ...
    def headers(self, msg_id: str) -> dict: ...
    def raw(self, msg_id: str) -> bytes: ...
    def send(self, raw: bytes, thread_id: Optional[str]) -> dict: ...
    def invite(self, resource: dict) -> dict: ...
    def get_event(self, event_id: str) -> Optional[dict]: ...
    def respond(self, event_id: str, me: str, status: str) -> dict: ...
    def cancel(self, event_id: str, notify: bool) -> None: ...
    def trash(self, msg_id: str) -> None: ...


class GoogleAccount(af.GoogleWriteApi):
    """The seeder's write path plus real sends and notifying event writes."""

    def search(self, q: str) -> list[str]:
        query = urllib.parse.urlencode({"q": q, "maxResults": "20"})
        return [
            m["id"]
            for m in self._json("GET", f"{self.gmail}/messages?{query}").get("messages")
            or []
        ]

    def headers(self, msg_id: str) -> dict:
        names = "&".join(
            f"metadataHeaders={h}" for h in ("Subject", "From", "Message-ID", HEADER)
        )
        msg = self._json(
            "GET", f"{self.gmail}/messages/{msg_id}?format=metadata&{names}"
        )
        heads = {
            h["name"].lower(): h["value"]
            for h in (msg.get("payload") or {}).get("headers") or []
        }
        return {
            "id": msg_id,
            "threadId": msg.get("threadId"),
            "labels": msg.get("labelIds") or [],
            **heads,
        }

    def raw(self, msg_id: str) -> bytes:
        data = self._json("GET", f"{self.gmail}/messages/{msg_id}?format=raw")["raw"]
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))

    def send(self, raw: bytes, thread_id: Optional[str]) -> dict:
        body = {"raw": af._b64(raw), **({"threadId": thread_id} if thread_id else {})}
        return self._json("POST", f"{self.gmail}/messages/send", body)

    def invite(self, resource: dict) -> dict:
        return self._json("POST", f"{self.events}?sendUpdates=all", resource)

    def respond(self, event_id: str, me: str, status: str) -> dict:
        event = self.get_event(event_id)
        if event is None:
            raise af.AcceptanceSeedError(f"event {event_id} is not on this calendar")
        attendees = [
            {**a, "responseStatus": status} if a.get("email", "").lower() == me else a
            for a in event.get("attendees") or []
        ]
        return self._json(
            "PATCH",
            f"{self.events}/{event_id}?sendUpdates=all",
            {"attendees": attendees},
        )

    def cancel(self, event_id: str, notify: bool) -> None:
        updates = "all" if notify else "none"
        af._ignore_gone(
            lambda: self._json(
                "DELETE", f"{self.events}/{event_id}?sendUpdates={updates}"
            )
        )


class Counted:
    """Every call counted against the invocation's budget."""

    WRITES = {"send", "invite", "respond", "cancel", "trash"}

    def __init__(self, api: Account, max_writes: int, max_reads: int) -> None:
        self._api, self.max_writes, self.max_reads = api, max_writes, max_reads
        self.writes = self.reads = 0

    def __getattr__(self, name: str):
        target = getattr(self._api, name)

        def counted(*args, **kwargs):
            if name in self.WRITES:
                if self.writes >= self.max_writes:
                    raise af.BudgetExceeded(f"write budget of {self.max_writes} spent")
                self.writes += 1
            else:
                if self.reads >= self.max_reads:
                    raise af.BudgetExceeded(f"read budget of {self.max_reads} spent")
                self.reads += 1
            return target(*args, **kwargs)

        return counted


@dataclass
class Pair:
    run_id: str
    business: str  # addresses, lower case
    customer: str
    biz: Account
    cust: Account
    state: dict
    path: Path
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    sleep: Callable[[float], None] = time.sleep

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(self.state, indent=2, sort_keys=True), encoding="utf-8"
        )
        tmp.replace(self.path)


def check_identities(
    run_id: str, business: str, customer: str, biz: Account, cust: Account
) -> None:
    """Refuse unless each token is the account it is used as, and the customer is real."""
    af.check_run_id(run_id)
    business, customer = business.strip().lower(), customer.strip().lower()
    if (
        not customer
        or "@" not in customer
        or customer.rsplit("@", 1)[1].endswith(af.SYNTHETIC_SUFFIXES)
    ):
        raise af.AcceptanceSeedError(
            "the customer must be a real address, not a reserved test domain"
        )
    if customer == business:
        raise af.AcceptanceSeedError(
            "the customer must be a second account, not the business's"
        )
    for role, want, api in (("business", business, biz), ("customer", customer, cust)):
        if api.profile_email().strip().lower() != want:
            raise af.AcceptanceSeedError(f"the {role} token belongs to another account")


def tag(scenario: str, run_id: str, text: str) -> str:
    return af.tagged(scenario, run_id, text)


def _mail(
    run_id: str,
    frm: str,
    to: str,
    subject: str,
    text: str,
    *,
    parent: Optional[dict] = None,
    attachments: tuple[tuple[str, str], ...] = (),
    forwarded: Optional[bytes] = None,
    date: Optional[datetime] = None,
) -> bytes:
    """A message with no Message-ID (Gmail assigns its own) and the run header."""
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = frm, to, subject
    msg["Date"] = format_datetime(date or datetime.now(UTC))
    msg[HEADER] = run_id
    if parent is not None:
        msg["In-Reply-To"] = parent["message-id"]
        msg["References"] = " ".join(
            x for x in (parent.get("references"), parent["message-id"]) if x
        )
    msg.set_content(text)
    for filename, body in attachments:
        msg.add_attachment(
            body.encode(), maintype="text", subtype="plain", filename=filename
        )
    if forwarded is not None:
        msg.add_attachment(email.message_from_bytes(forwarded, policy=default_policy))
    return msg.as_bytes()


def _text(raw: bytes) -> tuple[str, dict]:
    """A received message's plain text and the headers a reply needs."""
    msg = email.message_from_bytes(raw, policy=default_policy)
    part = msg.get_body(preferencelist=("plain",))
    text = part.get_content() if part is not None else ""
    return text, {
        "message-id": msg["Message-ID"],
        "references": msg["References"],
        "from": msg["From"],
        "date": msg["Date"],
    }


def quoted(reply: str, parent_text: str, parent: dict) -> str:
    """Gmail web's plain-text reply shape: attribution line and ``>`` quote (constructed)."""
    name, addr = parseaddr(parent["from"] or "")
    when = (
        email.utils.parsedate_to_datetime(parent["date"])
        if parent.get("date")
        else datetime.now(UTC)
    )
    who = f"{name} <{addr}>" if name else f"<{addr}>"
    lines = "\n".join(
        f"> {line}" if line else ">" for line in parent_text.rstrip("\n").splitlines()
    )
    return f"{reply}\n\nOn {when.strftime('%a, %b %d, %Y at %I:%M %p').replace(' 0', ' ')} {who} wrote:\n{lines}\n"


def _wait(pair: Pair, what: str, probe: Callable[[], Optional[object]]):
    for attempt in range(WAIT_TRIES):
        found = probe()
        if found:
            return found
        if attempt < WAIT_TRIES - 1:
            pair.sleep(WAIT_SECONDS)
    raise af.AcceptanceSeedError(
        f"Google did not deliver {what} within {WAIT_TRIES * WAIT_SECONDS:.0f}s"
    )


def _find(pair: Pair, api: Account, subject_has: str, frm: str) -> Optional[dict]:
    """This run's message in *api*'s mailbox whose subject has *subject_has*, from *frm*."""
    for mid in api.search(f'"{pair.run_id}"'):
        h = api.headers(mid)
        if (
            subject_has in (h.get("subject") or "")
            and parseaddr(h.get("from") or "")[1].lower() == frm
        ):
            return h
    return None


def _suffix(message_id: Optional[str]) -> str:
    """The domain part of a Message-ID, for the record (never the local part)."""
    return (message_id or "").rsplit("@", 1)[-1].rstrip(">")


#: What each step needs to have run first.
NEEDS = {"round1": (), "round2": ("round1",), "round3": ("round2",), "cleanup": ()}


def _done(pair: Pair, name: str) -> None:
    rounds = pair.state.setdefault("rounds", {})
    if name in rounds:
        raise af.AcceptanceSeedError(f"{name} already ran for {pair.run_id}")
    missing = [n for n in NEEDS[name] if n not in rounds]
    if missing:
        raise af.AcceptanceSeedError(f"{name} needs {missing[0]} first")
    if name == "round1" and pair.state.get("created"):
        raise af.AcceptanceSeedError(
            "an earlier round1 stopped part-way: run cleanup, then use a new run id"
        )


def _created(pair: Pair, role: str, kind: str, value: str, key: str = "") -> str:
    """Record each write as it happens, so a stopped round can still be cleaned up."""
    made = pair.state.setdefault(
        "created", {"business": [], "customer": [], "events": {}}
    )
    if kind == "event":
        made["events"][key] = value
    else:
        made[role].append(value)
    pair.save()
    return value


def round1(pair: Pair) -> dict:
    _done(pair, "round1")
    r, biz, cust, B, C = pair.run_id, pair.biz, pair.cust, pair.business, pair.customer
    g1 = tag("G1", r, "order question")
    first = biz.send(_mail(r, B, C, g1, "Your order 4471 ships on Friday."), None)
    _created(pair, "business", "message", first["id"])
    got = _wait(pair, "G1 to the customer", lambda: _find(pair, cust, g1, B))
    first_text, first_h = _text(cust.raw(got["id"]))
    reply = cust.send(
        _mail(
            r,
            C,
            B,
            "Re: " + g1,
            quoted("Could you confirm it ships on Friday?", first_text, first_h),
            parent=first_h,
        ),
        got["threadId"],
    )
    _created(pair, "customer", "message", reply["id"])
    back = _wait(
        pair, "the customer's G1 reply", lambda: _find(pair, biz, "Re: " + g1, C)
    )
    back_text, back_h = _text(biz.raw(back["id"]))
    answer = biz.send(
        _mail(
            r,
            B,
            C,
            "Re: " + g1,
            quoted("Yes, it ships on Friday.", back_text, back_h),
            parent=back_h,
        ),
        back["threadId"],
    )
    _created(pair, "business", "message", answer["id"])
    g4 = tag("G4", r, "attachment")
    fwd = cust.send(
        _mail(
            r,
            C,
            B,
            g4,
            "Forwarding the order email; the note is attached.",
            attachments=(ATTACHMENT,),
            forwarded=cust.raw(got["id"]),
        ),
        None,
    )
    _created(pair, "customer", "message", fwd["id"])
    start = pair.now().replace(minute=0, second=0, microsecond=0)
    events = {}
    for key, title, days, hour in (
        ("C4", "site visit", 7, 10),
        ("L1", "consultation", 14, 15),
    ):
        s = (start + timedelta(days=days)).replace(hour=hour)
        ev = cust.invite(
            {
                "summary": tag(key, r, title),
                "start": {"dateTime": s.isoformat(), "timeZone": "UTC"},
                "end": {
                    "dateTime": (s + timedelta(hours=1)).isoformat(),
                    "timeZone": "UTC",
                },
                "attendees": [{"email": B}],
            }
        )
        events[key] = _created(pair, "customer", "event", ev["id"], key)
    seen = {
        k: _wait(
            pair,
            f"the {k} invitation on the business calendar",
            lambda k=k: pair.biz.get_event(events[k]),
        )
        for k in events
    }
    invitation = _wait(
        pair,
        "Google's L1 invitation email",
        lambda: _find_invitation(pair, tag("L1", r, "consultation")),
    )
    record = {
        "at": pair.now().isoformat(),
        "sent": {
            "business": [first["id"], answer["id"]],
            "customer": [reply["id"], fwd["id"]],
        },
        "events": events,
        "observed": {
            "gmail_message_id_domains": sorted(
                {_suffix(h.get("message-id")) for h in (got, back)}
            ),
            "threaded": {
                "customer_reply": reply.get("threadId") == got["threadId"],
                "business_reply": answer.get("threadId") == back["threadId"],
            },
            "business_copy": {k: _self_response(v, B) for k, v in seen.items()},
            "organizer_self_on_business_copy": {
                k: bool((v.get("organizer") or {}).get("self")) for k, v in seen.items()
            },
            "invitation_message_id_domain": _suffix(invitation.get("message-id")),
            "same_ical_uid_on_both_calendars": {
                k: (
                    v.get("iCalUID")
                    == (pair.cust.get_event(events[k]) or {}).get("iCalUID")
                )
                for k, v in seen.items()
            },
        },
    }
    pair.state.setdefault("rounds", {})["round1"] = record
    pair.save()
    return record


def _find_invitation(pair: Pair, title: str) -> Optional[dict]:
    """Google's invitation email for *title* in the business's mailbox (any sender)."""
    for mid in pair.biz.search(f'"{pair.run_id}"'):
        h = pair.biz.headers(mid)
        if title in (h.get("subject") or "") and (h.get("subject") or "").startswith(
            "Invitation"
        ):
            return h
    return None


def _self_response(event: dict, me: str) -> Optional[str]:
    return next(
        (
            a.get("responseStatus")
            for a in event.get("attendees") or []
            if a.get("email", "").lower() == me
        ),
        None,
    )


def _responded(api: Account, event_id: str, me: str, status: str) -> Optional[dict]:
    """The event once *me*'s response on it is *status*."""
    event = api.get_event(event_id)
    return event if event and _self_response(event, me) == status else None


def _respond(pair: Pair, key: str, status: str) -> dict:
    eid = pair.state["rounds"]["round1"]["events"][key]
    pair.biz.respond(eid, pair.business, status)
    organizer = _wait(
        pair,
        f"the {key} response on the customer's calendar",
        lambda: _responded(pair.cust, eid, pair.business, status),
    )
    return {
        "business_copy": _self_response(pair.biz.get_event(eid) or {}, pair.business),
        "organizer_copy": _self_response(organizer, pair.business),
    }


def round2(pair: Pair) -> dict:
    _done(pair, "round2")
    record = {
        "at": pair.now().isoformat(),
        "observed": {k: _respond(pair, k, "accepted") for k in ("C4", "L1")},
    }
    pair.state["rounds"]["round2"] = record
    pair.save()
    return record


def round3(pair: Pair) -> dict:
    _done(pair, "round3")
    declined = _respond(pair, "C4", "declined")
    eid = pair.state["rounds"]["round1"]["events"]["L1"]
    pair.cust.cancel(eid, notify=True)
    copy = _wait(
        pair,
        "the L1 cancellation on the business calendar",
        lambda: _cancelled(pair.biz, eid),
    )
    notice = _wait(
        pair, "Google's L1 cancellation email", lambda: _find_cancellation(pair)
    )
    record = {
        "at": pair.now().isoformat(),
        "observed": {
            "C4": declined,
            "L1": {
                "business_copy_status": copy.get("status"),
                "cancellation_message_id_domain": _suffix(notice.get("message-id")),
            },
        },
    }
    pair.state["rounds"]["round3"] = record
    pair.save()
    return record


def _cancelled(api: Account, event_id: str) -> Optional[dict]:
    """The event as cancelled (Google keeps a cancelled copy, or it is gone)."""
    event = api.get_event(event_id)
    if event is None:
        return {"status": "gone"}
    return event if event.get("status") == "cancelled" else None


def _find_cancellation(pair: Pair) -> Optional[dict]:
    title = tag("L1", pair.run_id, "consultation")
    for mid in pair.biz.search(f'"{pair.run_id}"'):
        h = pair.biz.headers(mid)
        subject = h.get("subject") or ""
        if title in subject and subject.lower().startswith(("canceled", "cancelled")):
            return h
    return None


def cleanup(pair: Pair) -> dict:
    """Trash (recoverable) this run's messages in both accounts; delete the
    customer's remaining C4 event without notifications."""
    _done(pair, "cleanup")
    trashed = {}
    for role, api in (("business", pair.biz), ("customer", pair.cust)):
        ids = [
            m
            for m in api.search(f'"{pair.run_id}"')
            if f"acc {pair.run_id}" in (api.headers(m).get("subject") or "")
        ]
        for m in ids:
            api.trash(m)
        trashed[role] = len(ids)
    events = (pair.state.get("created") or {}).get("events") or {}
    for eid in events.values():
        pair.cust.cancel(eid, notify=False)
    record = {
        "at": pair.now().isoformat(),
        "trashed": trashed,
        "events_deleted": sorted(events),
    }
    pair.state["rounds"]["cleanup"] = record
    pair.save()
    return record


STEPS: dict[str, Callable[[Pair], dict]] = {
    "round1": round1,
    "round2": round2,
    "round3": round3,
    "cleanup": cleanup,
}


def _token(path: str) -> str:
    from tests.olo.live_seed.seeder import _load_client_secret, _refresh_access_token

    tok = json.loads(Path(path).read_text(encoding="utf-8"))
    client = _load_client_secret()
    return _refresh_access_token(
        tok.get("client_id") or client["client_id"],
        tok.get("client_secret") or client["client_secret"],
        tok["refresh_token"],
    )


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="cross_account")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("step", choices=(*STEPS, "status"))
    ap.add_argument("--max-writes", type=int, default=12)
    ap.add_argument("--max-reads", type=int, default=150)
    args = ap.parse_args(argv)
    env = os.environ
    evidence = Path(env["OLO_ACCEPTANCE_EVIDENCE"])
    path = evidence / f"cross_account_{af.check_run_id(args.run_id)}.json"
    state = (
        json.loads(path.read_text(encoding="utf-8"))
        if path.exists()
        else {"run": args.run_id}
    )
    if args.step == "status":
        print(json.dumps(state, indent=2, sort_keys=True))
        return 0
    business, customer = (
        env["OLO_ACCEPTANCE_ACCOUNT"].lower(),
        env["OLO_ACCEPTANCE_CUSTOMER"].lower(),
    )
    biz = Counted(
        GoogleAccount(_token(env["OLO_CROSS_BUSINESS_TOKEN_FILE"])),
        args.max_writes,
        args.max_reads,
    )
    cust = Counted(
        GoogleAccount(_token(env["OLO_CROSS_CUSTOMER_TOKEN_FILE"])),
        args.max_writes,
        args.max_reads,
    )
    try:
        check_identities(args.run_id, business, customer, biz, cust)
        out = STEPS[args.step](
            Pair(args.run_id, business, customer, biz, cust, state, path)
        )
    except (af.AcceptanceSeedError, af.ApiError) as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 3
    finally:
        print(
            json.dumps(
                {
                    "business": {"writes": biz.writes, "reads": biz.reads},
                    "customer": {"writes": cust.writes, "reads": cust.reads},
                }
            ),
            file=sys.stderr,
        )
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
