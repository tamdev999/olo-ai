"""A strict, offline fake of the two Calendar API calls the executor's Calendar writer makes,
served on 127.0.0.1 (olo.executor.calendar_move; ACTION_BOUNDARY §10).

Shaped like the real API (https://developers.google.com/calendar/api/v3/reference/events)
and no more capable:

- ``GET calendars/{calendar}/events/{event}``: the event with its ``etag``; 404 for an event
  that does not exist.
- ``PATCH calendars/{calendar}/events/{event}``: only with ``sendUpdates=none``, an
  ``If-Match`` etag (412 when it is not the event's current one), and a body of ``start`` and
  ``end`` only, each ``{"dateTime", "timeZone"?}``.  A ``dateTime`` is stored as Google does:
  the same instant, written in the event's time zone when one is given.  Each change gives
  the event a new etag.
- ``GET calendars/{calendar}/events?maxResults=1``: the list's ``accessRole``, ``owner`` on
  the account's own calendar and ``owners`` (``writer`` on any other), and no events: how
  a new grant is checked.
- ``GET calendars/{calendar}/events?timeMin=..&timeMax=..&singleEvents=true&...``: the
  calendar's events overlapping the window, as Google lists them (end after timeMin, start
  before timeMax; all-day events by their dates; cancelled ones only with showDeleted).
- Bearer tokens only: 401 for an unknown token, 403 for one without ``calendar.events``.
  Any other call is recorded in ``foreign`` and answered 404; nothing sends mail.

Faults a test sets: ``fail`` (the next GET or PATCH: an HTTP status, a dropped connection or a
non-JSON 200, each before or after the change); ``move`` changes an event as a person in
Calendar would.
"""

from __future__ import annotations

import json
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

EVENTS = "https://www.googleapis.com/auth/calendar.events"
_PREFIX = "/calendar/v3/calendars/"


@dataclass
class _Fault:
    op: str
    kind: str  # "status", "drop" or "malformed"
    status: int = 0
    applied: bool = False


@dataclass
class FakeCalendar:
    account: str
    events: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    tokens: dict[str, tuple[str, ...]] = field(default_factory=dict)
    calls: list[tuple[str, str, str]] = field(
        default_factory=list
    )  # method, path, query
    patches: list[dict[str, Any]] = field(
        default_factory=list
    )  # bodies that changed events
    foreign: list[tuple[str, str]] = field(default_factory=list)
    faults: list[_Fault] = field(default_factory=list)
    lock: Any = field(default_factory=threading.RLock)
    api: str = ""
    #: Called as a PATCH arrives, before it is checked: a person's change racing the writer.
    before_patch: Optional[Callable[[], None]] = None
    #: Tokens that belong to someone the account's calendar is only shared with.
    shared: set[str] = field(default_factory=set)

    def token(self, scopes: tuple[str, ...] = (EVENTS,)) -> str:
        t = secrets.token_hex(8)
        self.tokens[t] = scopes
        return t

    def put(
        self, calendar: str, event_id: str, start: str, end: str, **fields: Any
    ) -> None:
        """An event as Google holds it (the business organises it unless *fields* say not)."""
        tz = fields.pop("time_zone", "")
        self.events[(calendar, event_id)] = {
            "kind": "calendar#event",
            "id": event_id,
            "status": "confirmed",
            "organizer": {"email": self.account, "self": True},
            "attendees": [{"email": "alice@example.com", "responseStatus": "accepted"}],
            "start": {"dateTime": start, **({"timeZone": tz} if tz else {})},
            "end": {"dateTime": end, **({"timeZone": tz} if tz else {})},
            **fields,
            "etag": _etag(),
        }

    def move(self, calendar: str, event_id: str, start: str, end: str) -> None:
        """A person moves the event in Calendar."""
        with self.lock:
            ev = self.events[(calendar, event_id)]
            ev["start"]["dateTime"], ev["end"]["dateTime"] = start, end
            ev["etag"] = _etag()

    def fail(
        self, op: str, kind: str, status: int = 0, *, applied: bool = False
    ) -> None:
        self.faults.append(_Fault(op, kind, status, applied))

    def count(self, method: str) -> int:
        return sum(1 for m, _, _ in self.calls if m == method)

    def at(self, calendar: str, event_id: str) -> tuple[str, str]:
        ev = self.events[(calendar, event_id)]
        return ev["start"]["dateTime"], ev["end"]["dateTime"]


def _etag() -> str:
    return f'"{secrets.randbelow(10**16)}"'


def _stored(value: str, zone: str) -> str:
    instant = datetime.fromisoformat(value)
    return instant.astimezone(ZoneInfo(zone)).isoformat() if zone else value


