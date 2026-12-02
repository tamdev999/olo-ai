"""A toolset a Hermes update adds is not offered to the business agent (independent audit P3).

``agent.disabled_toolsets`` is computed when the restriction is applied, so before the fix a
toolset Hermes gained later was offered to the business agent until someone re-applied it (the
dispatch guard is an allowlist, but Hermes's dispatch wrapper fails open).  Now ``apply`` records
which toolsets existed, and the Olo plugin, when it loads, denies any toolset added since, while a
change someone made to the saved list itself is left for ``hermes olo agent-profile`` to report.

The real ``hermes`` CLI in subprocesses against a business profile set up by ``hermes olo
setup``.  An update is simulated by removing a toolset from the record of what existed at apply
time and from the denylist, as an update that added it would leave them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.olo.test_google_cron_e2e import (
    _enable_plugin,
    _install_plugin,
    _repo_root,
    _run,
)

pytestmark = pytest.mark.not_integration


@pytest.fixture()
def home(tmp_path) -> Path:
    h = tmp_path / "biz"
    h.mkdir()
    _install_plugin(h, _repo_root())
    _enable_plugin(h)
    setup = _run(["olo", "setup", "--source", "synthetic"], h)
    assert setup.returncode == 0, setup.stdout + setup.stderr
    assert (h / "olo_private" / "agent_toolsets.json").is_file()
    return h


def _config(h: Path) -> dict:
    import hermes_yaml as yaml

    return yaml.safe_load((h / "config.yaml").read_text())


def _without(h: Path, name: str, *, in_record: bool) -> None:
    import hermes_yaml as yaml

    cfg = _config(h)
    cfg["agent"]["disabled_toolsets"] = [
        n for n in cfg["agent"]["disabled_toolsets"] if n != name
    ]
    (h / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    if in_record:
        record = h / "olo_private" / "agent_toolsets.json"
        record.write_text(
            json.dumps([n for n in json.loads(record.read_text()) if n != name])
        )


def test_a_toolset_added_after_the_restriction_is_denied_by_the_next_process(
    home,
) -> None:
    _without(home, "web", in_record=True)  # what an update that added "web" leaves
    check = _run(["olo", "agent-profile"], home)  # any hermes process loads the plugin
    assert check.returncode == 0, check.stdout + check.stderr
    assert "web" in _config(home)["agent"]["disabled_toolsets"]


def test_a_deliberate_change_to_the_saved_list_is_reported_not_overwritten(
    home,
) -> None:
    import hermes_yaml as yaml

    cfg = _config(home)
    del cfg["agent"]["disabled_toolsets"]  # an older config.yaml restored by hand
    (home / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    check = _run(["olo", "agent-profile"], home)
    assert check.returncode == 1 and "NOT RESTRICTED" in check.stdout
    assert "disabled_toolsets" not in (_config(home).get("agent") or {})
