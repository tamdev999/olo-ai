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

    <root>/code -> releases/<id>     root:root             the code the executor and the
    <root>/releases/<id>/olo/        root:root 0755/0644   operator command run (``_release``)
    <root>/bin/olo-boot.py           root:root 0644        the trusted start (olo.executor.boot)
    <root>/bin/python3               root:root 0755        the trusted interpreter
    <root>/bin/olo-operator          root:root 0755        the operator's command
    <root>/state/                    exec 0700             exec.db, outbox/
    <root>/credentials/              exec 0700             the future Gmail write credential
    <root>/run/                      exec:<agent gid> 0750       the business agent's socket
    <root>/op/                       exec:<operator group> 0750  the operators' socket
    <root>/executor.json             root:exec 0640        configuration; the ledger owner may
                                     + user:<owner>:r--    read it (ACL), nothing more

The executor's configuration holds no secret (paths, uids, the mailbox and calendar it acts
on, the approval lifetime, the scheduling rules), and the business bank renders the rules it
enforces (olo.memory.vault.enforced_configuration), so the ledger owner reads that one file in
place (``grant_config_read``, X1 remediation B4): a POSIX ACL entry gives that user read and
nothing else.  Root stays its only writer, the mode and group are unchanged, no group
membership changes, and ``credentials/``, ``state/`` and both sockets stay closed to it.  A
filesystem without ACLs refuses (the write raises) rather than open the file to everyone.

``install_app`` puts a root-owned copy of a checkout's runtime (``app``, a link
into ``releases``), the same ``bin/olo-boot.py`` and ``bin/python3``, and a
``hermes`` launcher where the ledger owner runs it.  An upgrade stages the new
copy beside the old one and switches the link in one rename.

