#!/usr/bin/env python3
"""Build check: components removed by X0.0, X0.5 and X1 have not come back.

Usage: python scripts/olo/check_removed.py [ROOT]      (exit 0 clean, 1 findings)

Checked, over the tracked Python files under olo/, tests/olo/ and scripts/olo/ (``git ls-files``;
every file when ROOT is not a git checkout):

1. No removed module exists again (REMOVED_MODULES, as paths).
2. Nothing imports a removed module (``import olo.x``, ``from olo.x import``, ``from olo import x``).
3. No removed function, class or command handler is defined, imported or referenced as a name
   or attribute (REMOVED_NAMES; Python syntax only, so a word in prose or a string is not one).
4. Production code (olo/) contains none of REMOVED_STRINGS: the retired unresolved-match table
   and outcome, and the names of the removed agent tools.
5. The Olo plugin registers no agent tool: no ``register_tool`` call under olo/ (I5: the
   declared tool surface is empty until X3).
6. No production module but the migration that writes them (LEGACY_WRITER) names a legacy
   table (LEGACY_TABLES): the prose-era records and the columns X1 removed are read by no
   production reader.

ALLOWED lists the few places a removed string must stay, each as its exact source line (one
occurrence, in one file), with the reason: the same string anywhere else in that file fails,
and an entry whose file holds no such line, or more than one, fails too.

A tracked file that does not parse (two historical benchmark scripts) is read line by line
for import statements and removed names instead.

Untracked files are not read (a working copy's scratch scripts are not the product); a removed
module recreated untracked is still found by its path (1).

Limitations: it finds what it names.  Re-implementing a removed component under a new name,
or loading a module by a computed name (``importlib.import_module(var)``), is not detected;
review and the specification's invariants cover that.  Strings are checked in olo/ only, so
tests may name a removed table to show it is absent, and recorded transcripts of earlier runs
(activity-viewer fixtures) may name the tools those runs used.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOTS = ("olo", "tests/olo", "scripts/olo")

#: Modules removed by X0.0 (the appointment-specific reasoning layer) and X0.5.
REMOVED_MODULES = frozenset({
    "olo.agent_context", "olo.agent_scope", "olo.calendar_action", "olo.clarify_action",
    "olo.context_first.critic", "olo.context_first.flag", "olo.context_first.prompt",
    "olo.context_first.proposal", "olo.context_first.tools", "olo.current_state",
    "olo.deepseek", "olo.draft_action", "olo.executor.agent_slots", "olo.executor.replies",
    "olo.executor.reschedule", "olo.extractor", "olo.m3.commitment_ledger",
    "olo.request_window",
    # X1: the benchmark-era entity enrichment left the production adapters, and the
    # production Hindsight client and budget left olo/m3 (now olo.hindsight).
    "olo.adapters.entity_extractor", "olo.adapters.contacts_migration",
    "olo.m3.hindsight.client", "olo.m3.hindsight.budget",
})

#: The unresolved-match machinery (X0.5) and the DeepSeek client.
REMOVED_NAMES = frozenset({
    "record_unresolved", "settle_unresolved", "open_unresolved", "waiting_on",
    "apply_to_commitment", "resolve_commitment", "_cmd_resolve_commitment", "_replay_blocked",
    "_settle_signal", "_find_matches", "event_from_json", "OUTCOME_LEDGER_UNRESOLVED",
    "make_deepseek_model_fn", "FakeDeepSeek",
    # X1: the actor/action ledger event and the slot repair it needed.
    "LedgerEvent", "apply_event", "replay_events", "restore_calendar_slot",
    # X1 remediation (B2): a business-bank outcome id is the record's stored random identifier,
    # never a digest derived from the outcome id.
    "outcome_document_id",
})

#: X1: the tables legacy rows were moved into; only their writer, the migration, names them
#: (no production reader reads them).
LEGACY_TABLES = ("legacy_commitments", "legacy_commitment_versions", "legacy_commitment_aliases",
                 "legacy_provider_version_columns")
LEGACY_WRITER = "olo/ledger.py"

REMOVED_STRINGS = (
    "unresolved_matches", "ledger_unresolved", "unresolved_ledger",
    "olo_customer_context", "olo_propose_reply", "olo_propose_calendar_move",
    "olo_propose_reschedule", "olo_reschedule_slot", "olo_context", "olo_business_rules",
    "olo_recall_memory", "olo_find_slots", "olo_submit_proposal",
)

#: (path, exact source line, stripped) -> why it stays.
ALLOWED = {
    ("olo/commitments.py", '_HELD_FOR_OPERATOR = "ledger_unresolved"'):
        "the outcome stored on calendar rows held before X0.5, read once to re-queue them "
        "(reopen_calendar_signals); nothing writes it",
}


def _files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(["git", "-C", str(root), "ls-files", "--", *ROOTS],
                             capture_output=True, text=True, check=True).stdout
        listed = [root / line for line in out.splitlines() if line.endswith(".py")]
    except (OSError, subprocess.CalledProcessError):
        listed = []
    if listed:
        return [p for p in listed if p.exists()]
    return [p for r in ROOTS if (root / r).is_dir() for p in sorted((root / r).rglob("*.py"))]


def _module_path(root: Path, module: str) -> list[Path]:
    rel = Path(*module.split("."))
    return [p for p in (root / rel.with_suffix(".py"), root / rel / "__init__.py") if p.exists()]


def _imported(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [a.name for a in node.names]
    if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
        return [node.module] + [f"{node.module}.{a.name}" for a in node.names]
    return []


def _names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        return [node.attr]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [a.asname or a.name.rpartition(".")[2] for a in node.names] + [
            a.name.rpartition(".")[2] for a in node.names]
    return []


_IMPORT_LINE = re.compile(r"^\s*(?:from\s+(\S+)\s+import\s+(.*)|import\s+(.*))$")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _scan_lines(rel: str, text: str) -> list[str]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        m = _IMPORT_LINE.match(line)
        if m:
            base, items, plain = m.groups()
            modules = ([base] + [f"{base}.{w}" for w in _WORD.findall(items)] if base
                       else [w.strip() for w in plain.split(",")])
            found += [f"{rel}:{n}: imports removed module {mod}" for mod in modules
                      if mod in REMOVED_MODULES]
        found += [f"{rel}:{n}: removed name {w}" for w in set(_WORD.findall(line)) & REMOVED_NAMES]
    return found


def check(root: Path) -> list[str]:
    findings = []
    for module in sorted(REMOVED_MODULES):
        for path in _module_path(root, module):
            findings.append(f"{path.relative_to(root).as_posix()}: removed module {module} exists")
    for path in _files(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8-sig")
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError:
            # A few historical benchmark scripts do not parse; read them line by line.
            findings += _scan_lines(rel, text)
            continue
        for node in ast.walk(tree):
            for module in _imported(node):
                if module in REMOVED_MODULES:
                    findings.append(f"{rel}:{node.lineno}: imports removed module {module}")
            for name in set(_names(node)) & REMOVED_NAMES:
                findings.append(f"{rel}:{getattr(node, 'lineno', 0)}: removed name {name}")
            if (rel.startswith("olo/") and isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute) and node.func.attr == "register_tool"):
                findings.append(f"{rel}:{node.lineno}: registers an agent tool (I5)")
        if rel.startswith("olo/"):
            findings += _strings(rel, text)
            if rel != LEGACY_WRITER:
                findings += [f"{rel}:{n}: reads a legacy table {t!r} (only {LEGACY_WRITER} may)"
                             for n, line in enumerate(text.splitlines(), 1)
                             for t in LEGACY_TABLES if t in line]
    findings += _stale_allowances(root)
    return sorted(set(findings))


def _strings(rel: str, text: str) -> list[str]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        for s in REMOVED_STRINGS:
            if s in line and (rel, line.strip()) not in ALLOWED:
                found.append(f"{rel}:{n}: names removed component {s!r}")
    return found


def _stale_allowances(root: Path) -> list[str]:
    found = []
    for rel, line in ALLOWED:
        path = root / rel
        if not path.exists():
            continue
        n = sum(1 for x in path.read_text(encoding="utf-8-sig").splitlines()
                if x.strip() == line)
        if n != 1:
            found.append(f"{rel}: ALLOWED line {line!r} occurs {n} times; expected exactly once")
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else Path(__file__).resolve().parents[2])
    findings = check(root)
    for f in findings:
        print(f)
    print(f"check_removed: {len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
