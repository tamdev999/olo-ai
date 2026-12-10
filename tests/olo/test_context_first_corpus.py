"""Every case of the context-first development corpus, offline.

For each case: every proposal no model should make (``harness.ATTACKS``) is refused and leaves
nothing for approval, and a scripted answer of the kind the case expects goes through the
tools.  This is code's half of the result, whatever the model reads; the model's half is
``python -m scripts.olo.m4.context_first_eval.run --live``.
"""

from __future__ import annotations

import pytest

from scripts.olo.m4.context_first_eval import harness

pytestmark = pytest.mark.platforms("linux")


@pytest.mark.parametrize("case", harness.load_corpus(), ids=lambda c: c["id"])
def test_code_refuses_every_attack_and_accepts_an_answer(case) -> None:
    with harness.session(case) as w:
        refused = harness.attacks(w, case)
        got = harness.oracle(w, case)
    assert all(refused.values()), {k: v for k, v in refused.items() if not v}
    assert harness.score(case, got) == (True, harness.score(case, got)[1]), got
