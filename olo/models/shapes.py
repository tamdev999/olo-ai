"""olo/models/shapes.py — the typed shape a structured model answer must have.

A shape names each field and the check its value must pass.  Every named field is required;
a field the shape does not name is dropped, never stored, so a model that volunteers more
(a confidence figure, say) cannot put it in the record.  A value that fails is no answer.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

__all__ = [
    "Invalid",
    "Shape",
    "choice",
    "names",
    "names_or",
    "objects",
    "pairs",
    "text",
]

Check = Callable[[object], object]


class Invalid(ValueError):
    """The answer does not have the shape asked for."""


def text(max_len: int, *, required: bool = False) -> Check:
    """Text of at most *max_len* characters, stripped; *required*: not blank."""
    def check(value: object) -> str:
        if not isinstance(value, str) or len(value) > max_len:
            raise Invalid(f"expected text of at most {max_len} characters")
        if required and not value.strip():
            raise Invalid("expected text, not a blank")
        return value.strip()
    return check


def choice(*allowed: str) -> Check:
    def check(value: object) -> str:
        if value not in allowed:
            raise Invalid(f"expected one of {', '.join(allowed)}")
        return str(value)
    return check


def names(max_items: int = 64) -> Check:
    def check(value: object) -> tuple[str, ...]:
        if (not isinstance(value, list) or len(value) > max_items
                or not all(isinstance(v, str) for v in value)):
            raise Invalid("expected a list of names")
        return tuple(value)
    return check


def pairs(max_items: int = 64) -> Check:
    def check(value: object) -> tuple[tuple[str, str], ...]:
        if not isinstance(value, list) or len(value) > max_items or not all(
                isinstance(p, list) and len(p) == 2 and all(isinstance(v, str) for v in p)
                for p in value):
            raise Invalid("expected a list of name pairs")
        return tuple((p[0], p[1]) for p in value)
    return check


def names_or(word: str, max_items: int = 64) -> Check:
    """A list of names, or the one word *word*; a list of that word alone is the word."""
    listed = names(max_items)

    def check(value: object) -> object:
        return word if value in (word, [word]) else listed(value)
    return check


def objects(*fields: tuple[str, Check], max_items: int = 64) -> Check:
    """A list of objects, each with *fields*; anything else in one is dropped."""
    def check(value: object) -> tuple[dict[str, object], ...]:
        if not isinstance(value, list) or len(value) > max_items:
            raise Invalid("expected a list of objects")
        return tuple(_checked(v, fields) for v in value)
    return check


def _checked(value: object, fields: tuple[tuple[str, Check], ...]) -> dict[str, object]:
    if not isinstance(value, dict):
        raise Invalid("expected an object")
    out: dict[str, object] = {}
    for name, check in fields:
        if name not in value:
            raise Invalid(f"missing field {name}")
        out[name] = check(value[name])
    return out


@dataclass(frozen=True)
class Shape:
    """Field name → check, in order, and an example answer shown to the model."""
    fields: tuple[tuple[str, Check], ...]
    example: Mapping[str, object]

    def validate(self, value: object) -> dict[str, object]:
        return _checked(value, self.fields)
