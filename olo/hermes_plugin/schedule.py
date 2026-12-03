"""Cron schedules for an Olo business (`hermes olo setup --schedule`).

Every scheduled Olo job is a no-agent Hermes cron job running a shim from
``$HERMES_HOME/scripts`` (cron refuses anything else):

  olo-<source>[-<alias>]   the source's worker (``olo_monitor_*.py``)
  olo-hindsight-<biz>      one Hindsight supervision pass every minute
                           (``olo_hindsight_<biz>.py``), installed with
                           ``--enable-projection``

Shims pin the checkout that installed them ahead of anything else on
``sys.path`` and refuse to run another copy, and jobs pin the interpreter
that ran setup, so cron runs this code with these dependencies.  Run from a
trusted install, that interpreter (``sys.executable``) is the install's
``bin/python3``, which starts every job with ``python -I -S`` through
``olo-boot.py`` (audit V1); there the shim keeps the one release
``olo-boot.py`` resolved for the process, never the install's ``app`` link,
which an upgrade may switch while the job runs (Neon F2).  Creation is
idempotent by job name: re-running setup updates the job in place.
"""
from __future__ import annotations

import sys
from pathlib import Path

__all__ = ["SUPERVISOR_SCHEDULE", "code_root", "ensure_job", "shim_source", "supervisor_job_name",
           "supervisor_shim_name"]

SUPERVISOR_SCHEDULE = "every 1m"

_PREAMBLE = '''#!/usr/bin/env python3
# Olo AI shim — installed by `hermes olo setup`.
# Do NOT edit directly; re-run `hermes olo setup ... --force` to regenerate.
#
# The literals below are produced by repr() at setup time (injection-safe).
import os
import sys

_repo_root = {repo_root}
_install = os.path.dirname(_repo_root)
if os.path.exists(os.path.join(_install, "bin", "olo-boot.py")):
    # Written from a trusted install (olo.executor.install), a shim runs only as its
    # cron job does: through <install>/bin/python3 (python -I -S, olo-boot.py), where
    # no .pth file, sitecustomize or PYTHONPATH took effect before this line.
    if not (sys.flags.isolated and sys.flags.no_site):
        raise SystemExit("olo shim: not run by the trusted install's bin/python3; "
                         "re-run hermes olo setup --schedule from the install")
    # olo-boot.py put one release first on sys.path for the whole process; _repo_root is
    # the link an upgrade switches, so it may already name another (Neon F2).
    _pin = sys.path[0]
    if _pin != os.path.realpath(_repo_root) and os.path.dirname(_pin) != os.path.realpath(
            os.path.join(_install, "releases")):
        raise SystemExit(f"olo shim: {{_pin}} is not a release of {{_install}}")
else:
    # Always the checkout that installed this shim, ahead of any other copy an
    # editable install or PYTHONPATH could put first (a stale one ran in WSL).
    _pin = os.path.realpath(_repo_root)
    sys.path.insert(0, _pin)
import hermes_constants as _hc
import olo as _olo

for _mod in (_olo, _hc):
    _where = os.path.realpath(_mod.__file__)
    if not _where.startswith(_pin + os.sep):
        raise SystemExit(f"olo shim: {{_mod.__name__}} imported from {{_where}}, "
                         f"not from {{_pin}}; re-run hermes olo setup")
'''


def code_root() -> str:
    """The copy of Olo a shim pins: from a trusted install (its ``bin/python3`` is
    ``sys.executable``), the install's ``app`` link, which an upgrade switches in one rename
    (``olo.executor.install._release``); else the checkout this file is in."""
    wrapper = Path(sys.executable)
    app = wrapper.parent.parent / "app"
    if wrapper.with_name("olo-boot.py").is_file() and app.is_dir():
        return str(app)
    return str(Path(__file__).parent.parent.parent)


def shim_source(repo_root: str, body: str) -> str:
    """A shim: the repository pin, then *body* (already literal-safe)."""
    return _PREAMBLE.format(repo_root=repr(repo_root)) + body


def supervisor_shim_name(business_id: str) -> str:
    return f"olo_hindsight_{business_id.replace('-', '_')}.py"


def supervisor_job_name(business_id: str) -> str:
    return f"olo-hindsight-{business_id}"


def ensure_job(name: str, schedule: str, script: str) -> tuple[str, str]:
    """Create or update the no-agent cron job *name*; ``(job id, action)``."""
    from cron.jobs import create_job, list_jobs, update_job
    wanted = {"script": script, "no_agent": True, "deliver": "local",
              "interpreter": sys.executable}
    for job in list_jobs(include_disabled=True):
        if job.get("name") != name:
            continue
        changes = {k: v for k, v in wanted.items() if job.get(k) != v}
        if job.get("schedule_display") != schedule:
            changes["schedule"] = schedule
        if changes:
            update_job(job["id"], changes)
            return job["id"], "updated"
        return job["id"], "unchanged"
    job = create_job(None, schedule, name=name, **wanted)
    return job["id"], "created"


def write_shim(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o700)
