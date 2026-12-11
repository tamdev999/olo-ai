"""olo/quotes.py — whether a quote is someone's own words.

``verbatim(message, quote)``: *quote* is a run of *message*, ignoring case, spacing, the kind of
quotation marks and dashes, and punctuation at its edges; at least three characters.  A model
that grounds a claim in a customer's words must quote them; this is how the quote is checked.

No side effects at import time.
"""

from __future__ import annotations

import re

__all__ = ["verbatim"]

_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                         "–": "-", "—": "-", " ": " "})
_SPACE = re.compile(r"\s+")
_EDGES = " \t\n\"'.,;:!?…()[]"


def _plain(text: str) -> str:
    return _SPACE.sub(" ", text.translate(_QUOTES)).casefold().strip()


def verbatim(message: str, quote: str) -> bool:
    """*quote* is the customer's own words: a run of *message*, ignoring case, spacing, the
    kind of quotation marks and dashes, and punctuation at its edges.  At least three
    characters."""
    words = _plain(quote).strip(_EDGES)
    return len(words) >= 3 and words in _plain(message)
