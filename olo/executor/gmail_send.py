"""The executor's Gmail sender: the reply confirming a Calendar move, sent in the customer's own
thread once the ledger shows the move made (docs/olo/m4/ACTION_BOUNDARY.md §11).  Selected by
``send_confirmations: true`` beside ``draft_writer: gmail``; it holds the same ``gmail.compose``
grant, and an operator authorises it only with the ``gmail.send`` grant.

It is the draft writer (``olo.executor.gmail_drafts``: the message, the credential and the wire)
with one more call, and no others::

    POST /gmail/v1/users/me/messages/send     users.messages.send, {"raw", "threadId"}

``gmail.compose`` may send but never read a sent message (``messages.get`` and ``threads.get``
need a read scope: live, 2026-12-06, 403 insufficient scopes), so Gmail's answer to the send is
the evidence: a message id, in the customer's thread, labelled ``SENT`` and not ``DRAFT``, is
``executed``.  The message Gmail accepted is the approved bytes Olo built from the action.

At most once.  The executor sends only for a request with no send that may have gone out: a
send Google documents as not processed (no connection, the credential or mailbox check failing
first, HTTP 400, 401, 403 or 429) is ``NotWritten``, and may be tried again; anything else that
is not a message id is ``OutcomeUnknown``, and is never sent again.  The executor cannot look in
the mailbox, so ``find`` is always ``unknown`` (``absence_is_final`` is False): the request waits
for an operator, who looks in the mailbox's Sent folder (``reconcile_sent``).

Only a reply in the customer's thread is sent; nothing here starts a conversation.

Standard library only: the executor runs from a root-owned copy with ``python -I``.
"""

from __future__ import annotations

import base64
from typing import Any, Optional

from olo.executor.gmail_drafts import (
    _ROUTES,
    DEFINITE_REFUSALS,
    GmailDrafts,
    _draft_id,
    message_bytes,
)
from olo.executor.google_api import Budget, NoAnswer, Unclear, Unsent, error
from olo.executor.outbox import Effect, NotWritten, OutcomeUnknown, digest

#: One send with its mailbox check: wall-clock seconds and calls.
SEND_SECONDS, SEND_CALLS = 12.0, 3

_SEND_ROUTES = _ROUTES | {("POST", "send"): "messages/send"}

#: Why the executor never finds a sent message itself.
UNREADABLE = (
    "the executor's gmail.compose grant cannot read sent mail; an operator looks in the"
    " mailbox's Sent folder"
)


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
        """``users.messages.send`` once; Gmail's answer is the outcome (``accepted``)."""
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
        return accepted(message_id, data, action)

    def find(
        self,
        key: str,
        action_hash: str,
        action: Optional[dict[str, Any]] = None,
        *,
        draft_id: str = "",
        taken: frozenset[str] = frozenset(),
    ) -> Effect:
        """Never known here: what was sent is read only by an operator (``UNREADABLE``)."""
        return Effect("unknown", draft_id, UNREADABLE)


def accepted(message_id: str, data: Any, action: dict[str, Any]) -> Effect:
    """Gmail's 2xx answer to ``messages.send`` judged against the approved reply: ``valid`` only
    for a message Gmail put in the customer's thread and labelled sent; a message elsewhere is
    ``invalid``, an answer that does not say where it went ``unknown`` (sent, either way)."""
    found = f"gmail:{message_id}"
    thread, labels = data.get("threadId"), data.get("labelIds")
    if not isinstance(thread, str) or not thread:
        return Effect("unknown", found, "sent; Gmail's answer names no thread")
    if thread != action["reply"]["thread_id"]:
        return Effect(
            "invalid",
            found,
            f"sent; Gmail put message {message_id} in thread {thread}, not the customer's",
        )
    if labels is not None and (
        not isinstance(labels, list) or "SENT" not in labels or "DRAFT" in labels
    ):
        return Effect(
            "invalid",
            found,
            f"Gmail answered message {message_id} as {labels}, not sent",
        )
    return Effect(
        "valid",
        found,
        f"Gmail accepted the send: message {message_id} in thread {thread}",
    )