Code is always run from root-owned copies through ``olo-boot.py`` with
``python -I -S`` (independent audit V1): no PYTHONPATH, no user site, no
script directory, and no ``site`` module, so no ``.pth`` file (an editable
install's import hook, a path entry) and no ``sitecustomize`` takes effect.
The checkout under ``/mnt/c`` is writable by every WSL user, so a trusted
identity importing from it could be made to run the business agent's code.
Installing copies only from a source that is root's alone
(``untrusted_source``): stage a verified copy of the checkout first.
``systemd_unit`` gives the executor's command to systemd, which restarts it
if it dies; ``scheduler_units`` and ``hindsight_unit`` run the ledger owner's
cron ticks and Hindsight supervisor.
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
import struct
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Optional

from olo.paths import OPERATOR_SECRETS, SHARED_DIR_MODE, SHARED_FILE_MODE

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


def _write_root(path: Path, text: str, mode: int) -> None:
    """Replace *path* with *text*, root-owned, in one rename: never seen half-written."""
    tmp = path.with_name(f".{path.name}.new")
    tmp.unlink(missing_ok=True)
    tmp.write_text(text, encoding="utf-8")
    _own(tmp, 0, 0, mode)
    os.replace(tmp, path)


def _release(dest: Path, link: str, entries: Sequence[Path]) -> Path:
    """Copy *entries* to a new directory under *dest*/releases, then point *dest*/*link* at
    it with one rename (independent audit N6); return *dest*/*link*.  A process starting at
    any moment imports one complete copy, never a half-written or missing one, and keeps
    importing from it (``olo.executor.boot`` resolves the link once).  The copy the link left
    is kept for the processes still running from it, until the next upgrade: restart the
    long-running ones (the executor, a gateway) after each.  An install from before releases
    has a directory at *link*: it is moved aside first, the one moment that path is
    missing."""
    releases = dest / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    _own(releases, 0, 0, 0o755)
    new = Path(tempfile.mkdtemp(prefix="r-", dir=releases))
    skip = shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules")
    for entry in entries:
        if entry.is_dir():
            shutil.copytree(entry, new / entry.name, ignore=skip, symlinks=True)
        else:
            shutil.copy2(entry, new / entry.name, follow_symlinks=False)
    _root_owned(new)
    tmp = dest / f".{link}.{new.name}"
    os.symlink(Path("releases") / new.name, tmp)
    os.lchown(tmp, 0, 0)
    current = dest / link
    previous = Path(os.path.realpath(current)) if current.exists() else None
    if current.is_dir() and not current.is_symlink():
        previous = releases / f"before-{new.name}"
        os.rename(current, previous)
    os.replace(tmp, current)
    # Compared resolved: under a linked *dest* the link's target and releases/<id> differ.
    keep = {new.resolve(), previous.resolve() if previous else None}
    for old in releases.iterdir():
        if old.resolve() not in keep:
            shutil.rmtree(old)
    return current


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


def _trusted_site(python: str, site_dirs: Optional[Sequence[str]]) -> list[str]:
    """*python*'s site-packages (or *site_dirs*), refused, before anything is copied, when
    anyone but root could change them or the interpreter (``olo.executor.boot.untrusted``).

    The interpreter is judged before it is run to ask for its site-packages (Neon F1): as
    root, an interpreter someone else can replace would run their code.  So is the
    ``pyvenv.cfg`` it reads at startup (beside it or one level up), which can name another
    standard library."""
    config = [
        c
        for c in (
            os.path.join(os.path.dirname(python), "pyvenv.cfg"),
            os.path.join(os.path.dirname(os.path.dirname(python)), "pyvenv.cfg"),
        )
        if os.path.lexists(c)
    ]
    _refuse_untrusted([python, *config])
    if not (os.path.isfile(python) and os.access(python, os.X_OK)):
        raise ValueError(f"{python} is not an executable interpreter")
    site = list(site_dirs or site_packages(python))
    _refuse_untrusted(site)
    return site


def _refuse_untrusted(paths: Sequence[str]) -> None:
    from olo.executor.boot import untrusted

    found = [p for d in paths for p in untrusted(d)]
    if found:
        raise ValueError(
            "refusing an interpreter anyone but root can change: " + "; ".join(found)
        )


def _boot(dest: Path, code_dir: Path, python: str, site: Sequence[str]) -> Path:
    """Install ``bin/olo-boot.py`` (``olo.executor.boot`` with its trusted path) and
    ``bin/python3`` (the trusted interpreter, as cron jobs and child processes see it) under
    *dest*, root-owned; return the boot file.  *site* is from ``_trusted_site``."""
    from olo.executor import boot

    trusted = [str(code_dir), *site]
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
    _write_root(target, source, 0o644)
    _launcher(wrapper, python, target, "python")
    return target


def _launcher(path: Path, python: str, boot: Path, *fixed: str) -> None:
    """A root-owned shell script that runs *boot* (``-I -S``) with *fixed* arguments first."""
    argv = " ".join(shlex.quote(str(a)) for a in (python, "-I", "-S", boot, *fixed))
    _write_root(
        path,
        "#!/bin/sh\n# Installed by olo.executor.install; root-owned, do not edit.\n"
        f'exec {argv} "$@"\n',
        0o755,
    )


def trusted_python(dest: Path) -> Path:
    """The trusted interpreter of an install: ``python3 -c CODE`` / ``-m MOD`` / ``SCRIPT``
    inside the boundary ``olo-boot.py`` enforces."""
    return dest / "bin" / "python3"


ACTIVITY_USAGE = "usage: olo activity [--follow] [--since 6h]"


def install_activity_command(path: Path, owner: Path, root: Path) -> Path:
    """``olo activity`` at *path* (e.g. /usr/local/bin/olo): the read-only feed of one business's
    records under *root* (olo.activity), run by the owner install's trusted interpreter.  It
    reads databases only their owners and root can read, so it is run as WSL's default user,
    root; the command takes no other subcommand."""
    if os.geteuid() != 0:
        raise PermissionError("installing needs root")
    _write_root(
        path,
        "#!/bin/sh\n# Installed by olo.executor.install; root-owned, do not edit.\n"
        f'[ "$1" = activity ] || {{ echo {shlex.quote(ACTIVITY_USAGE)} >&2; exit 2; }}\n'
        "shift\n"
        f"exec {shlex.quote(str(trusted_python(owner)))} -m olo.activity"
        f' --root {shlex.quote(str(root))} "$@"\n',
        0o755,
    )
    return path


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
    files a read-only reader needs (``olo.store.connect`` keeps them from then on).

    Refused, before anything moves or opens to the group, while operator secrets an older
    Olo kept in the ledger may still be in its files (independent audit N1)."""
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
        _open_as_owner(
            link / "olo.db", hermes_home, own
        )  # refuses before anything moves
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
    _open_as_owner(ledger, hermes_home, own)
    for p in (ledger, Path(f"{ledger}-wal"), Path(f"{ledger}-shm")):
        _own(p, own.pw_uid, gid, SHARED_FILE_MODE)
    return ledger


#: Run as the ledger owner, stdlib only (argv: the ledger, the owner's operator store): open
#: the ledger in WAL mode, creating the -wal and -shm files a read-only reader needs, and
#: refuse while operator secrets an older Olo kept in it may still be in its files: legacy
#: tables, the pending marker, or a store with no completed scrub (olo.operator.attach_secrets).
_OWNER_OPEN = """\
import os, sqlite3, sys
from pathlib import Path
db, store = sys.argv[1], Path(sys.argv[2])
c = sqlite3.connect(db)
c.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
c.execute("PRAGMA journal_mode=WAL")
c.execute("SELECT 1 FROM olo_bindings")
old = c.execute("SELECT 1 FROM sqlite_master WHERE name IN"
                " ('operator_credentials', 'operator_grants')").fetchone()
done = True
if store.exists():
    s = sqlite3.connect(store.as_uri() + "?mode=ro", uri=True)
    done = bool(s.execute("SELECT 1 FROM sqlite_master WHERE name = 'ledger_scrub'").fetchone()
                and s.execute("SELECT 1 FROM ledger_scrub").fetchone())
c.close()
if old or os.path.exists(db + "-secrets-pending") or not done:
    sys.exit("SECRETS_PENDING")
"""


def _open_as_owner(ledger: Path, hermes_home: Path, own: pwd.struct_passwd) -> None:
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
            _OWNER_OPEN,
            str(ledger),
            str(hermes_home.joinpath(*OPERATOR_SECRETS)),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
        cwd="/",
        timeout=60,
    )
    if opened.stderr.strip() == "SECRETS_PENDING":
        raise RuntimeError(
            "operator secrets an older Olo kept in the ledger may still be in its files: as"
            f" {own.pw_name}, run `hermes olo status` while nothing reads the ledger, then"
            " share it again"
        )
    if opened.returncode != 0:
        raise RuntimeError(
            f"the ledger owner could not open the ledger: {opened.stderr}"
        )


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
    mailbox: Optional[tuple[str, str]] = None,
) -> Path:
    """Lay out one business's executor under *root*; return its config path.  The code is
    copied from *source* (default: this checkout), which must be root's alone.  *mailbox*,
    ``(address, ingestion source)``, is the business mailbox whose customer emails a draft
    may answer in their thread; without it, such a reply is refused."""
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
    python = python or sys.executable
    site = _trusted_site(python, site_dirs)
    root.mkdir(parents=True, exist_ok=True)
    _own(root, 0, 0, 0o755)
    code = _release(root, "code", [source / "olo"])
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
    boot = _boot(root, code, python, site)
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
                **(
                    {"gmail": {"account": mailbox[0], "source": mailbox[1]}}
                    if mailbox
                    else {}
                ),
            },
            indent=1,
        ),
        encoding="utf-8",
    )
    _own(cfg, 0, ex.pw_gid, 0o640)
    grant_config_read(cfg, ledger)
    return cfg


#: The POSIX access ACL as Linux stores it (linux/posix_acl_xattr.h): a version, then
#: (tag, permissions, id) entries ordered by tag, then id.
_ACL_XATTR = "system.posix_acl_access"
_ACL_VERSION = 2
_ACL_USER_OBJ, _ACL_USER, _ACL_GROUP_OBJ, _ACL_GROUP, _ACL_MASK, _ACL_OTHER = (
    0x01, 0x02, 0x04, 0x08, 0x10, 0x20)
_ACL_UNDEFINED_ID = 0xFFFFFFFF
_R, _W = 4, 2


def grant_config_read(cfg: Path, ledger: Path) -> None:
    """Let the ledger owner (the worker) read the executor's configuration *cfg*, and nothing
    more: owner root read-write, the named user read, the group (the executor) read, others
    nothing.  Run as root; idempotent."""
    if os.geteuid() != 0:
        raise PermissionError("changing the executor's configuration needs root")
    reader = ledger.stat().st_uid
    st = cfg.stat()
    if st.st_uid != 0 or stat.S_IMODE(st.st_mode) & 0o022:
        raise ValueError(f"{cfg} must be root's and writable by root alone")
    if reader == 0:
        raise ValueError("the ledger owner is not root")
    entries = [(_ACL_USER_OBJ, _R | _W, _ACL_UNDEFINED_ID), (_ACL_USER, _R, reader),
               (_ACL_GROUP_OBJ, _R, _ACL_UNDEFINED_ID), (_ACL_MASK, _R, _ACL_UNDEFINED_ID),
               (_ACL_OTHER, 0, _ACL_UNDEFINED_ID)]
    os.setxattr(cfg, _ACL_XATTR, struct.pack("<I", _ACL_VERSION)
                + b"".join(struct.pack("<HHI", *e) for e in entries))
    if config_acl(cfg) != {"users": {reader: "r"}, "groups": {}, "mask": "r", "other": ""}:
        raise RuntimeError(f"{cfg}: the access list did not take effect")


def config_acl(cfg: Path) -> dict:
    """The named entries of *cfg*'s access ACL ({} entries when it has none)."""
    def perms(p: int) -> str:
        return ("r" if p & _R else "") + ("w" if p & _W else "") + ("x" if p & 1 else "")
    try:
        raw = os.getxattr(cfg, _ACL_XATTR)
    except OSError:
        return {"users": {}, "groups": {}, "mask": None, "other": None}
    out: dict = {"users": {}, "groups": {}, "mask": None, "other": None}
    for i in range(4, len(raw), 8):
        tag, perm, ident = struct.unpack("<HHI", raw[i:i + 8])
        if tag == _ACL_USER:
            out["users"][ident] = perms(perm)
        elif tag == _ACL_GROUP:
            out["groups"][ident] = perms(perm)
        elif tag == _ACL_MASK:
            out["mask"] = perms(perm)
        elif tag == _ACL_OTHER:
            out["other"] = perms(perm)
    return out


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
    python = python or sys.executable
    site = _trusted_site(python, site_dirs)
    dest.mkdir(parents=True, exist_ok=True)
    _own(dest, 0, 0, 0o755)
    app = _release(dest, "app", entries)
    boot = _boot(dest, app, python, site)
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


def token_units(
    root: Path,
    exec_user: str,
    unit: str,
    *,
    python: Optional[str] = None,
    every: str = "15min",
    which: str = "gmail",
) -> dict[str, str]:
    """systemd units that keep one of the executor's access tokens current (``gmail_token``;
    *which*: ``gmail`` or ``calendar``): ``<which>-refresh`` as the executor's user every
    *every*, able to write its private ``credentials/`` directory and nothing else.  The
    operator writes them to /etc/systemd/system beside *unit* (the executor's own unit) and
    enables the timer only after ``<which>-consent`` has kept a grant."""
    argv = " ".join(
        _quote(a)
        for a in launch_argv(
            root, f"{which}-refresh", str(root / "executor.json"), python=python
        )
    )
    what, name = (
        ("Gmail", f"{unit}-token")
        if which == "gmail"
        else ("Calendar", f"{unit}-{which}-token")
    )
    service = (
        f"[Unit]\nDescription=Renew the {what} access token of {unit}\n\n"
        f"[Service]\nType=oneshot\nUser={exec_user}\nGroup={exec_user}\nExecStart={argv}\n"
        "UMask=0077\nNoNewPrivileges=yes\nPrivateTmp=yes\nProtectSystem=strict\n"
        f"ProtectHome=read-only\nReadWritePaths={root / 'credentials'}\n"
    )
    timer = (
        f"[Unit]\nDescription=Renew the {what} access token of {unit}, every {every}\n\n"
        f"[Timer]\nOnActiveSec=10s\nOnUnitActiveSec={every}\nAccuracySec=10s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return {f"{name}.service": service, f"{name}.timer": timer}


def scheduler_units(
    install: Path, owner: str, hermes_home: Path, *, every: str = "1min"
) -> dict[str, str]:
    """systemd units that run the ledger owner's Olo cron jobs unattended (independent audit
    N5): ``hermes cron tick`` through the install's ``bin/hermes`` every *every*, as *owner*,
    with no environment but its Hermes home.  The operator writes them to
    /etc/systemd/system and runs ``systemctl enable --now olo-cron-<owner>.timer``."""
    home = _quote(f"HERMES_HOME={hermes_home}")
    service = (
        f"[Unit]\nDescription=Olo scheduled jobs of {owner} (hermes cron tick)\n\n"
        f"[Service]\nType=oneshot\nUser={owner}\nEnvironment={home}\n"
        f"WorkingDirectory={_quote(str(hermes_home))}\n"
        f"ExecStart={_quote(str(install / 'bin' / 'hermes'))} cron tick\n"
        "UMask=0077\nNoNewPrivileges=yes\n"
    )
    timer = (
        f"[Unit]\nDescription=Olo scheduled jobs of {owner}, every {every}\n\n"
        f"[Timer]\nOnActiveSec={every}\nOnUnitActiveSec={every}\nAccuracySec=1s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return {f"olo-cron-{owner}.service": service, f"olo-cron-{owner}.timer": timer}


def hindsight_unit(
    install: Path, owner: str, hermes_home: Path, *, interval: int = 60
) -> dict[str, str]:
    """A system unit that runs the ledger owner's Hindsight supervisor
    (olo.hindsight_service) as a service of its own, replacing its every-minute cron job:
    pause that job, or two supervisors compete.  As a cron job the supervisor started the
    server inside a ``hermes cron tick``, whose control group systemd stops when the oneshot
    tick ends, so the server died with every tick (live drain, 2026-12-04).

    Start is an operator start, then the supervision loop every *interval* seconds; both are
    in ExecStart because systemd kills what ExecStartPre= forks.  ``start`` refuses while the
    recorded server is alive, and the loop then supervises that one.  Stop ends the loop
    first, so no pass restarts the server it is stopping, then runs the operator stop, which
    ends the server and fast-shuts its embedded database before systemd signals anything
    left.  When the loop dies systemd skips ExecStop= and signals what is left: SIGINT, the
    embedded PostgreSQL's fast shutdown and the server's graceful one, then restarts the unit.
    """
    hermes = str(install / "bin" / "hermes")
    run = (
        f"{shlex.quote(hermes)} olo hindsight start; exec {shlex.quote(hermes)} olo hindsight"
        f" supervise --loop --interval {interval}"
    )
    service = (
        f"[Unit]\nDescription=Olo Hindsight of {owner} (supervised server)\n"
        "StartLimitIntervalSec=300\nStartLimitBurst=5\n\n"
        f"[Service]\nType=simple\nUser={owner}\n"
        f"Environment={_quote(f'HERMES_HOME={hermes_home}')}\n"
        f"WorkingDirectory={_quote(str(hermes_home))}\n"
        f"ExecStart=/bin/sh -c {_quote(run)}\n"
        "ExecStop=-/bin/kill -s TERM $MAINPID\n"
        f"ExecStop={_quote(hermes)} olo hindsight stop --reason {_quote('systemd stop')}\n"
        "KillSignal=SIGINT\nRestart=on-failure\nRestartSec=10\nTimeoutStopSec=90\n"
        "UMask=0077\nNoNewPrivileges=yes\n\n"
        "[Install]\nWantedBy=multi-user.target\n"
    )
    return {f"olo-hindsight-{owner}.service": service}


def _quote(arg: str) -> str:
    return (
        '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'
        if any(c in arg for c in " \";'")
        else arg
    )


def is_private(path: Path, uid: int) -> bool:
    st = path.stat()
    return st.st_uid == uid and not st.st_mode & (stat.S_IRWXG | stat.S_IRWXO)
