"""Olo AI — path helpers resolved per call.

HX001: never hardcode ~/.hermes; always call get_hermes_home() at use time.
No side effects at import time.

A ledger directory may be **shared** with the OS group allowed to read the
ledger (the business agent's and the executor's identities; set up by root
with ``olo.executor.install.share_ledger``): it then carries the setgid bit.
Olo keeps that sharing (group read and traverse, never group write) and
restricts every other directory and file it owns to its owner.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Optional

from hermes_constants import get_hermes_home

#: Mode bits a shared ledger directory keeps: setgid, owner rwx, group r-x.
SHARED_DIR_MODE = stat.S_ISGID | 0o750
#: Mode of the ledger files in a shared directory: owner rw, group r.
SHARED_FILE_MODE = 0o640


def is_shared_dir(mode: int) -> bool:
    """A ledger directory shared read-only with its group (``share_ledger``)."""
    return bool(mode & stat.S_ISGID)


def private_dir_mode(mode: int) -> int:
    """The mode Olo enforces on a directory of its own: 0700, or 2750 when shared."""
    return SHARED_DIR_MODE if is_shared_dir(mode) else 0o700


def restrict_dir(path: Path) -> None:
    """Enforce ``private_dir_mode`` on *path*, changing nothing that is already right: the
    ledger owner is not in the ledger group, and a chmod by a non-member clears setgid."""
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode != private_dir_mode(mode):
        os.chmod(path, private_dir_mode(mode))


def olo_home() -> Path:
    """Return the Olo data directory inside the active Hermes home.

    Created with mode 0o700 on first call when it does not exist.
    Restricts an existing directory to 0o700 on POSIX (2750 when it is a
    shared ledger directory: group read, never write).

    Raises OSError on POSIX if the chmod fails (e.g. the directory is owned
    by a different user). Silent on Windows where chmod is a no-op.
    """
    path = get_hermes_home() / "olo"
    existed = path.is_dir()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        if existed:
            restrict_dir(path)
        else:
            os.chmod(path, 0o700)  # whatever the umask
    return path


def private_dir(*parts: str) -> Path:
    """A directory under the Hermes home that only its owner can open (0700), created level by
    level at that mode: never inside the ledger directory, which its group can read."""
    path = get_hermes_home()
    for part in parts:
        path = path / part
        path.mkdir(mode=0o700, exist_ok=True)
        if os.name != "nt" and stat.S_IMODE(path.stat().st_mode) != 0o700:
            os.chmod(path, 0o700)
    return path


#: Under the owner's Hermes home: ``operator_secrets_path``.
OPERATOR_SECRETS = ("olo_private", "operators.db")


def operator_secrets_path() -> Path:
    """The ledger owner's store of operator passphrase verifiers and grants (``olo.operator``):
    owner-only, outside the ledger the business agent's group reads (independent audit V9)."""
    return private_dir(OPERATOR_SECRETS[0]) / OPERATOR_SECRETS[1]


def secrets_pending_marker(db: Path) -> Path:
    """Present while operator secrets an older Olo kept in the ledger *db* may still be in its
    files (``olo.operator.attach_secrets``): until it goes, the files stay the owner's alone."""
    return Path(f"{db}-secrets-pending")


def ledger_files(db: Path) -> tuple[Path, ...]:
    """The database and every journal SQLite keeps beside it."""
    return (db, *(Path(f"{db}{s}") for s in ("-wal", "-shm", "-journal")))


def db_path() -> Path:
    """Return the path to the Olo SQLite database.

    The parent directory (olo_home()) is created with mode 0o700.
    The file itself is created with mode 0o600 by the store layer.
    """
    return olo_home() / "olo.db"


def business_ledger() -> Optional[Path]:
    """The ledger this Hermes profile's business agent reads, or None outside a business profile.

    The profile's own ``olo/olo.db`` (the ledger owner's profile), or the ledger
    another OS identity owns, recorded in ``olo/ledger.json`` by ``hermes olo
    link-ledger`` (the business agent's profile).  Creates nothing: a trusted
    profile without Olo state stays without it.
    """
    olo = get_hermes_home() / "olo"
    own = olo / "olo.db"
    if own.is_file():
        return own
    link = olo / "ledger.json"
    if link.is_file():
        return Path(json.loads(link.read_text(encoding="utf-8"))["ledger"])
    return None
