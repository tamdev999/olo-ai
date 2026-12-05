"""Where an approved draft goes: the writer contract, and the local outbox (the default).

A writer (``LocalOutbox`` here, ``olo.executor.gmail_drafts.GmailDrafts`` for a Gmail
draft) offers ``refusal`` (why it cannot write an action at all, checked when it is
proposed and again before anything is claimed), ``create`` and ``find`` (what it holds for
a request, as an ``Effect``).  A create that fails raises ``NotWritten`` when no draft can
exist, ``OutcomeUnknown`` when one may.  ``absence_is_final`` says whether ``find``
reporting none proves that a create sent earlier did nothing: locally it does; at a remote
provider it never does, however long ago the create was (independent audit G1).
``remote`` writers do network I/O: the executor runs them off its socket loop, one at a
time, and never from ``status`` or ``pending`` (audit G2).

Olo holds no ``gmail.compose`` grant: the executor uses this outbox unless its
configuration selects the Gmail writer.  ``LocalOutbox``
records each approved draft as one JSON file named by its idempotency key (the
request id).  A file existing proves nothing (independent audit V3): a draft
counts only when its whole content parses, names its request and action hash,
and hashes to that action hash.

Publishing: the complete draft is written to a private temporary file in the
outbox (``O_EXCL``, mode 0600, never followed through a link), flushed and
fsynced, then hard-linked to its final name, which fails rather than replace
a draft already there, and the directory is fsynced.  So the final name holds
a complete, durable draft or nothing.  Two writers racing for one key publish
one draft; the loser reads the winner's and adopts it only if it is the same
action.  A writer killed before the link leaves a temporary file, never a
draft; the executor removes those when it starts (``sweep``).

The Gmail writer's ambiguity (a draft created remotely whose response was
lost) is handled there and in ``olo.executor.server``.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Optional

from olo.executor.protocol import canonical_json

#: Larger than any draft the protocol accepts (a 64 KiB frame), smaller than anything absurd.
MAX_DRAFT_BYTES = 1024 * 1024
_ENVELOPE = ("idempotency_key", "sent", "action_hash")


class OutboxConflict(RuntimeError):
    """The final name already holds something that is not this request's approved draft."""


class NotWritten(RuntimeError):
    """The create did not make a draft, and none can come of it (refused before or by the
    provider): a retry may write one while the approval stands."""


class OutcomeUnknown(RuntimeError):
    """The create may have made a draft (the request reached the provider; its answer did
    not arrive or cannot be read): never retried before ``find`` shows what exists."""


@dataclass(frozen=True)
class Effect:
    """What the outbox holds for one request.

    ``absent``: no draft found (proof of none only where ``absence_is_final``).
    ``valid``: the approved draft, complete.  ``invalid``: something is there that is
    not it (``why``).  ``unknown``: it could not be read, so whether a draft exists is
    not known.  ``gone``: the provider made this request's draft (``draft_id``) and it is
    no longer there (sent, deleted or replaced by a person): made, but not verifiable now.
    """

    state: Literal["absent", "valid", "invalid", "unknown", "gone"]
    draft_id: str = ""
    why: str = ""
    adopted: bool = False  # create(): another writer had published this same draft


def digest(action: dict[str, Any]) -> str:
    """The action hash: SHA-256 of the action's canonical JSON (protocol.Draft.action_hash)."""
    return hashlib.sha256(canonical_json(action).encode("utf-8")).hexdigest()


def draft_bytes(key: str, action: dict[str, Any], action_hash: str) -> bytes:
    """The stored draft: the approved action and its envelope, canonical JSON."""
    return canonical_json(
        {"idempotency_key": key, "sent": False, "action_hash": action_hash, **action}
    ).encode("utf-8")


class LocalOutbox:
    name = "local"
    absence_is_final = (
        True  # a published draft is visible at once, or nothing was published
    )
    remote = False
    grant = ""  # local: every operator may authorise it

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def refusal(self, action: dict[str, Any]) -> str:
        return ""

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def find(
        self,
        key: str,
        action_hash: str,
        action: Optional[dict[str, Any]] = None,
        *,
        draft_id: str = "",
        taken: frozenset[str] = frozenset(),
    ) -> Effect:
        """What is stored for *key*, checked against the approved *action_hash* (the stored
        draft carries the whole action, so *action* is not needed; a draft is named by its
        key, so *taken* is never needed)."""
        path = self._path(key)
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return Effect("absent")
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                return Effect("invalid", why="the draft's name is a symbolic link")
            return Effect("unknown", why=f"{type(exc).__name__}: {exc.strerror or exc}")
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return Effect("invalid", why="the draft is not a regular file")
            if st.st_size > MAX_DRAFT_BYTES:
                return Effect("invalid", why=f"the draft is {st.st_size} bytes")
            raw = os.read(fd, MAX_DRAFT_BYTES + 1)
        except OSError as exc:
            return Effect("unknown", why=f"{type(exc).__name__}: {exc.strerror or exc}")
        finally:
            os.close(fd)
        why = _invalid(raw, key, action_hash)
        if why:
            return Effect("invalid", why=why)
        return Effect("valid", draft_id=f"local:{key}")

    def create(self, key: str, action: dict[str, Any]) -> Effect:
        """Publish the draft of *action* for *key* once, or adopt the same draft already
        published.

        Raises OutboxConflict when the name holds something else, and OSError
        when the write failed: before the link nothing was published; at the
        final directory sync the draft is published but not known to be
        durable.  Either way ``find`` says what is there before anything is
        written again."""
        action_hash = digest(action)
        data = draft_bytes(key, action, action_hash)
        tmp = self.directory / f".{key}.{secrets.token_hex(8)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view) :]
                os.fsync(fd)
            finally:
                os.close(fd)
            try:
                os.link(tmp, self._path(key))
            except FileExistsError:
                return self._adopt(key, action_hash)
        finally:
            tmp.unlink(missing_ok=True)
        _fsync_dir(self.directory)
        return Effect("valid", draft_id=f"local:{key}")

    def sweep(self) -> int:
        """Remove temporary files a killed writer left (never a draft); run before serving."""
        stale = list(self.directory.glob(".*.tmp"))
        for path in stale:
            path.unlink(missing_ok=True)
        return len(stale)

    def _adopt(self, key: str, action_hash: str) -> Effect:
        found = self.find(key, action_hash)
        if found.state != "valid":
            raise OutboxConflict(f"{self._path(key).name}: {found.why}")
        return Effect("valid", draft_id=found.draft_id, adopted=True)


def _invalid(raw: bytes, key: str, action_hash: str) -> str:
    """Why *raw* is not the approved draft for *key*, or ""."""
    try:
        stored = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return f"the draft is not complete JSON ({len(raw)} bytes)"
    if not isinstance(stored, dict):
        return "the draft is not a JSON object"
    if stored.get("idempotency_key") != key or stored.get("request_id") != key:
        return "the draft names another request"
    if stored.get("sent") is not False:
        return "the draft is not marked unsent"
    if stored.get("action_hash") != action_hash:
        return "the draft names another action hash"
    if digest({k: v for k, v in stored.items() if k not in _ENVELOPE}) != action_hash:
        return "the draft's content is not the approved action"
    return ""


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
