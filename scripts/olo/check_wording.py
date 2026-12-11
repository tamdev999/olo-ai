#!/usr/bin/env python3
"""Build check for invariant I1: no Olo code inspects natural-language wording to route,
reject, interpret or select an action.

Usage: python scripts/olo/check_wording.py [ROOT]      (exit 0 clean, 1 findings)
       python scripts/olo/check_wording.py --list [ROOT]   (print every site found)

Every site below, in the production package olo/ (the vendored Hindsight reference file
excepted), must be on the allowlist ``scripts/olo/wording_allowlist.txt`` with a technical
purpose:

  regex            a matching call of ``re`` or ``regex`` (compile, match, search, fullmatch,
                   findall, finditer, sub, subn, split): through the module under any alias
                   (``import re as rx; rx.search``) or a function imported from it
                   (``from re import compile``)
  pattern          ``fnmatch.fnmatch``, ``fnmatchcase``, ``filter`` or ``translate``, likewise
  normalised-text  a test on case-normalised text: ``x in s.lower()``, ``s.casefold() in
                   WORDS``, ``s.upper().startswith(...)``, also through method chains
                   (``s.lower().split()``) and through names bound to normalised text earlier
                   in the same function (``low = s.lower()`` ... ``"word" in low``; a ``for``
                   or comprehension over it binds its tokens too)
  keyword          a word literal (three letters in a row) tested with ``in`` against a
                   non-literal (``"cancel" in text``, case-sensitive), or passed to ``find``,
                   ``rfind``, ``index``, ``rindex``, ``count``, ``partition``, ``rpartition``,
                   ``split`` or ``rsplit``

An allowlist line is ``path | scope | kind | count | category | purpose``: *scope* is the
enclosing function or class (``<module>`` at top level) and *count* the number of such sites
there, so moving code within a function needs no change, while a new site, or one in a new
place, fails until it is reviewed and listed.  *category* is one of CATEGORIES.  An allowlist
line that matches nothing also fails, so the list cannot outgrow the code.

Limitations: the check is syntactic, and deliberately not a semantic analysis.  It does not
see normalised text passed between functions, stored in attributes or containers, or bound
at module level and read inside a function; ``==`` comparisons with a word
(``subject == "cancel"``); ``startswith`` / ``endswith`` with a literal on text that was not
case-normalised; a keyword list held in a variable (``any(w in text for w in WORDS)``);
``str.replace`` or ``str.translate``; matching through other libraries; or wording
decisions delegated to data files or prompts.  ``keyword`` also flags many tests that are
not about wording at all (dict keys, table columns), which the allowlist records as
``field``.  The check proves that every site of the kinds above has a reviewed purpose; it
does not prove that no other code reads wording.  Review covers the rest.
"""

from __future__ import annotations

import ast
import re
import sys
from collections import Counter
from pathlib import Path

PACKAGE = "olo"
EXCLUDED = frozenset({"olo/m3/hindsight/hindsight_config_vendored.py"})
ALLOWLIST = Path("scripts/olo/wording_allowlist.txt")
CATEGORIES = frozenset({
    "identifier",       # ids, keys, addresses, names of sources, kinds, accounts, URLs
    "field",            # presence of a dict key, JSON field, table column or command switch
    "format",           # machine formats: dates, times, durations, RRULE, templates, whitespace
    "mime",             # MIME structure: types, charsets, folding, dispositions, HTML tags
    "quoted-history",   # removing quoted earlier messages from an email body
    "redaction",        # removing secrets and control characters from logs and displays
    "carried-forward",  # benchmark-era code the specification keeps until X1 (section 10)
})
_RE_FUNCS = frozenset({"compile", "match", "search", "fullmatch", "findall", "finditer",
                       "sub", "subn", "split"})
_PATTERN_MODULES = {"re": _RE_FUNCS, "regex": _RE_FUNCS,
                    "fnmatch": frozenset({"fnmatch", "fnmatchcase", "filter", "translate"})}
_NORMALISE = frozenset({"lower", "casefold", "upper"})
#: String methods that look for a literal inside text.
_SEARCH = frozenset({"find", "rfind", "index", "rindex", "count", "partition", "rpartition",
                     "split", "rsplit"})
_WORD = re.compile(r"[A-Za-z]{3}")
_LITERALS = (ast.Constant, ast.Tuple, ast.List, ast.Set, ast.Dict)

Site = tuple[str, str, str]           # (path, scope, kind)


