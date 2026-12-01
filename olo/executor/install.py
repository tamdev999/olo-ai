"""Provision a business's executor (run as root).  No users are created here: the operator
creates the executor's system user first (``useradd --system --user-group --no-create-home
--shell /usr/sbin/nologin olo-exec-<business>``).

``provision`` lays out, for one business:

    <root>/code/olo/{__init__.py, executor/}   root:root 0755/0644  the code the executor runs
    <root>/state/                              exec 0700            exec.db, outbox/
    <root>/credentials/                        exec 0700            the future Gmail write credential
    <root>/run/                                exec:<business gid> 0750   the socket
    <root>/executor.json                       root:exec 0640       configuration

The code is a root-owned copy: the checkout under ``/mnt/c`` is writable by every
WSL user, so an executor importing from it could be rewritten by the business's
own user.  ``launch_argv`` runs it with ``python -I`` (no PYTHONPATH, no user
site, no current directory), importing only from that copy.  ``systemd_unit``
gives the same command to systemd, which restarts it if it dies.
"""

from __future__ import annotations

import json
import os
import pwd
import shutil
import stat
import sys
from pathlib import Path
from typing import Optional

_PACKAGE = Path(__file__).resolve().parents[1]  # olo/


def _own(path: Path, uid: int, gid: int, mode: int) -> None:
    os.chown(path, uid, gid)
    path.chmod(mode)


def _copy_code(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "olo").mkdir(parents=True)
    shutil.copy2(_PACKAGE / "__init__.py", dest / "olo" / "__init__.py")
    shutil.copytree(
        _PACKAGE / "executor",
        dest / "olo" / "executor",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    for p in [dest, *dest.rglob("*")]:
        os.chown(p, 0, 0)
        p.chmod(0o755 if p.is_dir() else 0o644)


def provision(
    root: Path,
    business_id: str,
    *,
    exec_user: str,
    business_user: str,
    outbox: bool,
    approval_ttl_seconds: int = 900,
) -> Path:
    """Lay out one business's executor under *root*; return its config path."""
    if os.geteuid() != 0:
        raise PermissionError("provisioning needs root")
    ex, biz = pwd.getpwnam(exec_user), pwd.getpwnam(business_user)
    if ex.pw_uid == biz.pw_uid or 0 in (ex.pw_uid, biz.pw_uid):
        raise ValueError("the executor and the business need distinct, non-root users")
    root.mkdir(parents=True, exist_ok=True)
    _own(root, 0, 0, 0o755)
    _copy_code(root / "code")
    for name in ("state", "credentials"):
        (root / name).mkdir(exist_ok=True)
        _own(root / name, ex.pw_uid, ex.pw_gid, 0o700)
    if outbox:
        (root / "state" / "outbox").mkdir(exist_ok=True)
        _own(root / "state" / "outbox", ex.pw_uid, ex.pw_gid, 0o700)
    (root / "run").mkdir(exist_ok=True)
    _own(root / "run", ex.pw_uid, biz.pw_gid, 0o750)
    cfg = root / "executor.json"
    cfg.write_text(
        json.dumps(
            {
                "business_id": business_id,
                "allowed_uids": [biz.pw_uid],
                "socket": str(root / "run" / "executor.sock"),
                "store": str(root / "state" / "exec.db"),
                "outbox": str(root / "state" / "outbox") if outbox else None,
                "credential": str(root / "credentials" / "gmail_compose.json"),
                "approval_ttl_seconds": approval_ttl_seconds,
            },
            indent=1,
        ),
        encoding="utf-8",
    )
    _own(cfg, 0, ex.pw_gid, 0o640)
    return cfg


def launch_argv(
    root: Path, *module_args: str, python: Optional[str] = None
) -> list[str]:
    """The isolated interpreter command for ``olo.executor`` from the root-owned copy."""
    code = str(root / "code")
    return [
        python or sys.executable,
        "-I",
        "-c",
        f"import sys; sys.path.insert(0, {code!r}); from olo.executor.__main__ import main; "
        "sys.exit(main(sys.argv[1:]))",
        *module_args,
    ]


def systemd_unit(
    root: Path, business_id: str, exec_user: str, *, python: Optional[str] = None
) -> str:
    """A system unit for this business's executor (written by the operator to /etc/systemd/system)."""
    argv = " ".join(
        _quote(a)
        for a in launch_argv(root, "serve", str(root / "executor.json"), python=python)
    )
    return (
        f"[Unit]\nDescription=Olo executor for {business_id}\n\n[Service]\nUser={exec_user}\n"
        f"Group={exec_user}\nExecStart={argv}\nRestart=on-failure\nRestartSec=2\nUMask=0077\n"
        "NoNewPrivileges=yes\nPrivateTmp=yes\nProtectSystem=strict\nProtectHome=read-only\n"
        f"ReadWritePaths={root / 'state'} {root / 'run'}\n\n[Install]\nWantedBy=multi-user.target\n"
    )


def _quote(arg: str) -> str:
    return (
        '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'
        if any(c in arg for c in " \";'")
        else arg
    )


def is_private(path: Path, uid: int) -> bool:
    st = path.stat()
    return st.st_uid == uid and not st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
