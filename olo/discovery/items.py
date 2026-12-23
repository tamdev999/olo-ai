"""olo/discovery/items.py — work items: permanent identity, versioned state and their signals
(Fable's W1–W7, M4, M5, E1–E5, K3, K5; specification §6, Work items).

* **Identity (W1).**  An opaque ``wi_`` ID, minted once and never reused nor derived from a
  thread, counterparty, subject, provider record or message.  Status, audience, statement and
  attachments are versioned; every write appends a version and changes no earlier one
  (triggers refuse updates and deletes).
* **Opening (W2).**  ``work_items`` records the canonical signal that opened each item under a
  uniqueness constraint: a canonical signal opens at most one item, ever, whatever later
  happens to it (finished, dismissed or merged).
* **Answering (W3).**  ``work_item_signals`` records each signal an item ``answers`` or that
  ``informs`` it.  A signal is answered by at most one item (a partial unique index); it may
  inform several.  Attachments are never removed.
* **Versions keep their audience (E1).**  Each version records its audience kind and members
  (``work_item_audience``) — the people its statement, reasons and everything written for it
  were written for.  ``readable`` is the read rule (E2): a view may read a version only if
  everyone it serves was in that version's audience.  Settling an unsettled address to its
  contact identifies the same party (``work_item_identified``): earlier versions stay readable.
* **Expansion fails closed (E3).**  Adding a party writes a version with no statement; until a
  statement is written from what the whole new audience may see (``write_statement``) the item
  is ``blocked``: never prepared nor shown as a candidate.  Where that audience can read nothing,
  the rule's own wording stands instead (``write_neutral``, A59) and a statement is still owed.
* **Merge (W7, T4).**  Equal audiences only; the earlier-opened item survives, the other takes
  the terminal ``merged`` status with a pointer to it; both versions increase.  Nothing is
  moved: the survivor reads its whole merge tree (``merged_tree``) — every signal attached to
  an item merged into it, at any depth — and takes the absorbed item's identified addresses.
  A handoff on either item survives (only a safe stop's neutral reason crosses items); a
  finished survivor never swallows open work.
* **Safe stop (M4).**  ``stop`` hands a shared item off with a neutral reason; the link to the
  private signal that caused it is operator-only (``operator_links``).
* **Proposals.**  Proposals arrive in X3.  A waiting proposal is superseded by any new version
  (``awaiting_approval`` returns to ``open``); a result is usable only for the item's current
  version (``usable``), so nothing prepared for a merged item or an older audience executes, nor
  anything prepared from what the owner has since purged (``supersede``, A32).

Every function writes inside the caller's transaction.
"""
from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from typing import Optional

from olo.discovery.audience import Kind
from olo.discovery.wording import CHECK, STOPPED_REASON

__all__ = [
    "FINISHED",
    "PROPOSING",
    "STATUSES",
    "ItemVersion",
    "MergeRefused",
    "adopt",
    "answering_item",
    "attach",
    "blocked",
    "current",
    "expands",
    "identify",
    "joined",
    "merge",
    "merged_tree",
    "moved_since",
    "open_item",
    "operator_links",
    "readable",
    "readable_versions",
    "restate_audience",
    "stop",
    "supersede",
    "survivor",
    "transition",
    "usable",
    "write_neutral",
    "write_statement",
]

STATUSES = ("open", "preparing", "awaiting_approval", "awaiting_counterparty", "handed_off",
            "done", "dismissed", "merged")
FINISHED = ("done", "dismissed")
MERGED = "merged"
ANSWERS, INFORMS = "answers", "informs"
#: K1: items of these kinds are for handoff only — never prepared, never a candidate.
HANDOFF_ONLY = (Kind.UNDETERMINED, Kind.HIDDEN)
#: The only lifecycle changes a blocked or handoff-only item may take (E3, K1).
_UNPREPARED = ("handed_off", "dismissed", "done")
#: What is prepared or proposed for an item stands while it is one of these.
PROPOSING = ("preparing", "awaiting_approval")
#: Why a version was written that changed an item's words alone, or withheld them.
RESTATED, NEUTRAL, SUPERSEDED = ("statement restated", "neutral wording by rule",
                                 "superseded by purge")

