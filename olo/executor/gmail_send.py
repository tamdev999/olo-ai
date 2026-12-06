"""The executor's Gmail sender: the reply confirming a Calendar move, sent in the customer's own
thread once the ledger shows the move made (docs/olo/m4/ACTION_BOUNDARY.md §11).  Selected by
``send_confirmations: true`` beside ``draft_writer: gmail``; it holds the same ``gmail.compose``
grant, and an operator authorises it only with the ``gmail.send`` grant.

It is the draft writer (``olo.executor.gmail_drafts``: the message, the checks of what Gmail
stored, the credential and the wire) with three more calls, and no others::

    POST /gmail/v1/users/me/messages/send     users.messages.send, {"raw", "threadId"}
    GET  /gmail/v1/users/me/messages/{id}     users.messages.get, format=raw
    GET  /gmail/v1/users/me/threads/{id}      users.threads.get, format=minimal

At most once.  The executor sends only for a request with no send that may have gone out: a
send Google documents as not processed (no connection, the credential or mailbox check failing
first, HTTP 400, 401, 403 or 429) is ``NotWritten``, and may be tried again; anything else that
is not a message id is ``OutcomeUnknown``, and is never sent again.  ``find`` then reads the
customer's thread: the request's message is the one sent message there that is exactly the
approved reply and is recorded for no other request.  Not found is never proof of not sent
(``absence_is_final`` is False): the request waits for an operator, who looks in the mailbox.

Only a reply in the customer's thread is sent; nothing here starts a conversation.

Standard library only: the executor runs from a root-owned copy with ``python -I``.
"""

from __future__ import annotations

import base64
import binascii
from typing import Any, Optional

from olo.executor.gmail_drafts import (
    _ROUTES,
    DEFINITE_REFUSALS,
    LOOKUP_CALLS,
    LOOKUP_SECONDS,
    GmailDrafts,
    _draft_id,
    message_bytes,
    mismatch,
)
from olo.executor.google_api import Budget, NoAnswer, Unclear, Unsent, error
from olo.executor.outbox import Effect, NotWritten, OutcomeUnknown, digest

#: One send with its checks and read-back: wall-clock seconds and calls.
SEND_SECONDS, SEND_CALLS = 12.0, 5
#: A thread longer than this is not read through: ``unknown``, never "not sent".
MAX_THREAD = 40

_SEND_ROUTES = _ROUTES | {
    ("POST", "send"): "messages/send",
    ("GET", "message"): "messages/{id}",
    ("GET", "thread"): "threads/{id}",
}