class _Handler(BaseHTTPRequestHandler):
    fake: FakeCalendar

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._serve("GET")

    def do_PATCH(self) -> None:
        self._serve("PATCH")

    def do_POST(self) -> None:
        self._serve("POST")

    def do_PUT(self) -> None:
        self._serve("PUT")

    def do_DELETE(self) -> None:
        self._serve("DELETE")

    def _serve(self, method: str) -> None:
        fake = self.fake
        url = urlsplit(self.path)
        with fake.lock:
            fake.calls.append((method, url.path, url.query))
        if method == "GET" and self._listed(url.path, url.query):
            return
        key = self._event_key(url.path)
        if key is None or method not in ("GET", "PATCH"):
            fake.foreign.append((method, self.path))
            return self._json(404, {"error": {"code": 404, "message": "Not Found"}})
        why = self._auth()
        if why:
            return self._json(401 if why == "401" else 403, {"error": {"message": why}})
        fault = next((f for f in fake.faults if f.op == method), None)
        if fault:
            fake.faults.remove(fault)
        body = self._body() if method == "PATCH" else None
        if fault is None or fault.applied:
            status, answer = (
                self._get(key) if method == "GET" else self._patch(key, url.query, body)
            )
        else:
            status, answer = 0, None
        if fault is None:
            return self._json(status, answer)
        if fault.kind == "drop":
            self.close_connection = True
            self.connection.close()
            return
        if fault.kind == "malformed":
            return self._send(200, b"{not json")
        return self._json(
            fault.status, {"error": {"code": fault.status, "message": "x"}}
        )

    def _listed(self, path: str, query: str) -> bool:
        """``events.list`` with ``maxResults=1``, answered here; False for any other call."""
        rest = path.removeprefix(_PREFIX)
        parts = rest.split("/")
        if rest == path or len(parts) != 2 or parts[1] != "events":
            return False
        q = parse_qs(query)
        if q != {"maxResults": ["1"]} and not {"timeMin", "timeMax"} <= set(q):
            return False
        why = self._auth()
        if why:
            self._json(401 if why == "401" else 403, {"error": {"message": why}})
            return True
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        mine = unquote(parts[0]) == self.fake.account and token not in self.fake.shared
        role = "owner" if mine else "writer"
        fault = next((f for f in self.fake.faults if f.op == "LIST"), None)
        if fault is not None:
            self.fake.faults.remove(fault)
            self._json(fault.status or 500, {"error": {"code": fault.status, "message": "x"}})
            return True
        items = [] if "timeMin" not in q else self._window(
            unquote(parts[0]), q["timeMin"][0], q["timeMax"][0],
            q.get("showDeleted") == ["true"])
        self._json(200, {"kind": "calendar#events", "accessRole": role, "items": items})
        return True

    def _window(self, calendar: str, lo: str, hi: str, deleted: bool) -> list[dict[str, Any]]:
        begins, ends = datetime.fromisoformat(lo), datetime.fromisoformat(hi)

        def bounds(ev: dict[str, Any]) -> tuple[datetime, datetime]:
            s, e = ev["start"], ev["end"]
            if "dateTime" in s:
                return datetime.fromisoformat(s["dateTime"]), datetime.fromisoformat(e["dateTime"])
            day = datetime.fromisoformat(s["date"]).replace(tzinfo=begins.tzinfo)
            return day, datetime.fromisoformat(e["date"]).replace(tzinfo=begins.tzinfo)

        with self.fake.lock:
            return [json.loads(json.dumps(ev)) for (cal, _), ev in self.fake.events.items()
                    if cal == calendar and (deleted or ev.get("status") != "cancelled")
                    and bounds(ev)[0] < ends and begins < bounds(ev)[1]]

    def _event_key(self, path: str) -> Optional[tuple[str, str]]:
        if not path.startswith(_PREFIX):
            return None
        parts = path[len(_PREFIX) :].split("/")
        if len(parts) != 3 or parts[1] != "events":
            return None
        return unquote(parts[0]), parts[2]

    def _auth(self) -> str:
        header = self.headers.get("Authorization", "")
        scopes = self.fake.tokens.get(header.removeprefix("Bearer "))
        if not header.startswith("Bearer ") or scopes is None:
            return "401"
        return "" if EVENTS in scopes else "insufficient scope"

    def _body(self) -> Any:
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"null")
        except ValueError:
            return None

    def _get(self, key: tuple[str, str]) -> tuple[int, Any]:
        with self.fake.lock:
            ev = self.fake.events.get(key)
            return (200, json.loads(json.dumps(ev))) if ev else (404, {"error": {}})

    def _patch(self, key: tuple[str, str], query: str, body: Any) -> tuple[int, Any]:
        if parse_qs(query) != {"sendUpdates": ["none"]}:
            return 400, {"error": {"message": f"unexpected query {query!r}"}}
        if not isinstance(body, dict) or set(body) != {"start", "end"}:
            return 400, {"error": {"message": "only start and end may change"}}
        for end in body.values():
            if (
                not isinstance(end, dict)
                or "dateTime" not in end
                or set(end)
                - {
                    "dateTime",
                    "timeZone",
                }
            ):
                return 400, {"error": {"message": "start and end are dateTime only"}}
        match = self.headers.get("If-Match")
        if self.fake.before_patch is not None:
            self.fake.before_patch()
        with self.fake.lock:
            ev = self.fake.events.get(key)
            if ev is None:
                return 404, {"error": {}}
            if not match:
                return 400, {"error": {"message": "the writer must send If-Match"}}
            if match != ev["etag"]:
                return 412, {"error": {"code": 412, "message": "Precondition Failed"}}
            for name, end in body.items():
                zone = end.get("timeZone", "")
                ev[name] = {
                    "dateTime": _stored(end["dateTime"], zone),
                    **({"timeZone": zone} if zone else {}),
                }
            ev["etag"] = _etag()
            self.fake.patches.append(body)
            return 200, json.loads(json.dumps(ev))

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json.dumps(obj).encode())

    def _send(self, status: int, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeCalendarServer:
    def __init__(self, account: str) -> None:
        self.fake = FakeCalendar(account)
        handler = type("Handler", (_Handler,), {"fake": self.fake})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.fake.api = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> FakeCalendar:
        self.thread.start()
        return self.fake

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