#: Preparation-side lifecycle (specification §6, Work items).  Reopening a finished item
#: happens only by a signal it answers (``attach``); a merged item is terminal.
_LIFECYCLE = {
    "open": ("preparing", "handed_off", "done", "dismissed"),
    "preparing": ("open", "awaiting_approval", "awaiting_counterparty", "handed_off", "done",
                  "dismissed"),
    "awaiting_approval": ("open", "preparing", "done", "handed_off"),
    "awaiting_counterparty": ("open", "done", "handed_off"),
    "handed_off": ("open", "done", "dismissed"),
    "done": (),
    "dismissed": (),
    "merged": (),
}

_STATUS_CHECK = ",".join(f"'{s}'" for s in STATUSES)
_KIND_CHECK = ",".join(f"'{k.value}'" for k in Kind)
_DDL = (
    """CREATE TABLE IF NOT EXISTS work_items (
    id                TEXT NOT NULL PRIMARY KEY,
    opened_source     TEXT NOT NULL,
    opened_canonical  TEXT NOT NULL,
    opened_at         TEXT NOT NULL,
    UNIQUE (opened_source, opened_canonical)
)""",
    f"""CREATE TABLE IF NOT EXISTS work_item_versions (
    item_id        TEXT NOT NULL REFERENCES work_items (id),
    version        INTEGER NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ({_STATUS_CHECK})),
    audience_kind  TEXT NOT NULL CHECK (audience_kind IN ({_KIND_CHECK})),
    statement      TEXT,
    reason         TEXT NOT NULL DEFAULT '',
    merged_into    TEXT REFERENCES work_items (id),
    cause          TEXT NOT NULL,
    written_at     TEXT NOT NULL,
    PRIMARY KEY (item_id, version),
    CHECK ((status = 'merged') = (merged_into IS NOT NULL))
)""",
    """CREATE TABLE IF NOT EXISTS work_item_audience (
    item_id  TEXT NOT NULL,
    version  INTEGER NOT NULL,
    member   TEXT NOT NULL,
    PRIMARY KEY (item_id, version, member),
    FOREIGN KEY (item_id, version) REFERENCES work_item_versions (item_id, version)
)""",
    "CREATE INDEX IF NOT EXISTS idx_work_item_audience_member ON work_item_audience (member)",
    """CREATE TABLE IF NOT EXISTS work_item_signals (
    item_id       TEXT NOT NULL REFERENCES work_items (id),
    source        TEXT NOT NULL,
    canonical_id  TEXT NOT NULL,
    relation      TEXT NOT NULL CHECK (relation IN ('answers','informs')),
    version       INTEGER NOT NULL,
    recorded_at   TEXT NOT NULL,
    PRIMARY KEY (item_id, source, canonical_id, relation)
)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS uk_work_item_answers ON work_item_signals"
    " (source, canonical_id) WHERE relation = 'answers'",
    "CREATE INDEX IF NOT EXISTS idx_work_item_signals_signal ON work_item_signals"
    " (source, canonical_id)",
    """CREATE TABLE IF NOT EXISTS work_item_identified (
    item_id     TEXT NOT NULL REFERENCES work_items (id),
    address     TEXT NOT NULL,
    contact_id  TEXT NOT NULL,
    noted_at    TEXT NOT NULL,
    PRIMARY KEY (item_id, address)
)""",
    """CREATE TABLE IF NOT EXISTS work_item_operator_links (
    item_id          TEXT NOT NULL REFERENCES work_items (id),
    version          INTEGER NOT NULL,
    source           TEXT NOT NULL,
    canonical_id     TEXT NOT NULL,
    related_item_id  TEXT,
    noted_at         TEXT NOT NULL,
    PRIMARY KEY (item_id, version, source, canonical_id)
)""",
    # W5, M5: with each decision (olo.canonical.processed_signals, same seq) the audience it
    # was judged for and every candidate item's version it was judged against.
    """CREATE TABLE IF NOT EXISTS work_decisions (
    source         TEXT NOT NULL,
    canonical_id   TEXT NOT NULL,
    seq            INTEGER NOT NULL,
    audience_kind  TEXT NOT NULL,
    audience       TEXT NOT NULL,
    candidates     TEXT NOT NULL,
    signals_through  INTEGER,
    item_id        TEXT,
    item_version   INTEGER,
    PRIMARY KEY (source, canonical_id, seq)
)""",
)
#: A47: what had been recorded when the decision was: the last record stored, and the item
#: answering the signal at its version.  NULL in the first: a decision from before they were kept.
_PLACE = (("signals_through", "INTEGER"), ("item_id", "TEXT"), ("item_version", "INTEGER"))
_APPEND_ONLY = ("work_items", "work_item_versions", "work_item_audience", "work_item_signals",
                "work_item_identified", "work_item_operator_links", "work_decisions")


def adopt(conn: sqlite3.Connection) -> None:
    """Migration (olo.store.migrate, in its transaction).  Idempotent."""
    for ddl in _DDL:
        conn.execute(ddl)
    known = {r[1] for r in conn.execute("PRAGMA table_info(work_decisions)")}
    for column, kind in _PLACE:
        if column not in known:
            conn.execute(f"ALTER TABLE work_decisions ADD COLUMN {column} {kind}")
    for table in _APPEND_ONLY:
        for op in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{op.lower()} BEFORE {op} ON {table}"
                f" BEGIN SELECT RAISE(ABORT, '{table} is append-only'); END")


class MergeRefused(ValueError):
    """W7/K5: not two current items of equal audience."""


@dataclass(frozen=True)
class ItemVersion:
    item_id: str
    version: int
    status: str
    kind: Kind
    audience: frozenset[str]
    statement: Optional[str]
    reason: str
    merged_into: Optional[str]
    cause: str
    written_at: str
    opened_source: str
    opened_canonical: str
    opened_at: str

    @property
    def finished(self) -> bool:
        return self.status in FINISHED

    @property
    def merged(self) -> bool:
        return self.status == MERGED


# ── Reading ──────────────────────────────────────────────────────────────────

def _audience(conn: sqlite3.Connection, item_id: str, version: int) -> frozenset[str]:
    return frozenset(r[0] for r in conn.execute(
        "SELECT member FROM work_item_audience WHERE item_id=? AND version=?",
        (item_id, version)))


def _row(conn: sqlite3.Connection, item_id: str, version: Optional[int]) -> Optional[tuple]:
    pick = "v.version=?" if version is not None else (
        "v.version=(SELECT MAX(version) FROM work_item_versions WHERE item_id=v.item_id)")
    return conn.execute(
        "SELECT v.item_id, v.version, v.status, v.audience_kind, v.statement, v.reason,"
        " v.merged_into, v.cause, v.written_at, w.opened_source, w.opened_canonical,"
        " w.opened_at FROM work_item_versions v JOIN work_items w ON w.id = v.item_id"
        f" WHERE v.item_id=? AND {pick}",
        (item_id, version) if version is not None else (item_id,)).fetchone()


def current(conn: sqlite3.Connection, item_id: str,
            version: Optional[int] = None) -> ItemVersion:
    """The item's current version (or *version*), as stored: what a reader is given of it is
    olo.purges.item_as_read's to say.  KeyError: no such item or version."""
    row = _row(conn, item_id, version)
    if row is None:
        raise KeyError(item_id)
    return ItemVersion(row[0], row[1], row[2], Kind(row[3]), _audience(conn, row[0], row[1]),
                       row[4], row[5], row[6], row[7], row[8], row[9], row[10], row[11])


def survivor(conn: sqlite3.Connection, item_id: str) -> str:
    """The item later signals go to: itself, or the end of its merge chain (W7)."""
    seen = {item_id}
    while True:
        now = current(conn, item_id)
        if not now.merged:
            return item_id
        item_id = now.merged_into
        if item_id in seen:
            raise MergeRefused(f"merge chain of {now.item_id} has a cycle")
        seen.add(item_id)


def merged_tree(conn: sqlite3.Connection, item_id: str) -> tuple[str, ...]:
    """The item and every item merged into it, at any depth (W7): whose signals, history and
    operator links the item reads as its own.  Merging moves nothing."""
    return tuple(r[0] for r in conn.execute(
        "WITH RECURSIVE tree(id) AS (SELECT ? UNION SELECT v.item_id FROM work_item_versions v"
        " JOIN tree ON v.merged_into = tree.id) SELECT id FROM tree ORDER BY id", (item_id,)))


def answering_item(conn: sqlite3.Connection, source: str, canonical: str) -> Optional[str]:
    """The item answering this signal, at the end of its merge chain (None: none answers)."""
    row = conn.execute("SELECT item_id FROM work_item_signals WHERE source=? AND"
                       " canonical_id=? AND relation=?", (source, canonical, ANSWERS)).fetchone()
    return survivor(conn, row[0]) if row else None


def blocked(item: ItemVersion) -> bool:
    """E3: expanded and not yet restated — never prepared nor shown as a candidate."""
    return item.statement is None and not item.merged


def unstated(conn: sqlite3.Connection, item: ItemVersion) -> bool:
    """Whether a statement is owed: the item is ``blocked``, a purge withholds the one it has
    (A31), or the rule's wording stands for one nothing could be written from (A59)."""
    from olo.purges import statement_owed
    return blocked(item) or statement_owed(conn, item.item_id)


def moved_since(conn: sqlite3.Connection, item_id: str, version: int,
                but: frozenset[tuple[str, str]] = frozenset()) -> bool:
    """Whether anything has been recorded on the item since *version* but its own words: written
    from the same messages (E4, A59), or withheld (A32).  *but*: signals whose joining the item does
    not count."""
    words = {RESTATED, NEUTRAL, *(joined(relation, *signal) for signal in but
                                  for relation in (ANSWERS, INFORMS))}
    return any(cause not in words and not cause.startswith(f"{SUPERSEDED} ")
               for (cause,) in conn.execute(
                   "SELECT cause FROM work_item_versions WHERE item_id=? AND version>?",
                   (item_id, version)))


def joined(relation: str, source: str, canonical: str) -> str:
    """Why a version was written that attached a signal alone."""
    return f"{relation} {source}:{canonical}"


def _identified(conn: sqlite3.Connection, item_id: str) -> dict[str, str]:
    return {address: contact for address, contact in conn.execute(
        "SELECT address, contact_id FROM work_item_identified WHERE item_id=?", (item_id,))}


def _as_identified(members: frozenset[str], known: dict[str, str]) -> frozenset[str]:
    from olo.discovery.audience import contact_member
    return frozenset(contact_member(known[m]) if m in known else m for m in members)


def readable(conn: sqlite3.Connection, item_id: str, version: int,
             viewers: frozenset[str]) -> bool:
    """E2: a view may read this version's text only if everyone it serves was in the version's
    audience (an address since identified as a contact is that contact).  The operator reads
    every version through ``current``."""
    if not viewers:
        return False
    known = _identified(conn, item_id)
    return _as_identified(viewers, known) <= _as_identified(
        current(conn, item_id, version).audience, known)


def readable_versions(conn: sqlite3.Connection, item_id: str,
                      viewers: frozenset[str]) -> list[ItemVersion]:
    """Every version of the item *viewers* may read (E2, E6), oldest first, without the words a
    purge withholds (A29)."""
    from olo.purges import item_as_read
    (top,) = conn.execute("SELECT MAX(version) FROM work_item_versions WHERE item_id=?",
                          (item_id,)).fetchone()
    return [item_as_read(conn, current(conn, item_id, v)) for v in range(1, (top or 0) + 1)
            if readable(conn, item_id, v, viewers)]


def usable(conn: sqlite3.Connection, item_id: str, version: int) -> bool:
    """A preparation result or proposal for *version* may be used (E5, W7): the version is
    still current, the item is neither merged nor finished, its statement is written, and it
    is not for handoff only (an undetermined or hidden audience, K1)."""
    try:
        now = current(conn, item_id)
    except KeyError:
        return False
    return now.version == version and not (now.merged or now.finished or blocked(now)
                                           or now.kind in HANDOFF_ONLY)


def operator_links(conn: sqlite3.Connection, item_id: str) -> list[dict]:
    """Operator-only (M4, M8): the private signals that stopped this item, and the item that
    answers each.  Never given to a model or to preparation.  An item merged into this one
    keeps its own links (``merged_tree``)."""
    return [{"version": v, "source": s, "signal": c, "related_item": r} for v, s, c, r in
            conn.execute("SELECT version, source, canonical_id, related_item_id FROM"
                         " work_item_operator_links WHERE item_id=? ORDER BY version",
                         (item_id,))]


# ── Writing ──────────────────────────────────────────────────────────────────

def _insert_version(conn: sqlite3.Connection, item_id: str, version: int, status: str,
                    kind: Kind, members: frozenset[str], statement: Optional[str], reason: str,
                    merged_into: Optional[str], cause: str, now: str) -> None:
    conn.execute(
        "INSERT INTO work_item_versions (item_id, version, status, audience_kind, statement,"
        " reason, merged_into, cause, written_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (item_id, version, status, kind.value, statement, reason[:500], merged_into,
         cause, now))
    conn.executemany("INSERT INTO work_item_audience (item_id, version, member) VALUES (?,?,?)",
                     [(item_id, version, m) for m in sorted(members)])


