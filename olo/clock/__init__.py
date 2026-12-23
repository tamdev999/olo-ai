"""olo.clock — the clock: a due signal for what has come due with nothing changed (Fable's W8, A6,
A20, A30, A44–A49; specification §6, The clock).

* ``firings``     — the record of every firing, and the due signal stored with it.
* ``commitments`` — a commitment whose due time has come (A6).
* ``threads``     — a conversation whose last message nothing has followed (A46–A49).
* ``policy``      — for how long, by source, as the owner approved it (A45).
* ``unread``      — what holds the clock: a message Olo has not finished reading (A44).
* ``scan``        — the scheduled scan that fires, and what a due signal says when it is read.

A due signal is no message: it is not an interaction with a counterparty, has no entry in a
timeline and is no document of memory.
"""
from olo.clock.firings import COMMITMENT, KIND, THREAD, Firing, adopt, concerns, fired, summary
from olo.clock.scan import basis, fire, held, held_back, says, silenced, stands_for

__all__ = ["COMMITMENT", "KIND", "THREAD", "Firing", "adopt", "basis", "concerns", "fire", "fired",
           "held", "held_back", "says", "silenced", "stands_for", "summary"]
