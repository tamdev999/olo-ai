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
import time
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


# ── The first agent session after the update (independent audit N4) ──────────
#
# The CLI reads its configuration before it imports the tool registry that loads plugins, so the
# audit asked whether the first session after an update is built from the denylist as it was.
# On this Hermes a ``hermes chat`` turn runs in the gateway process, and a cron job in the cron
# worker, each of which loads plugins before reading the configuration a session is built from:
# the first session is restricted (also with plugin loading slowed by 4 s, measured outside this
# suite).  These tests hold that order on both paths.  What was broken (reproduced on c5ed2b21):
# a business profile restricted before the record of known toolsets existed has no record, and
# ``reapply_if_stale`` did nothing there, so an update's toolsets were offered indefinitely.
#
# The update is simulated with every toolset that carries ``read_file`` (a tool several toolsets
# share, so removing one alone changes nothing), after any cron job is created: the session under
# test is in the first Hermes process to load plugins afterwards.

_TOOL = "read_file"


@pytest.fixture()
def llm():
    from tests.fakes.fake_llm_provider import FakeLLMServer

    with FakeLLMServer(default_text="fine") as server:
        yield server


def _home(tmp_path: Path, llm, *, business: bool) -> Path:
    from tests.fakes.fake_llm_provider import write_hermes_home

    h = write_hermes_home(
        tmp_path / ("biz" if business else "dev"),
        llm.base_url,
        extra_config="plugins:\n  enabled:\n  - olo\n",
    )
    _install_plugin(h, _repo_root())
    if business:
        setup = _run(["olo", "setup", "--source", "synthetic"], h)
        assert setup.returncode == 0, setup.stdout + setup.stderr
    return h


def _update(h: Path, *, record: str) -> set[str]:
    """Simulate an update that added every toolset carrying ``_TOOL``; *record*: "updated" (the
    record lacks them, as after a real update) or "missing" (a profile set up before it)."""
    import hermes_yaml as yaml
    from toolsets import resolve_toolset

    cfg = _config(h)
    group = {
        n for n in cfg["agent"]["disabled_toolsets"] if _TOOL in resolve_toolset(n)
    }
    assert group
    cfg["agent"]["disabled_toolsets"] = sorted(
        set(cfg["agent"]["disabled_toolsets"]) - group
    )
    (h / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    path = h / "olo_private" / "agent_toolsets.json"
    if record == "missing":
        path.unlink()
    else:
        path.write_text(json.dumps(sorted(set(json.loads(path.read_text())) - group)))
    return group


def _offered(requests: list[dict]) -> set[str]:
    return {t["function"]["name"] for r in requests for t in r.get("tools") or []}


def _first_session(h: Path, llm, entry: str, job: str = "") -> set[str]:
    """The tools the first session offers: a one-shot chat (its turn runs in the gateway, which
    also fires scheduled agent jobs), or ``hermes cron run`` (the job runs in a cron worker).
    Every request counts: one that offers no tool is an "aux" request to the fake."""
    before = len(llm.requests)
    args = ["chat", "-q", "hello", "-Q"] if entry == "chat" else ["cron", "run", job]
    r = _run(args, h, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    deadline = time.monotonic() + 120
    while len(llm.requests) <= before:
        assert time.monotonic() < deadline, "the session sent the model no request"
        time.sleep(0.05)
    return _offered([r["body"] for r in llm.requests[before:]])


def _cron_job(h: Path) -> str:
    made = _run(
        [
            "cron",
            "create",
            "every 1h",
            "say hello",
            "--name",
            "n4",
            "--deliver",
            "local",
        ],
        h,
    )
    assert made.returncode == 0, made.stdout + made.stderr
    jobs = json.loads((h / "cron" / "jobs.json").read_text())
    return (jobs["jobs"] if isinstance(jobs, dict) else jobs)[0]["id"]


@pytest.mark.parametrize("entry", ["chat", "cron"])
@pytest.mark.parametrize("record", ["updated", "missing"])
def test_the_first_session_after_an_update_is_offered_only_olo_tools(
    tmp_path, llm, entry, record
) -> None:
    from olo.agent_profile import ALLOWED_TOOLS

    h = _home(tmp_path, llm, business=True)
    job = _cron_job(h) if entry == "cron" else ""
    group = _update(h, record=record)
    first = _first_session(h, llm, entry, job)
    assert first <= ALLOWED_TOOLS, sorted(first - ALLOWED_TOOLS)
    assert group <= set(_config(h)["agent"]["disabled_toolsets"])
    assert (h / "olo_private" / "agent_toolsets.json").is_file()
    check = _run(["olo", "agent-profile"], h)
    assert check.returncode == 0, check.stdout + check.stderr


def test_the_update_check_leaves_a_trusted_profile_alone(tmp_path, llm) -> None:
    """A profile with no Olo ledger keeps its own tool choice: nothing is denied or recorded."""
    import hermes_yaml as yaml

    h = _home(tmp_path, llm, business=False)
    cfg = _config(h)
    cfg.setdefault("agent", {})["disabled_toolsets"] = ["tts"]
    (h / "config.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    assert _TOOL in _first_session(h, llm, "chat")
    assert _config(h)["agent"]["disabled_toolsets"] == ["tts"]
    assert not (h / "olo_private").exists()


# ── A record that cannot be read (Neon F3) ───────────────────────────────────


def _corrupt(h: Path, how: str) -> None:
    record = h / "olo_private" / "agent_toolsets.json"
    if how == "truncated":  # a write cut short
        record.write_text(record.read_text()[:7])
    elif how == "not_a_list":
        record.write_text(json.dumps({"web": True}))
    else:  # not a file: it can be neither read nor replaced
        record.unlink()
        record.mkdir()


@pytest.mark.parametrize("how", ["truncated", "not_a_list", "not_a_file"])
def test_a_business_profile_whose_record_is_unreadable_offers_only_olo_tools(
    tmp_path, llm, how
) -> None:
    """Before the fix the plugin's ``register`` raised on the record, so Hermes disposed of
    the business-agent guard, and the update's toolsets were offered."""
    from olo.agent_profile import ALLOWED_TOOLS

    h = _home(tmp_path, llm, business=True)
    group = _update(h, record="updated")
    _corrupt(h, how)
    first = _first_session(h, llm, "chat")
    assert first <= ALLOWED_TOOLS, sorted(first - ALLOWED_TOOLS)
    assert group <= set(_config(h)["agent"]["disabled_toolsets"])
    record = h / "olo_private" / "agent_toolsets.json"
    if how != "not_a_file":
        assert group <= set(json.loads(record.read_text()))  # rewritten whole
    assert [p.name for p in record.parent.glob(".agent_toolsets.json.*")] == []
    check = _run(["olo", "agent-profile"], h)
    assert check.returncode == 0, check.stdout + check.stderr