class GmailSends(GmailDrafts):
    """The Gmail sender of one business's executor."""

    name = "gmail_send"
    absence_is_final = False
    remote = True
    grant = "gmail.send"
    routes = _SEND_ROUTES

    def refusal(self, action: dict[str, Any]) -> str:
        why = super().refusal(action)
        if why:
            return why
        if action["reply"].get("mode") != "thread":
            return "a confirming reply is sent only in the customer's own email thread"
        return ""

    def create(self, key: str, action: dict[str, Any]) -> Effect:
        """``users.messages.send`` once, then the sent message read back and checked."""
        budget = Budget(SEND_SECONDS, SEND_CALLS)
        raw = base64.urlsafe_b64encode(
            message_bytes(key, action, digest(action), self.account)
        ).decode()
        try:
            self._check_mailbox(budget)
            token = self._token()
        except Unclear as exc:
            raise NotWritten(str(exc)) from None
        body = {"raw": raw, "threadId": action["reply"]["thread_id"]}
        try:
            status, data = self._call(
                "POST", "send", token=token, budget=budget, body=body
            )
        except Unsent as exc:
            raise NotWritten(str(exc)) from None
        except NoAnswer as exc:
            raise OutcomeUnknown(f"messages.send: {exc}") from None
        if status in DEFINITE_REFUSALS:
            raise NotWritten(f"Gmail refused to send: {error(status, data)}")
        message_id = _draft_id(data) if 200 <= status < 300 else None
        if message_id is None:
            raise OutcomeUnknown(f"messages.send answered {error(status, data)}")
        try:
            effect = self._sent(message_id, action, budget)
        except Unclear as exc:
            return Effect("unknown", f"gmail:{message_id}", f"sent; {exc}")
        if effect.state == "absent":
            return Effect("unknown", f"gmail:{message_id}", "sent; not readable yet")
        return effect

    def find(
        self,
        key: str,
        action_hash: str,
        action: Optional[dict[str, Any]] = None,
        *,
        draft_id: str = "",
        taken: frozenset[str] = frozenset(),
    ) -> Effect:
        """The request's sent message: by the id Gmail gave for it, else in the customer's
        thread, where messages recorded for other requests (*taken*) are never this one's."""
        if action is None:
            return Effect(
                "unknown", why="no approved action to check a message against"
            )
        budget = Budget(LOOKUP_SECONDS, LOOKUP_CALLS)
        try:
            self._check_mailbox(budget)
            if draft_id:
                effect = self._sent(draft_id.removeprefix("gmail:"), action, budget)
                if effect.state != "absent":
                    return effect
                return Effect(
                    "gone",
                    draft_id,
                    f"Gmail sent message {draft_id} for this request and it is no longer"
                    " in the mailbox: deleted in Gmail",
                )
            found = [
                effect
                for message_id in self._thread_sent(action, budget)
                if f"gmail:{message_id}" not in taken
                and (effect := self._sent(message_id, action, budget)).state == "valid"
            ]
        except Unclear as exc:
            return Effect("unknown", why=str(exc))
        if not found:
            return Effect(
                "absent",
                why="no message sent in the customer's thread is this request's",
            )
        if len(found) > 1:
            ids = ", ".join(e.draft_id for e in found)
            return Effect(
                "invalid", why=f"{len(found)} sent messages may be this one: {ids}"
            )
        return found[0]

    # ── reading what was sent ────────────────────────────────────────────
    def _thread_sent(self, action: dict[str, Any], budget: Budget) -> list[str]:
        """The ids of the messages in the customer's thread that Gmail labels SENT."""
        thread = action["reply"]["thread_id"]
        data = self._get(
            ("GET", "thread"), budget, draft_id=thread, query=[("format", "minimal")]
        )
        messages = data.get("messages", []) if isinstance(data, dict) else None
        if not isinstance(messages, list) or len(messages) > MAX_THREAD:
            raise Unclear(f"thread {thread} could not be read through")
        sent = []
        for m in messages:
            message_id = _draft_id(m)
            labels = m.get("labelIds", []) if isinstance(m, dict) else None
            if message_id is None or not isinstance(labels, list):
                raise Unclear("malformed threads.get answer")
            if "SENT" in labels:
                sent.append(message_id)
        return sent

    def _sent(self, message_id: str, action: dict[str, Any], budget: Budget) -> Effect:
        """Message *message_id* judged against the approved reply: ``absent`` when Gmail no
        longer has it, ``valid`` only when it was sent, in the customer's thread, exactly as
        approved."""
        data = self._get(
            ("GET", "message"), budget, draft_id=message_id, query=[("format", "raw")]
        )
        if data is None:
            return Effect("absent")
        try:
            raw = base64.urlsafe_b64decode(data["raw"] + "==")
            thread, labels = data.get("threadId"), data.get("labelIds", [])
        except (KeyError, TypeError, AttributeError, ValueError, binascii.Error):
            raise Unclear(
                f"message {message_id}: malformed messages.get answer"
            ) from None
        found = f"gmail:{message_id}"
        if not isinstance(labels, list) or "SENT" not in labels or "DRAFT" in labels:
            return Effect(
                "invalid", found, f"message {message_id} is not a sent message"
            )
        if thread != action["reply"]["thread_id"]:
            return Effect(
                "invalid",
                found,
                f"Gmail put message {message_id} in thread {thread}, not the customer's",
            )
        why = mismatch(raw, action, self.account)
        if why:
            return Effect("invalid", found, f"message {message_id}: {why}")
        return Effect("valid", draft_id=found)

    def _get(
        self, route: tuple[str, str], budget: Budget, **kw: Any
    ) -> Optional[dict[str, Any]]:
        """A read's answer, None for a message's 404, or Unclear."""
        if route[1] != "message":
            return super()._get(route, budget, **kw)
        try:
            status, data = self._call(*route, token=self._token(), budget=budget, **kw)
        except (Unsent, NoAnswer) as exc:
            raise Unclear(f"Gmail could not be read: {exc}") from None
        if status == 404:
            return None
        if not 200 <= status < 300 or not isinstance(data, dict):
            raise Unclear(f"Gmail could not be read: {error(status, data)}")
        return data