def _next(conn: sqlite3.Connection, prev: ItemVersion, now: str, cause: str, *,
          status: Optional[str] = None, kind: Optional[Kind] = None,
          members: Optional[frozenset[str]] = None, statement: object = ...,
          reason: Optional[str] = None, merged_into: Optional[str] = None) -> ItemVersion:
    """Append the next version.  A waiting proposal is superseded by any new version."""
    if status is None:
        status = "open" if prev.status == "awaiting_approval" else prev.status
    _insert_version(conn, prev.item_id, prev.version + 1, status, kind or prev.kind,
                    prev.audience if members is None else members,
                    prev.statement if statement is ... else statement,
                    prev.reason if reason is None else reason, merged_into, cause, now)
    return current(conn, prev.item_id)


def open_item(conn: sqlite3.Connection, source: str, canonical: str, kind: Kind,
              members: frozenset[str], statement: str, reason: str, now: str) -> str:
    """Open a new item from its opening signal, which it answers (W2: a second opening of the
    same canonical signal is refused by the database — sqlite3.IntegrityError)."""
    item_id = f"wi_{secrets.token_hex(12)}"
    conn.execute("INSERT INTO work_items (id, opened_source, opened_canonical, opened_at)"
                 " VALUES (?,?,?,?)", (item_id, source, canonical, now))
    _insert_version(conn, item_id, 1, "open", kind, members, statement, reason, None,
                    "opened", now)
    conn.execute("INSERT INTO work_item_signals (item_id, source, canonical_id, relation,"
                 " version, recorded_at) VALUES (?,?,?,?,1,?)",
                 (item_id, source, canonical, ANSWERS, now))
    return item_id


