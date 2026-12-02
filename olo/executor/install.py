"""Provision the trusted side of a business (run as root).  No users or groups are created here:
the operator creates them first (see docs/olo/m4/ACTION_BOUNDARY.md §6).

Four OS identities per business:

    ledger owner   owns olo.db; runs ingestion, Hindsight supervision, projection and the
                   operator's corrections (``hermes olo ...``) from a root-owned install
    business agent runs the Hermes agent; reads the ledger through the ledger group, proposes
    executor       holds the write credential; reads the ledger through the ledger group
    operator(s)    approve or reject through ``<root>/bin/olo-operator``

``share_ledger`` moves the ledger owner's ``olo`` directory out of its
private Hermes home to a root-provided location (the home keeps a symlink)
and opens it to the ledger group read-only (setgid 2750, files 0640), after
checking that nothing on the ledger's path can be rewritten by anyone but
root and its owner.

``provision`` lays out one business's executor:

    <root>/code/olo/                 root:root 0755/0644   the code the executor and the
                                                           operator command run
    <root>/bin/olo-boot.py           root:root 0644        the trusted start (olo.executor.boot)
    <root>/bin/python3               root:root 0755        the trusted interpreter
    <root>/bin/olo-operator          root:root 0755        the operator's command
    <root>/state/                    exec 0700             exec.db, outbox/
    <root>/credentials/              exec 0700             the future Gmail write credential
    <root>/run/                      exec:<agent gid> 0750       the business agent's socket
    <root>/op/                       exec:<operator group> 0750  the operators' socket
    <root>/executor.json             root:exec 0640        configuration

``install_app`` puts a root-owned copy of a checkout's runtime, the same
``bin/olo-boot.py`` and ``bin/python3``, and a ``hermes`` launcher where the
ledger owner runs it.

Code is always run from root-owned copies through ``olo-boot.py`` with
``python -I -S`` (independent audit V1): no PYTHONPATH, no user site, no
script directory, and no ``site`` module, so no ``.pth`` file (an editable
install's import hook, a path entry) and no ``sitecustomize`` takes effect.
The checkout under ``/mnt/c`` is writable by every WSL user, so a trusted
identity importing from it could be made to run the business agent's code.
Installing copies only from a source that is root's alone
(``untrusted_source``): stage a verified copy of the checkout first.
``systemd_unit`` gives the executor's command to systemd, which restarts it
if it dies.
"""

from __future__ import annotations

import grp
import json
import os
import pwd
import re
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Optional

from olo.paths import SHARED_DIR_MODE, SHARED_FILE_MODE

_PACKAGE = Path(__file__).resolve().parents[1]  # olo/
_CHECKOUT = _PACKAGE.parent
#: Not part of the runtime: left out of the ledger owner's install.
_NOT_RUNTIME = frozenset(
    {
        "apps",
        "assets",
        "contributors",
        "docker",
        "docs",
        "evals",
        "fixture",
        "nix",
        "node_modules",
        "owned",
        "plugin-catalog",
        "scripts",
        "tests",
        "tests-js",
        "ui-tui",
        "web",
        "website",
    }
)


def _own(path: Path, uid: int, gid: int, mode: int) -> None:
    os.chown(path, uid, gid)
    path.chmod(mode)


def _root_owned(dest: Path) -> None:
    for p in [dest, *dest.rglob("*")]:
        os.lchown(p, 0, 0)
        if not p.is_symlink():
            p.chmod(0o755 if p.is_dir() else 0o644)


def _copy_code(dest: Path, source: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    shutil.copytree(
        source / "olo",
        dest / "olo",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        symlinks=True,
    )
    _root_owned(dest)


def untrusted_source(source: Path, entries: Sequence[Path]) -> list[str]:
    """Why code copied from *source* could carry someone else's changes, or [] (audit V1).

    Installing runs as root and is the step that makes code trusted, so its source must
    already be root's alone: *source* and its ancestors, and every file and directory under
    *entries*, owned by root and writable by no group or other, with no symbolic link (one
    would copy, or point, outside what was checked).  A checkout under ``/mnt/c`` (mode 0777
    in WSL) fails; copy it to a root-owned directory and verify the commit first."""
    from olo.executor.boot import untrusted

    found = untrusted(str(source))
    for entry in entries:
        for p in [entry, *(entry.rglob("*") if entry.is_dir() else ())]:
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode):
                found.append(f"{p} is a symbolic link")
            elif st.st_uid != 0:
                found.append(f"{p} belongs to uid {st.st_uid}")
            elif st.st_mode & 0o022:
                found.append(f"{p} is writable by group or others")
            if len(found) >= 20:
                return found
    return found


