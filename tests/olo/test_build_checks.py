"""The two X0.5 build checks: invariant I1's wording allowlist (scripts/olo/check_wording.py)
and the removed-components check (scripts/olo/check_removed.py).

Each passes on this tree and fails on a synthetic tree that breaks it.
"""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import pytest

pytestmark = pytest.mark.not_integration

REPO = Path(__file__).resolve().parents[2]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / "olo" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wording = _load("check_wording")
removed = _load("check_removed")


def _tree(tmp_path: Path, files: dict[str, str], allow: str = "") -> Path:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    allowlist = tmp_path / wording.ALLOWLIST
    allowlist.parent.mkdir(parents=True, exist_ok=True)
    allowlist.write_text(allow, encoding="utf-8")
    return tmp_path


# ── I1: wording ───────────────────────────────────────────────────────────────

def test_the_wording_check_passes_on_this_tree() -> None:
    assert wording.check(REPO) == []


@pytest.mark.parametrize("code, kind", [
    ("import re\nRE = re.compile('cancel|reschedule')\n", "regex"),
    ("def route(text):\n    return 'cancel' in text.lower()\n", "normalised-text"),
    ("def route(text):\n    return text.casefold() in ('yes', 'ok')\n", "normalised-text"),
    ("def route(s):\n    return s.subject.upper().startswith('URGENT')\n", "normalised-text"),
    # The bypasses the X0.5 audit reproduced, and their neighbours:
    ("from re import compile\nPAT = compile(r'reschedule')\n", "regex"),
    ("from re import search as find\ndef route(t):\n    return find('cancel', t)\n", "regex"),
    ("import re as _rx\ndef route(t):\n    return _rx.search('cancel', t)\n", "regex"),
    ("def route(text):\n    low = text.lower()\n    return 'reschedule' in low\n",
     "normalised-text"),
    ("def route(text):\n    low = text.strip().lower().strip()\n    return low.startswith('re')\n",
     "normalised-text"),
    ("def route(text):\n    return any(w in {'cancel'} for w in text.lower().split())\n",
     "normalised-text"),
    ("def route(text):\n    for w in text.casefold().split():\n        if w in WORDS:\n"
     "            return True\n", "normalised-text"),
    ("def route(text):\n    return 'cancel' in text\n", "keyword"),
    ("def route(text):\n    return text.find('reschedule') >= 0\n", "keyword"),
    ("def route(text):\n    return text.partition('cancel')[1]\n", "keyword"),
    ("import fnmatch\ndef route(t):\n    return fnmatch.fnmatch(t, '*cancel*')\n", "pattern"),
])
def test_an_unlisted_wording_site_fails(tmp_path, code: str, kind: str) -> None:
    root = _tree(tmp_path, {"olo/router.py": code})
    [finding] = wording.check(root)
    assert "olo/router.py" in finding and kind in finding and "not on the allowlist" in finding


def test_a_listed_site_passes_and_a_new_one_beside_it_fails(tmp_path) -> None:
    allow = "olo/ids.py | <module> | regex | 1 | identifier | order id syntax\n"
    root = _tree(tmp_path, {"olo/ids.py": "import re\nORDER = re.compile(r'ORD-\\d+')\n"}, allow)
    assert wording.check(root) == []
    (root / "olo/ids.py").write_text("import re\nORDER = re.compile(r'ORD-\\d+')\n"
                                     "CANCEL = re.compile('cancel')\n", encoding="utf-8")
    [finding] = wording.check(root)
    assert "2 regex site(s) in <module>; the allowlist reviewed 1" in finding


def test_a_stale_or_malformed_allowlist_fails(tmp_path) -> None:
    allow = ("olo/gone.py | <module> | regex | 1 | identifier | removed code\n"
             "olo/x.py | f | regex | one | identifier | not a count\n"
             "olo/y.py | f | regex | 1 | intent | not a category\n")
    root = _tree(tmp_path, {"olo/__init__.py": ""}, allow)
    findings = wording.check(root)
    assert any("matches nothing" in f for f in findings)
    assert any("expected 'path | scope" in f for f in findings)
    assert any("unknown category 'intent'" in f for f in findings)


def test_the_vendored_reference_file_is_not_scanned(tmp_path) -> None:
    root = _tree(tmp_path, {"olo/m3/hindsight/hindsight_config_vendored.py":
                            "import re\nX = re.compile('a')\n"})
    assert wording.check(root) == []