def attach(conn: sqlite3.Connection, item_id: str, source: str, canonical: str,
           relation: str, now: str, *, reopen: bool = False) -> ItemVersion:
    """Attach a signal (W3, W6): the version increases and a waiting proposal is superseded.
    An answered signal reopens a finished item only with *reopen*; an informing signal leaves
    its status.  Attaching never changes the audience (M5)."""
    prev = current(conn, item_id)
    if prev.merged:
        raise MergeRefused(f"{item_id} is merged; signals go to {survivor(conn, item_id)}")
    held = None
    if relation == ANSWERS:
        row = conn.execute("SELECT item_id FROM work_item_signals WHERE source=? AND"
                           " canonical_id=? AND relation=?", (source, canonical, ANSWERS)
                           ).fetchone()
        held = row[0] if row else None
        if held is not None and held not in merged_tree(conn, item_id):
            raise sqlite3.IntegrityError(f"{source}:{canonical} is answered by {held}")
    status = "open" if (reopen and relation == ANSWERS and prev.finished) else None
    new = _next(conn, prev, now, joined(relation, source, canonical), status=status)
    if held is None:          # an item of its merge tree already answers it: recorded there
        conn.execute("INSERT OR IGNORE INTO work_item_signals (item_id, source, canonical_id,"
                     " relation, version, recorded_at) VALUES (?,?,?,?,?,?)",
                     (item_id, source, canonical, relation, new.version, now))
    return new


