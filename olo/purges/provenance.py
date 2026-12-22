"""olo/purges/provenance.py — which derived texts a purge reaches (Fable's A29, A34).

By provenance alone; no wording is read.  A text is reached when its request was shown a message
the purge covers, or a text the purge reaches; so the rule is followed to its end.

* **Where what was shown is recorded, that decides** (``derived_texts``).
* **Where it is not, the conservative rule does.**  The messages it may have been shown: its source
  message, each earlier message of that one's thread, and every member of a work item the source
  belongs to.  The texts: those of the same work item; the statement of each candidate of the pass
  that wrote it; and, for a pass that served one counterparty, the wording of every commitment to
  them.  A pass that served one party alone is that party's own, whichever pass it was; one that
  served several is shown no one's commitments (M2) and is not reached through one.
* **Order.**  Everything stored when a purge is recorded was written before it.  For a purge an
  earlier build recorded the order is not known and the purge wins, save for what is written from
  a message that itself was stored only afterwards.
"""
from __future__ import annotations

import functools
import json
import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from typing import Optional

from olo.purges.derived import (
    COMMITMENT,
    DECISION,
    ITEM,
    OUTCOME,
    PROMISES,
    Shown,
    Text,
    reason_of,
    statement_of,
    wording_of,
)
from olo.purges.rule import first_stored, message_of, purge_of

__all__ = ["Provenance"]

Signal = tuple[str, str]
_CONTACT = "contact:"