# ── removed components ────────────────────────────────────────────────────────

def test_the_removed_check_passes_on_this_tree() -> None:
    assert removed.check(REPO) == []


@pytest.mark.parametrize("rel, code, expect", [
    ("olo/deepseek.py", "", "removed module olo.deepseek exists"),
    ("olo/agent_scope.py", "", "removed module olo.agent_scope exists"),
    ("olo/x.py", "from olo.extractor import extract\n", "imports removed module olo.extractor"),
    ("tests/olo/t.py", "from olo import deepseek\n", "imports removed module olo.deepseek"),
    ("tests/olo/t.py", "import olo.current_state\n", "imports removed module olo.current_state"),
    ("olo/ledger2.py", "def record_unresolved(conn):\n    pass\n", "removed name record_unresolved"),
    ("scripts/olo/s.py", "ledger.apply_to_commitment(c, e, i)\n", "removed name apply_to_commitment"),
    ("olo/health2.py", "SQL = 'SELECT COUNT(*) FROM unresolved_matches'\n",
     "names removed component 'unresolved_matches'"),
    ("olo/hermes_plugin/tools.py", "NAME = 'olo_customer_context'\n",
     "names removed component 'olo_customer_context'"),
    ("olo/hermes_plugin/reg.py", "def register(ctx):\n    ctx.register_tool('x', {}, None)\n",
     "registers an agent tool (I5)"),
])
def test_a_returning_component_fails(tmp_path, rel: str, code: str, expect: str) -> None:
    root = _tree(tmp_path, {"olo/__init__.py": "", rel: code})
    findings = removed.check(root)
    assert any(expect in f for f in findings), findings


def test_a_rebound_name_is_no_longer_normalised(tmp_path) -> None:
    root = _tree(tmp_path, {"olo/ids.py": "def f(s):\n    v = s.lower()\n    v = KEYS\n"
                                          "    return 'k' in v\n"})
    assert wording.check(root) == []


_HELD = '_HELD_FOR_OPERATOR = "ledger_unresolved"\n'


def test_the_legacy_outcome_is_allowed_only_as_its_migration_constant(tmp_path) -> None:
    root = _tree(tmp_path, {"olo/__init__.py": "", "olo/commitments.py": _HELD})
    assert removed.check(root) == []
    (root / "olo/commitments.py").write_text(
        _HELD + "def f(conn):\n    conn.execute(\"UPDATE t SET o='ledger_unresolved'\")\n",
        encoding="utf-8")
    [finding] = removed.check(root)
    assert "olo/commitments.py:3: names removed component 'ledger_unresolved'" in finding
    (root / "olo/commitments.py").write_text(_HELD + _HELD, encoding="utf-8")
    assert any("occurs 2 times" in f for f in removed.check(root))
    (root / "olo/commitments.py").write_text("X = 1\n", encoding="utf-8")
    assert any("occurs 0 times" in f for f in removed.check(root))


def test_words_in_prose_and_test_strings_are_not_components(tmp_path) -> None:
    root = _tree(tmp_path, {
        "olo/__init__.py": '"""Nothing calls record_unresolved or olo.deepseek any more."""\n',
        "olo/state.py": "def get_current_state(conn):\n    return None\n",
        "tests/olo/test_x.py": "TABLE = 'unresolved_matches'  # asserted absent\n",
    })
    assert removed.check(root) == []


def test_an_unparseable_file_is_still_read_for_imports(tmp_path) -> None:
    root = _tree(tmp_path, {"scripts/olo/m3/broken.py":
                            "from olo.extractor import x\nprint(\"\n\")\n"})
    assert any("imports removed module olo.extractor" in f for f in removed.check(root))


def test_the_checks_run_as_commands(tmp_path) -> None:
    import subprocess
    import sys
    for name in ("check_wording", "check_removed"):
        done = subprocess.run([sys.executable, str(REPO / "scripts/olo" / f"{name}.py"),
                               str(REPO)], capture_output=True, text=True, timeout=120,
                              check=False)
        assert done.returncode == 0, done.stdout + done.stderr
    bad = _tree(tmp_path, {"olo/deepseek.py": ""})
    shutil.copy(REPO / wording.ALLOWLIST, bad / wording.ALLOWLIST)
    done = subprocess.run([sys.executable, str(REPO / "scripts/olo/check_removed.py"), str(bad)],
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 1 and "olo.deepseek" in done.stdout