def stop(conn: sqlite3.Connection, item_id: str, source: str, canonical: str, now: str,
         related_item: Optional[str] = None) -> Optional[ItemVersion]:
    """M4: a private signal concerns this shared item.  An unfinished item takes a new version,
    is handed off with the neutral reason and any waiting proposal is superseded; the link is
    recorded for the operator only.  A finished item is unaffected (None)."""
    prev = current(conn, item_id)
    if prev.finished or prev.merged:
        return None
    new = _next(conn, prev, now, "stopped", status="handed_off", reason=STOPPED_REASON)
    conn.execute("INSERT INTO work_item_operator_links (item_id, version, source, canonical_id,"
                 " related_item_id, noted_at) VALUES (?,?,?,?,?,?)",
                 (item_id, new.version, source, canonical, related_item, now))
    return new


def supersede(conn: sqlite3.Connection, item_id: str, cause: str, now: str) -> ItemVersion:
    """A32: nothing prepared or proposed for the item so far may be used.  One waiting for
    approval is open again."""
    return _next(conn, current(conn, item_id), now, cause)


def transition(conn: sqlite3.Connection, item_id: str, version: int, status: str,
               reason: str, now: str) -> bool:
    """A lifecycle change made by preparation, approval or execution (X3, X4), judged against
    *version*: False — nothing written — when the item moved on or the change is not allowed
    (reopening is a signal's, ``attach``; ``merged`` is ``merge``'s)."""
    prev = current(conn, item_id)
    if prev.version != version or status not in _LIFECYCLE[prev.status]:
        return False
    if (blocked(prev) or prev.kind in HANDOFF_ONLY) and status not in _UNPREPARED:
        return False                   # E3: not prepared until restated; K1: handoff only
    _next(conn, prev, now, f"status {status}", status=status, reason=reason)
    return True