def _verified(source: Path, entries: Sequence[Path]) -> None:
    found = untrusted_source(source, entries)
    if found:
        raise ValueError(f"refusing to install from {source}: " + "; ".join(found[:20]))


def site_packages(python: str) -> list[str]:
    """*python*'s site-packages, asked without running ``site`` (which would run every ``.pth``
    file it finds, as root)."""
    out = subprocess.run(
        [
            python,
            "-I",
            "-S",
            "-c",
            "import json, sysconfig; p = sysconfig.get_paths();"
            " print(json.dumps([p['purelib'], p['platlib']]))",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return list(dict.fromkeys(json.loads(out.stdout)))


def _boot(
    dest: Path, code_dir: Path, python: str, site_dirs: Optional[Sequence[str]]
) -> Path:
    """Install ``bin/olo-boot.py`` (``olo.executor.boot`` with its trusted path) and
    ``bin/python3`` (the trusted interpreter, as cron jobs and child processes see it) under
    *dest*, root-owned; return the boot file.  Refuses an interpreter or site-packages that
    anyone but root could change."""
    from olo.executor import boot

    trusted = [str(code_dir), *(site_dirs or site_packages(python))]
    found = [p for d in [python, *trusted[1:]] for p in boot.untrusted(d)]
    if found:
        raise ValueError(
            "refusing an interpreter anyone but root can change: " + "; ".join(found)
        )
    (dest / "bin").mkdir(exist_ok=True)
    _own(dest / "bin", 0, 0, 0o755)
    wrapper = dest / "bin" / "python3"
    source = Path(boot.__file__).read_text(encoding="utf-8")
    source = re.sub(
        r"^TRUSTED: list = \[\].*$",
        f"TRUSTED: list = {trusted!r}",
        source,
        flags=re.MULTILINE,
    )
    source = re.sub(
        r'^PYTHON_WRAPPER = "".*$',
        f"PYTHON_WRAPPER = {str(wrapper)!r}",
        source,
        flags=re.MULTILINE,
    )
    target = dest / "bin" / "olo-boot.py"
    target.write_text(source, encoding="utf-8")
    _own(target, 0, 0, 0o644)
    _launcher(wrapper, python, target, "python")
    return target


def _launcher(path: Path, python: str, boot: Path, *fixed: str) -> None:
    """A root-owned shell script that runs *boot* (``-I -S``) with *fixed* arguments first."""
    argv = " ".join(shlex.quote(str(a)) for a in (python, "-I", "-S", boot, *fixed))
    path.write_text(
        "#!/bin/sh\n# Installed by olo.executor.install; root-owned, do not edit.\n"
        f'exec {argv} "$@"\n',
        encoding="utf-8",
    )
    _own(path, 0, 0, 0o755)


def trusted_python(dest: Path) -> Path:
    """The trusted interpreter of an install: ``python3 -c CODE`` / ``-m MOD`` / ``SCRIPT``
    inside the boundary ``olo-boot.py`` enforces."""
    return dest / "bin" / "python3"


def _user(name: str) -> pwd.struct_passwd:
    return pwd.getpwnam(name)


def _check_path(path: Path, owner: int) -> list[str]:
    """Components of *path* someone other than root and *owner* could replace."""
    found = []
    for p in [path, *path.parents]:
        st = p.stat()
        if st.st_uid not in (0, owner):
            found.append(f"{p} belongs to uid {st.st_uid}")
        if st.st_mode & 0o022 and not (
            stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX
        ):
            found.append(f"{p} is writable by group or others")
    return found


def share_ledger(
    hermes_home: Path, ledger_dir: Path, *, owner: str, group: str
) -> Path:
    """Move the ledger owner's ``olo`` directory to *ledger_dir* and open it to *group* (the
    business agent's and the executor's identities) read-only; return the ledger's path.

    The owner's Hermes home stays private (Hermes locks it to 0700 on every start): its
    ``olo`` becomes a symlink to *ledger_dir*, whose parent root provides and nothing but root
    can write.  The directory becomes setgid 2750 and the database with its ``-wal`` and
    ``-shm`` files 0640, all in *group*; everything else in it (credentials) stays closed to the
    group.  The owner then opens the ledger once, which creates the ``-wal`` and ``-shm``
    files a read-only reader needs (``olo.store.connect`` keeps them from then on)."""
    if os.geteuid() != 0:
        raise PermissionError("sharing the ledger needs root")
    own, gid = _user(owner), grp.getgrnam(group).gr_gid
    link = hermes_home / "olo"
    if not link.is_symlink():
        if not (link / "olo.db").is_file() or link.stat().st_uid != own.pw_uid:
            raise ValueError(
                f"{link}/olo.db must exist in a directory owned by {owner}"
            )
        found = _check_path(ledger_dir.parent, own.pw_uid)
        if found or ledger_dir.exists():
            raise ValueError(
                f"{ledger_dir} must not exist yet, in a directory only root can write: "
                + "; ".join(found)
            )
        shutil.move(str(link), str(ledger_dir))
        os.symlink(ledger_dir, link)
        os.lchown(link, own.pw_uid, own.pw_gid)
    elif link.resolve() != ledger_dir.resolve():
        raise ValueError(f"{link} already points elsewhere")
    ledger = ledger_dir / "olo.db"
    for p in ledger_dir.rglob("*"):
        if p.is_symlink():
            continue
        os.chown(p, own.pw_uid, gid)
        p.chmod(stat.S_IMODE(p.stat().st_mode) & 0o700)
    _own(ledger_dir, own.pw_uid, gid, SHARED_DIR_MODE)
    opened = subprocess.run(
        [
            "setpriv",
            f"--reuid={own.pw_uid}",
            f"--regid={own.pw_gid}",
            "--init-groups",
            sys.executable,
            "-I",
            "-S",  # stdlib only: no site, so no .pth or sitecustomize runs as the owner
            "-c",
            "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]);"
            " c.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True);"
            " c.execute('PRAGMA journal_mode=WAL'); c.execute('SELECT 1 FROM olo_bindings');"
            " c.close()",
            str(ledger),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        cwd="/",
        timeout=60,
    )
    if opened.returncode != 0:
        raise RuntimeError(
            f"the ledger owner could not open the ledger: {opened.stderr}"
        )
    for p in (ledger, Path(f"{ledger}-wal"), Path(f"{ledger}-shm")):
        _own(p, own.pw_uid, gid, SHARED_FILE_MODE)
    return ledger


def provision(
    root: Path,
    business_id: str,
    *,
    exec_user: str,
    agent_user: str,
    operator_users: Sequence[str],
    operator_group: str,
    ledger: Path,
    outbox: bool,
    approval_ttl_seconds: int = 900,
    python: Optional[str] = None,
    source: Optional[Path] = None,
    site_dirs: Optional[Sequence[str]] = None,
) -> Path:
    """Lay out one business's executor under *root*; return its config path.  The code is
    copied from *source* (default: this checkout), which must be root's alone."""
    if os.geteuid() != 0:
        raise PermissionError("provisioning needs root")
    source = source or _CHECKOUT
    _verified(source, [source / "olo"])
    ex, agent = _user(exec_user), _user(agent_user)
    operators = [_user(n) for n in operator_users]
    ledger_owner = ledger.stat().st_uid
    uids = [ex.pw_uid, agent.pw_uid, ledger_owner, *(o.pw_uid for o in operators)]
    if not operators or 0 in uids or len(set(uids)) != len(uids):
        raise ValueError(
            "the executor, the business agent, the ledger owner and each operator need"
            " distinct, non-root users"
        )
    root.mkdir(parents=True, exist_ok=True)
    _own(root, 0, 0, 0o755)
    _copy_code(root / "code", source)
    for name in ("state", "credentials"):
        (root / name).mkdir(exist_ok=True)
        _own(root / name, ex.pw_uid, ex.pw_gid, 0o700)
    if outbox:
        (root / "state" / "outbox").mkdir(exist_ok=True)
        _own(root / "state" / "outbox", ex.pw_uid, ex.pw_gid, 0o700)
    (root / "run").mkdir(exist_ok=True)
    _own(root / "run", ex.pw_uid, agent.pw_gid, 0o750)
    (root / "op").mkdir(exist_ok=True)
    _own(root / "op", ex.pw_uid, grp.getgrnam(operator_group).gr_gid, 0o750)
    python = python or sys.executable
    boot = _boot(root, root / "code", python, site_dirs)
    _launcher(
        root / "bin" / "olo-operator",
        python,
        boot,
        "operator",
        str(root / "op" / "operator.sock"),
        business_id,
    )
    cfg = root / "executor.json"
    cfg.write_text(
        json.dumps(
            {
                "business_id": business_id,
                "allowed_uids": [agent.pw_uid],
                "operator_uids": sorted(o.pw_uid for o in operators),
                "socket": str(root / "run" / "executor.sock"),
                "operator_socket": str(root / "op" / "operator.sock"),
                "ledger": str(ledger),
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


def runtime_entries(source: Path) -> list[Path]:
    """What of a checkout is the runtime (what ``install_app`` copies)."""
    return [
        e
        for e in sorted(source.iterdir())
        if not e.name.startswith(".")
        and e.name not in _NOT_RUNTIME
        and e.name not in ("node_modules", "__pycache__")
        and (e.is_dir() or e.is_file())
    ]


def install_app(
    dest: Path,
    *,
    python: Optional[str] = None,
    source: Optional[Path] = None,
    site_dirs: Optional[Sequence[str]] = None,
) -> Path:
    """A root-owned copy of a checkout's runtime under *dest*/app and a ``hermes`` launcher
    (*dest*/bin/hermes) that imports only from it; return the launcher.  The ledger owner runs
    Hermes and Olo (ingestion, ``hermes olo ...``, the cron shims ``hermes olo setup`` writes,
    which then run through *dest*/bin/python3) through it.  *source* (default: this checkout)
    must be root's alone; nothing is copied otherwise."""
    if os.geteuid() != 0:
        raise PermissionError("installing needs root")
    source = source or _CHECKOUT
    entries = runtime_entries(source)
    _verified(source, entries)
    app = dest / "app"
    if app.exists():
        shutil.rmtree(app)
    app.mkdir(parents=True)
    skip = shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules")
    for entry in entries:
        if entry.is_dir():
            shutil.copytree(entry, app / entry.name, ignore=skip, symlinks=True)
        else:
            shutil.copy2(entry, app / entry.name, follow_symlinks=False)
    _own(dest, 0, 0, 0o755)
    _root_owned(app)
    python = python or sys.executable
    boot = _boot(dest, app, python, site_dirs)
    launcher = dest / "bin" / "hermes"
    _launcher(launcher, python, boot, "hermes")
    return launcher


def launch_argv(
    root: Path, *module_args: str, python: Optional[str] = None
) -> list[str]:
    """The trusted interpreter command for ``olo.executor`` from the root-owned copy."""
    return [
        python or sys.executable,
        "-I",
        "-S",
        str(root / "bin" / "olo-boot.py"),
        "executor",
        *module_args,
    ]


def systemd_unit(
    root: Path, business_id: str, exec_user: str, *, python: Optional[str] = None
) -> str:
    """A system unit for this business's executor (written by the operator to /etc/systemd/system).

    The executor's user must be a member of the ledger group; systemd gives a service its
    user's supplementary groups."""
    argv = " ".join(
        _quote(a)
        for a in launch_argv(root, "serve", str(root / "executor.json"), python=python)
    )
    return (
        f"[Unit]\nDescription=Olo executor for {business_id}\n\n[Service]\nUser={exec_user}\n"
        f"Group={exec_user}\nExecStart={argv}\nRestart=on-failure\nRestartSec=2\nUMask=0077\n"
        "NoNewPrivileges=yes\nPrivateTmp=yes\nProtectSystem=strict\nProtectHome=read-only\n"
        f"ReadWritePaths={root / 'state'} {root / 'run'} {root / 'op'}\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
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