def _imports(tree: ast.AST) -> tuple[dict[str, str], dict[str, str]]:
    """``(module aliases, imported functions)``: every local name bound to a pattern module
    (``import re as rx``) or to one of its matching functions (``from re import compile``),
    mapped to the module it came from."""
    modules: dict[str, str] = {}
    funcs: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name in _PATTERN_MODULES:
                    modules[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module in _PATTERN_MODULES:
            for a in node.names:
                if a.name in _PATTERN_MODULES[node.module]:
                    funcs[a.asname or a.name] = node.module
    return modules, funcs


class _Finder(ast.NodeVisitor):
    """Sites in one module.  Normalised text is followed through names within a scope: a name
    bound to ``s.lower()`` (or to a token of it, in a ``for`` or a comprehension) is
    normalised text where it is tested later."""

    def __init__(self, path: str, tree: ast.AST) -> None:
        self.path, self.scope, self.sites = path, [], Counter()
        self.modules, self.funcs = _imports(tree)
        self.lowered: list[set[str]] = [set()]

    def _add(self, kind: str) -> None:
        self.sites[(self.path, ".".join(self.scope) or "<module>", kind)] += 1

    def _scoped(self, node) -> None:
        self.scope.append(node.name)
        self.lowered.append(set())
        self.generic_visit(node)
        self.lowered.pop()
        self.scope.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _scoped

    def _normalised(self, node: ast.AST) -> bool:
        """*node* is case-normalised text, or derived from it by further method calls
        (``s.lower().strip()``, ``low.split()``)."""
        while isinstance(node, (ast.Call, ast.Subscript)):
            f = node.func if isinstance(node, ast.Call) else node
            if isinstance(f, ast.Attribute) and f.attr in _NORMALISE:
                return True
            if not isinstance(f, (ast.Attribute, ast.Subscript)):
                return False
            node = f.value
        return isinstance(node, ast.Name) and node.id in self.lowered[-1]

    def _bind(self, target: ast.AST, normalised: bool) -> None:
        for name in (n.id for n in ast.walk(target) if isinstance(n, ast.Name)):
            (self.lowered[-1].add if normalised else self.lowered[-1].discard)(name)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        for t in node.targets:
            self._bind(t, self._normalised(node.value))

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        if node.value is not None:
            self._bind(node.target, self._normalised(node.value))

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        self.generic_visit(node)
        self._bind(node.target, self._normalised(node.value))

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.iter)
        self._bind(node.target, self._normalised(node.iter))
        for child in [*node.body, *node.orelse]:
            self.visit(child)

    visit_AsyncFor = visit_For

    def visit_comprehension(self, node: ast.comprehension) -> None:
        self.visit(node.iter)
        self._bind(node.target, self._normalised(node.iter))
        for cond in node.ifs:
            self.visit(cond)

    def _visit_comp(self, node) -> None:
        # Generators bind before the element is evaluated.
        for gen in node.generators:
            self.visit(gen)
        for part in ("elt", "key", "value"):
            if getattr(node, part, None) is not None:
                self.visit(getattr(node, part))

    visit_ListComp = visit_SetComp = visit_GeneratorExp = visit_DictComp = _visit_comp

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        module = None
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            alias = self.modules.get(f.value.id)
            if alias and f.attr in _PATTERN_MODULES[alias]:
                module = alias
        elif isinstance(f, ast.Name):
            module = self.funcs.get(f.id)
        if module is not None:
            self._add("pattern" if module == "fnmatch" else "regex")
        if (isinstance(f, ast.Attribute) and f.attr in ("startswith", "endswith")
                and self._normalised(f.value)):
            self._add("normalised-text")
        elif (isinstance(f, ast.Attribute) and f.attr in _SEARCH and node.args
              and _word(node.args[0])):
            self._add("keyword")
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        if any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
            if self._normalised(node.left) or any(self._normalised(c) for c in node.comparators):
                self._add("normalised-text")
            elif _word(node.left) and not all(isinstance(c, _LITERALS) for c in node.comparators):
                self._add("keyword")
        self.generic_visit(node)


def _word(node: ast.AST) -> bool:
    """A string literal holding a word (three letters in a row)."""
    return (isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes))
            and _WORD.search(node.value if isinstance(node.value, str)
                             else node.value.decode("latin-1")) is not None)


def sites(root: Path) -> Counter:
    found: Counter = Counter()
    for path in sorted((root / PACKAGE).rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if "__pycache__" in path.parts or rel in EXCLUDED:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=rel)
        finder = _Finder(rel, tree)
        finder.visit(tree)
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