def _merged_state(keep: ItemVersion, gone: ItemVersion) -> tuple[Optional[str], str]:
    """T4: the survivor's status and reason.  A handoff on either item stands; only a safe
    stop's neutral reason crosses to the other item (E1: a reason is written for its own
    item's audience).  Otherwise unfinished work keeps the survivor unfinished."""
    if keep.status == "handed_off":
        return None, keep.reason
    if gone.status == "handed_off":
        return "handed_off", STOPPED_REASON if gone.reason == STOPPED_REASON else ""
    if keep.finished and not gone.finished:
        return "open", keep.reason
    return None, keep.reason


def merge(conn: sqlite3.Connection, a: str, b: str, linked: bool, now: str) -> str:
    """W7: merge two current items of equal audience (K5); the earlier-opened survives, the
    other becomes ``merged`` into it, both versions increase.  The survivor takes the other's
    identified addresses (the same parties) and its state follows T4.  Returns the survivor."""
    from olo.discovery.audience import equal_audiences
    first, second = (current(conn, i) for i in (a, b))
    if a == b or first.merged or second.merged:
        raise MergeRefused("only two distinct current items merge")
    mine, theirs = _identified(conn, a), _identified(conn, b)
    if any(theirs[k] != v for k, v in mine.items() if k in theirs):
        raise MergeRefused("one address is identified as two contacts")
    known = {**mine, **theirs}
    if not equal_audiences(first.kind, _as_identified(first.audience, known), second.kind,
                           _as_identified(second.audience, known), linked):
        raise MergeRefused("audiences differ")
    keep, gone = sorted((first, second), key=lambda v: (v.opened_at, v.item_id))
    for address, contact in sorted(_identified(conn, gone.item_id).items()):
        identify(conn, keep.item_id, address, contact, now)
    status, reason = _merged_state(keep, gone)
    _next(conn, keep, now, f"merged {gone.item_id} into this", status=status, reason=reason)
    _next(conn, gone, now, f"merged into {keep.item_id}", status=MERGED,
          merged_into=keep.item_id)
    return keep.item_id


