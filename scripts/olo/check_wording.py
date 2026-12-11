#!/usr/bin/env python3
"""Build check for invariant I1: no Olo code inspects natural-language wording to route,
reject, interpret or select an action.

Usage: python scripts/olo/check_wording.py [ROOT]      (exit 0 clean, 1 findings)
       python scripts/olo/check_wording.py --list [ROOT]   (print every site found)

Every site below, in the production package olo/ (the vendored Hindsight reference file
excepted), must be on the allowlist ``scripts/olo/wording_allowlist.txt`` with a technical
purpose:

  regex            a call of ``re.compile``, ``re.match``, ``re.search``, ``re.fullmatch``,
                   ``re.findall``, ``re.finditer``, ``re.sub``, ``re.subn`` or ``re.split``
  normalised-text  a keyword test on case-normalised text: ``x in s.lower()``,
                   ``s.casefold() in WORDS``, ``s.upper().startswith(...)`` and the like

An allowlist line is ``path | scope | kind | count | category | purpose``: *scope* is the
enclosing function or class (``<module>`` at top level) and *count* the number of such sites
there, so moving code within a function needs no change, while a new site, or one in a new
place, fails until it is reviewed and listed.  *category* is one of CATEGORIES.  An allowlist
line that matches nothing also fails, so the list cannot outgrow the code.

Limitations: the check is syntactic.  It does not see a keyword list consulted without case
normalisation in the same expression (``if word in WORDS`` over pre-lowered tokens), string
methods such as ``str.find`` or ``str.split`` used to classify text, matching through a third-
party library, or wording decisions delegated to data files.  It proves that every regular
expression and every case-normalised keyword test has a reviewed technical purpose; it does
not prove the absence of every other way to read wording.  Review covers the rest.
"""

from __future__ import annotations

import ast
import sys
from collections import Counter
from pathlib import Path

PACKAGE = "olo"
EXCLUDED = frozenset({"olo/m3/hindsight/hindsight_config_vendored.py"})
ALLOWLIST = Path("scripts/olo/wording_allowlist.txt")
CATEGORIES = frozenset({
    "identifier",       # ids, keys, addresses, names of sources, kinds, accounts, URLs
    "format",           # machine formats: dates, times, durations, RRULE, templates, whitespace
    "mime",             # MIME structure: types, charsets, folding, dispositions, HTML tags
    "quoted-history",   # removing quoted earlier messages from an email body
    "redaction",        # removing secrets and control characters from logs and displays
    "carried-forward",  # benchmark-era code the specification keeps until X1 (section 10)
})
_RE_FUNCS = frozenset({"compile", "match", "search", "fullmatch", "findall", "finditer",
                       "sub", "subn", "split"})
_NORMALISE = frozenset({"lower", "casefold", "upper"})

Site = tuple[str, str, str]           # (path, scope, kind)


def _normalised(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in _NORMALISE)


class _Finder(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path, self.scope, self.sites = path, [], Counter()

    def _add(self, kind: str) -> None:
        self.sites[(self.path, ".".join(self.scope) or "<module>", kind)] += 1

    def _scoped(self, node) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        if (isinstance(f, ast.Attribute) and f.attr in _RE_FUNCS
                and isinstance(f.value, ast.Name) and f.value.id in ("re", "regex")):
            self._add("regex")
        if (isinstance(f, ast.Attribute) and f.attr in ("startswith", "endswith")
                and _normalised(f.value)):
            self._add("normalised-text")
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        if any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops) and (
                _normalised(node.left) or any(_normalised(c) for c in node.comparators)):
            self._add("normalised-text")
        self.generic_visit(node)


def sites(root: Path) -> Counter:
    found: Counter = Counter()
    for path in sorted((root / PACKAGE).rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if "__pycache__" in path.parts or rel in EXCLUDED:
            continue
        finder = _Finder(rel)
        finder.visit(ast.parse(path.read_text(encoding="utf-8-sig"), filename=rel))
        found.update(finder.sites)
    return found


def allowlist(root: Path) -> tuple[dict[Site, int], list[str]]:
    allowed: dict[Site, int] = {}
    errors = []
    path = root / ALLOWLIST
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 6 or not parts[3].isdigit() or not parts[5]:
            errors.append(f"{ALLOWLIST}:{n}: expected 'path | scope | kind | count | category | purpose'")
            continue
        site = (parts[0], parts[1], parts[2])
        if parts[4] not in CATEGORIES:
            errors.append(f"{ALLOWLIST}:{n}: unknown category {parts[4]!r}")
        if site in allowed:
            errors.append(f"{ALLOWLIST}:{n}: duplicate entry for {' | '.join(site)}")
        allowed[site] = int(parts[3])
    return allowed, errors


def check(root: Path) -> list[str]:
    found = sites(root)
    allowed, findings = allowlist(root)
    for site, n in sorted(found.items()):
        if site not in allowed:
            findings.append(f"{site[0]}: {n} {site[2]} site(s) in {site[1]} not on the allowlist")
        elif allowed[site] != n:
            findings.append(f"{site[0]}: {n} {site[2]} site(s) in {site[1]}; the allowlist "
                            f"reviewed {allowed[site]}")
    for site in sorted(set(allowed) - set(found)):
        findings.append(f"{ALLOWLIST}: {' | '.join(site)} matches nothing; remove it")
    return findings


def main(argv: list[str]) -> int:
    args = argv[1:]
    listing = "--list" in args
    args = [a for a in args if a != "--list"]
    root = Path(args[0] if args else Path(__file__).resolve().parents[2])
    if listing:
        for (path, scope, kind), n in sorted(sites(root).items()):
            print(f"{path} | {scope} | {kind} | {n}")
        return 0
    findings = check(root)
    for f in findings:
        print(f)
    print(f"check_wording: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