class Provenance:
    """What each derived text was written from, read once for one purge, in its transaction."""

    def __init__(self, conn: sqlite3.Connection, purge: int) -> None:
        self.conn, self.purge = conn, purge
        self._listed = {Text(kind, tuple(json.loads(key))): Shown.loads(shown)
                        for kind, key, shown in conn.execute(
                            "SELECT kind, key, shown FROM derived_texts")}
        self._survivor = dict(conn.execute("SELECT item_id, merged_into FROM work_item_versions"
                                           " WHERE merged_into IS NOT NULL").fetchall())
        self._absorbed: dict[str, list[str]] = defaultdict(list)
        for item, into in self._survivor.items():
            self._absorbed[into].append(item)
        for name in ("covers", "_threads", "_near", "_items", "_members", "_stated",
                     "_worded_for"):
            setattr(self, name, functools.cache(getattr(self, name)))

    # ── What the purge reaches ───────────────────────────────────────────────

    def covers(self, signal: Signal) -> bool:
        """The purge is the first to cover this message: an earlier one's is withheld already,
        and was from every request since."""
        return purge_of(self.conn, *signal) == self.purge

    def reached(self) -> frozenset[Text]:
        """Every text this purge reaches and no earlier one did."""
        from_text: dict[Text, list[Text]] = defaultdict(list)
        found: set[Text] = set()
        earlier = {Text(kind, tuple(json.loads(key))) for kind, key in self.conn.execute(
            "SELECT kind, key FROM withheld_texts")}
        for text, source in self._texts():
            if text in earlier or not self._written_before(source):
                continue
            shown = self._listed.get(text) or self._could_be_shown(text, source)
            for other in shown.texts:
                from_text[other].append(text)
            if any(self.covers(s) for s in shown.signals):
                found.add(text)
        todo = list(found)
        while todo:
            for text in from_text[todo.pop()]:
                if text not in found:
                    found.add(text)
                    todo.append(text)
        return frozenset(found)

    def reaches_proposal(self, item_id: str, reached: frozenset[Text]) -> bool:
        """A32: whether what is being prepared or proposed for an item is reached.  What its
        preparation is shown is not recorded."""
        shown = self._of_item(item_id)
        return any(self.covers(s) for s in shown.signals) or bool(shown.texts & reached)

    def _written_before(self, source: Optional[Signal]) -> bool:
        return source is None or first_stored(self.conn, *source) < self.purge

    # ── Every derived text ───────────────────────────────────────────────────

    def _texts(self) -> Iterator[tuple[Text, Optional[Signal]]]:
        """Each text, and the message it was written from."""
        for item, version, source, canonical in self.conn.execute(
                "SELECT v.item_id, v.version, w.opened_source, w.opened_canonical FROM"
                " work_item_versions v JOIN work_items w ON w.id=v.item_id").fetchall():
            text = Text(ITEM, (item, version))
            if text in (statement_of(self.conn, item, version)
                        | reason_of(self.conn, item, version)):
                yield text, (source, canonical)
        for source, canonical, seq, evidence in self.conn.execute(
                "SELECT source, canonical_id, seq, evidence FROM decision_evidence WHERE"
                " decider<>'rule'").fetchall():
            said = json.loads(evidence)
            passes = {"shared", *said["participants"], *(r[0] for r in (
                self.conn.execute("SELECT member FROM participant_evidence WHERE source=? AND"
                                  " canonical_id=? AND seq=?", (source, canonical, seq)))),
                      *(("selection",) if said["selections"] else ())}
            for view in sorted(passes):
                yield Text(DECISION, (source, canonical, seq, view)), (source, canonical)
        for outcome, source, canonical in self.conn.execute(
                "SELECT DISTINCT o.id, o.source, o.canonical_id FROM commitment_outcomes o JOIN"
                " commitment_assertions a ON a.outcome_id=o.id WHERE a.promise IS NOT NULL AND"
                " a.worded_by IS NULL").fetchall():
            yield Text(PROMISES, (outcome,)), (source, canonical)
        yield from self._direct()

    def _direct(self) -> Iterator[tuple[Text, Optional[Signal]]]:
        """What the memory tables hold, when they exist (olo.memory.schema)."""
        from olo.participants import _has_table
        if not _has_table(self.conn, "outcome_records"):
            return
        for cid, version, handle in self.conn.execute(
                "SELECT commitment_id, version, source_handle FROM business_commitment_versions"
                " WHERE outcome_id IS NULL").fetchall():
            yield Text(COMMITMENT, (cid, version)), self._named(handle)
        for oid, handle in self.conn.execute(
                "SELECT id, source_handle FROM outcome_records").fetchall():
            yield Text(OUTCOME, (oid,)), self._named(handle)

    def _named(self, handle: str) -> Optional[Signal]:
        """The message a source handle names; a provider record's version, the one it is from."""
        from olo.signals import parse_signal_handle
        if handle.startswith("ledger:"):
            record, _, version = handle[len("ledger:"):].rpartition(":v")
            row = self.conn.execute("SELECT notes FROM provider_record_versions WHERE"
                                    " record_id=? AND version=?", (record, version)).fetchone()
            handle = (row[0] if row else None) or ""
        found = parse_signal_handle(handle)
        kind = found and self.conn.execute("SELECT kind FROM signals WHERE source=? AND"
                                           " external_id=?", found).fetchone()
        return (found[0], message_of(kind[0], found[1])) if kind else None

    # ── The conservative rule ────────────────────────────────────────────────

    def _could_be_shown(self, text: Text, source: Optional[Signal]) -> Shown:
        if text.kind == ITEM:
            return self._of_item(text.key[0])
        near = self._near(source) if source else frozenset()
        if text.kind in (PROMISES, COMMITMENT):
            return Shown(near)                         # shown messages alone (C4)
        texts = {t for item in (self._items(source) if source else ())
                 for t in self._stated(item)}
        if text.kind == OUTCOME:
            (contact,) = self.conn.execute("SELECT contact_id FROM outcome_records WHERE id=?",
                                           text.key).fetchone()
            return Shown(near, frozenset(texts | self._worded_for(contact)))
        *signal, seq, view = text.key
        return Shown(near, frozenset(texts | self._judging(tuple(signal), seq, view)))

    def _of_item(self, item_id: str) -> Shown:
        """What a text of the item could be shown: its members and their threads, its other
        texts, what the pass that opened it was judged against, and, when it serves one
        counterparty, their commitments."""
        from olo.discovery.items import current
        item = current(self.conn, self._whole(item_id))
        texts = set(self._stated(item.item_id))
        for source, canonical, seq in self.conn.execute(
                "SELECT d.source, d.canonical_id, d.seq FROM decision_evidence d JOIN work_items"
                " w ON w.opened_source=d.source AND w.opened_canonical=d.canonical_id WHERE"
                " w.id=? AND d.decision='opened'", (item_id,)).fetchall():
            texts |= self._judging((source, canonical), seq, "shared")
        if len(item.audience) == 1:
            texts |= self._for(next(iter(item.audience)))
        return Shown(frozenset(s for m in self._members(item.item_id) for s in self._near(m)),
                     frozenset(texts))

    def _judging(self, signal: Signal, seq: int, view: str) -> set[Text]:
        """The texts a decision's pass could be shown: the statements of the candidates everyone
        it served may read (E2), and the commitments of the one counterparty it served."""
        from olo.discovery.audience import signal_audience
        from olo.discovery.candidates import selection_view
        from olo.discovery.items import readable
        row = self.conn.execute("SELECT audience, candidates FROM work_decisions WHERE source=?"
                                " AND canonical_id=? AND seq=?", (*signal, seq)).fetchone()
        audience, candidates = (json.loads(row[0]), json.loads(row[1])) if row else ([], [])
        served = frozenset(audience if view in ("shared", "selection") else (view,))
        if view == "selection":
            sig = signal_audience(self.conn, *signal)
            served = selection_view(sig) if sig else served
        return {t for item, version in candidates
                if not served or readable(self.conn, item, version, served)
                for t in statement_of(self.conn, item, version)} | (
            self._for(min(served)) if len(served) == 1 else set())

    def _for(self, member: str) -> frozenset[Text]:
        return self._worded_for(member[len(_CONTACT):]) if member.startswith(_CONTACT) \
            else frozenset()

    def _worded_for(self, contact: str) -> frozenset[Text]:
        from olo.participants import _has_table
        if not _has_table(self.conn, "business_commitment_versions"):
            return frozenset()
        return frozenset(t for cid, version in self.conn.execute(
            "SELECT v.commitment_id, v.version FROM business_commitment_versions v JOIN"
            " business_commitments c ON c.id=v.commitment_id WHERE c.contact_id=?",
            (contact,)).fetchall() for t in wording_of(self.conn, cid, version))

    def _stated(self, item_id: str) -> frozenset[Text]:
        """Every text of the item and of those merged into it."""
        return frozenset(t for part in self._parts(item_id) for (version,) in self.conn.execute(
            "SELECT version FROM work_item_versions WHERE item_id=?", (part,)).fetchall()
            for t in (statement_of(self.conn, part, version)
                      | reason_of(self.conn, part, version)))

    def _whole(self, item_id: str) -> str:
        """The item it was merged into, to the end; itself when it was not."""
        while item_id in self._survivor:
            item_id = self._survivor[item_id]
        return item_id

    def _parts(self, item_id: str) -> list[str]:
        """The item and every one merged into it.  The merges are read once for the purge."""
        parts = [item_id]
        for part in parts:
            parts += self._absorbed.get(part, ())
        return parts

    def _members(self, item_id: str) -> frozenset[Signal]:
        return frozenset(tuple(s) for part in self._parts(item_id) for s in self.conn.execute(
            "SELECT source, canonical_id FROM work_item_signals WHERE item_id=?",
            (part,)).fetchall())

    def _items(self, signal: Signal) -> frozenset[str]:
        """The work items the message belongs to, each as the item it was merged into."""
        return frozenset(self._whole(r[0]) for r in self.conn.execute(
            "SELECT DISTINCT item_id FROM work_item_signals WHERE source=? AND canonical_id=?",
            signal).fetchall())

    def _near(self, signal: Signal) -> frozenset[Signal]:
        """The message, the earlier ones of its thread, and its work items' members."""
        threads, places = self._threads(signal[0])
        thread, at = places.get(signal[1], ("", ""))
        return frozenset({signal, *((signal[0], other) for other, when in threads.get(thread, ())
                                    if when < at),
                          *(m for item in self._items(signal) for m in self._members(item))})

    def _threads(self, source: str) -> tuple[dict[str, list[tuple[str, str]]],
                                             dict[str, tuple[str, str]]]:
        """The source's threads (id → its messages and when each was sent), and each message's
        place: its thread and when it was sent.  Read once: a message is not looked up."""
        threads: dict[str, list[tuple[str, str]]] = defaultdict(list)
        places: dict[str, tuple[str, str]] = {}
        for record, kind, thread, at in self.conn.execute(
                "SELECT external_id, kind, json_extract(payload, '$.thread_id'), occurred_at"
                " FROM signals WHERE source=?", (source,)):
            if thread:
                message = message_of(kind, record)
                threads[thread].append((message, at))
                places[message] = (thread, max(at, places.get(message, ("", ""))[1]))
        return threads, places