def identify(conn: sqlite3.Connection, item_id: str, address: str, contact_id: str,
             now: str) -> None:
    """Record that an unsettled address member is this contact (not an expansion)."""
    conn.execute("INSERT OR IGNORE INTO work_item_identified (item_id, address, contact_id,"
                 " noted_at) VALUES (?,?,?,?)", (item_id, address, contact_id, now))


def restate_audience(conn: sqlite3.Connection, item_id: str, kind: Kind,
                     members: frozenset[str], identified: dict[str, str],
                     now: str) -> Optional[ItemVersion]:
    """M5, E3, K3: settlement or an upgrade changed the visible parties of a signal this item
    answers.  *identified* maps address members to the contacts they settled to: the same
    party (earlier versions stay readable).  No one is removed.  Any other change — a newly
    found party, or a new kind — expands the item: one new version with the new audience, no
    statement and any waiting proposal superseded.  None when nothing changed."""
    prev = current(conn, item_id)
    for address, contact in sorted(identified.items()):
        if address in prev.audience:
            identify(conn, item_id, address, contact, now)
    kept, final, expanded = _widened(prev, _identified(conn, item_id), kind, members)
    if not expanded and kept == prev.audience:
        return None
    if not expanded:
        return _next(conn, prev, now, "address identified", members=kept)
    # K3, T4: a handoff made only because identity was unknown ends once it is known (a
    # handoff-only item is handed off for nothing else: it is never a candidate).
    status = "open" if (prev.kind in HANDOFF_ONLY and kind not in HANDOFF_ONLY
                        and prev.status == "handed_off") else None
    # E3/E4: nothing written for the narrower audience is carried into the wider one.
    return _next(conn, prev, now, "audience expanded", status=status, kind=kind,
                 members=final, statement=None, reason="")


def _widened(prev: ItemVersion, known: dict[str, str], kind: Kind,
             members: frozenset[str]) -> tuple[frozenset[str], frozenset[str], bool]:
    """``(audience as identified, audience after adding members, whether that expands)``."""
    kept = _as_identified(prev.audience, known)
    final = kept | frozenset(members)
    return kept, final, final != kept or kind != prev.kind


def expands(conn: sqlite3.Connection, item_id: str, kind: Kind, members: frozenset[str],
            identified: dict[str, str]) -> bool:
    """Whether ``restate_audience`` with these arguments would expand the item (read only)."""
    prev = current(conn, item_id)
    known = {**_identified(conn, item_id),
             **{a: c for a, c in identified.items() if a in prev.audience}}
    return _widened(prev, known, kind, members)[2]


def write_statement(conn: sqlite3.Connection, item_id: str, version: int, statement: str,
                    reason: str, now: str) -> bool:
    """E4, A31: write the statement of an expanded item, or of one whose statement a purge
    withholds, judged on *version* (False: nothing written — the item moved on, or has a
    statement already)."""
    prev = current(conn, item_id)
    if prev.version != version or not unstated(conn, prev) or not statement.strip():
        return False
    _next(conn, prev, now, RESTATED, statement=statement, reason=reason)
    return True


def write_neutral(conn: sqlite3.Connection, item_id: str, now: str) -> bool:
    """A59: the rule's own wording for an expanded item whose audience can read none of its
    messages, which the caller has established.  It is ``blocked`` no longer, and still owed a
    statement."""
    prev = current(conn, item_id)
    if not blocked(prev):
        return False
    _next(conn, prev, now, NEUTRAL, statement=CHECK, reason="")
    return True
