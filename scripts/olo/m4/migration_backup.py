"""Back up, verify and restore a directory holding Olo's SQLite files (a Hermes home, a shared
ledger directory, an executor root), for the protected-host migration
(``docs/olo/m4/MIGRATION_RUNBOOK.md``).

Standard library only (Python 3.11 or later); run it as root with the audited flags, with
root's trusted interpreter (``/root/olo_linux_venv/bin/python`` on the M3 host)::

    python -I -S migration_backup.py backup  <source dir> <new backup dir>
    python -I -S migration_backup.py verify  <backup dir>
    python -I -S migration_backup.py restore <backup dir> <new target dir>

``backup``
    Every SQLite database (by its header, whatever its name) is copied with SQLite's online
    backup API from a read-only connection: committed transactions still in its ``-wal`` are
    included, and a writer that is still attached cannot leave a torn copy.  Its ``-wal``,
    ``-shm`` and ``-journal`` files are not copied: the copy is one self-contained file in
    rollback-journal mode, and its next writer turns WAL back on.  Every
    other file is copied as it is, links as links.  A PostgreSQL data directory (Hindsight's
    embedded ``pg0``) is copied only while its server is stopped: a live ``postmaster.pid`` is
    refused, since files copied under a running server are not a backup.  The backup directory
    must not exist; it is created 0700, and ``MANIFEST.json`` records each entry's owner, mode
    and SHA-256 and, for each database, ``PRAGMA integrity_check``, its tables' row counts and
    the SHA-256 of its logical dump.  Which processes held a source file open is recorded too:
    the runbook stops every writer first, so the copies agree with each other, not only each
    with itself.
``verify``
    Recomputes all of it from the backup and compares it with the manifest.
``restore``
    Rebuilds the tree in a target that must not exist yet (never over live data), with each
    entry's recorded owner and mode, and verifies the result against the manifest.

Nothing here writes a source database, and nothing is ever deleted.  Like any reader, a
read-only connection to a database in WAL mode may create or update its ``-shm`` index (as
root, owned like the database).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

MANIFEST = "MANIFEST.json"
DATA = "data"
FORMAT = 1
_SQLITE_HEADER = b"SQLite format 3\x00"
_SIDE_FILES = ("-wal", "-shm", "-journal")


class BackupError(RuntimeError):
    pass


def _is_sqlite(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return f.read(16) == _SQLITE_HEADER
    except OSError:
        return False


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _describe_db(path: Path) -> dict:
    """Integrity, row counts and the logical dump's digest of the database at *path* (a copy:
    opened read-only and immutable, so nothing is written beside it)."""
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
            )
        ]
        counts = {
            t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables
        }
        dump = hashlib.sha256()
        for line in conn.iterdump():
            dump.update(line.encode("utf-8"))
            dump.update(b"\n")
        return {
            "integrity": integrity,
            "rows": counts,
            "logical_sha256": dump.hexdigest(),
        }
    finally:
        conn.close()


def _holders(paths: list[Path]) -> dict[str, list[int]]:
    """Which processes have each of *paths* open (from /proc; root sees every process)."""
    wanted = {str(p.resolve()): str(p) for p in paths}
    found: dict[str, list[int]] = {}
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            fds = list((proc / "fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target in wanted:
                found.setdefault(wanted[target], []).append(int(proc.name))
    return found


def _live_postmaster(pid_file: Path) -> bool:
    try:
        pid = int(pid_file.read_text(encoding="utf-8-sig").splitlines()[0])
    except (OSError, ValueError, IndexError):
        return False
    return Path(f"/proc/{pid}").exists()


def _copy_db(src: Path, dst: Path) -> None:
    try:
        source = sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True, timeout=30)
        source.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except sqlite3.OperationalError:
        # A WAL database whose -shm cannot be made by a read-only connection: only safe to read
        # as immutable when no log holds committed pages and nobody has it open.
        wal = Path(f"{src}-wal")
        if (wal.exists() and wal.stat().st_size) or _holders([src]):
            raise BackupError(
                f"{src}: cannot be opened read-only while it is in use"
            ) from None
        source = sqlite3.connect(f"{src.as_uri()}?mode=ro&immutable=1", uri=True)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
        # One self-contained file: no -wal beside the copy.  The first writer after a restore
        # turns WAL back on (``olo.store.connect``, ``install.share_ledger``).
        target.execute("PRAGMA journal_mode=DELETE")
    finally:
        target.close()
        source.close()


def _entry(path: Path, rel: str) -> dict:
    st = path.lstat()
    return {
        "path": rel,
        "uid": st.st_uid,
        "gid": st.st_gid,
        "mode": stat.S_IMODE(st.st_mode),
    }


def backup(source: Path, dest: Path) -> dict:
    source = source.resolve()
    if not source.is_dir():
        raise BackupError(f"{source} is not a directory")
    if dest.exists() or dest.is_symlink():
        raise BackupError(f"{dest} already exists: a backup never overwrites anything")
    for pid_file in source.rglob("postmaster.pid"):
        if _live_postmaster(pid_file):
            raise BackupError(
                f"{pid_file.parent}: its PostgreSQL server is running; stop it first"
                " (for Hindsight: `hermes olo hindsight stop` as the ledger owner)"
            )
    dest.mkdir(mode=0o700)
    data = dest / DATA
    data.mkdir(mode=0o700)
    entries, dbs, sources = [], {}, []
    for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
        here = Path(dirpath)
        rel_dir = here.relative_to(source)
        entries.append({**_entry(here, str(rel_dir)), "kind": "dir"})
        # Empty directories too: PostgreSQL will not start without its empty pg_* ones.
        (data / rel_dir).mkdir(parents=True, exist_ok=True, mode=0o700)
        dirnames.sort()
        for name in sorted(filenames) + [
            d for d in dirnames if (here / d).is_symlink()
        ]:
            p = here / name
            rel = str(rel_dir / name)
            out = data / rel
            out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if p.is_symlink():
                os.symlink(os.readlink(p), out)
                entries.append(
                    {**_entry(p, rel), "kind": "link", "target": os.readlink(p)}
                )
                continue
            if not p.is_file():
                entries.append(
                    {**_entry(p, rel), "kind": "skipped", "why": "not a regular file"}
                )
                continue
            if name.endswith(_SIDE_FILES) and _is_sqlite(
                Path(str(p).rsplit("-", 1)[0])
            ):
                continue  # its database's backup holds its committed content
            if _is_sqlite(p):
                _copy_db(p, out)
                dbs[rel] = _describe_db(out)
                sources.append(p)
                entries.append({**_entry(p, rel), "kind": "sqlite"})
            else:
                shutil.copyfile(p, out, follow_symlinks=False)
                entries.append(
                    {**_entry(p, rel), "kind": "file", "sha256": _sha256(out)}
                )
        dirnames[:] = [d for d in dirnames if not (here / d).is_symlink()]
    bad = {rel: d["integrity"] for rel, d in dbs.items() if d["integrity"] != "ok"}
    manifest = {
        "format": FORMAT,
        "source": str(source),
        "taken_at": datetime.now(UTC).isoformat(),
        "held_open_during_backup": {
            str(k): v
            for k, v in _holders(
                sources
                + [
                    Path(f"{s}{x}")
                    for s in sources
                    for x in _SIDE_FILES
                    if Path(f"{s}{x}").exists()
                ]
            ).items()
        },
        "entries": entries,
        "databases": dbs,
    }
    (dest / MANIFEST).write_text(
        json.dumps(manifest, indent=1, sort_keys=True), encoding="utf-8"
    )
    os.chmod(dest / MANIFEST, 0o600)
    if bad:
        raise BackupError(f"integrity_check failed in the backup: {bad}")
    return manifest


def _load(backup_dir: Path) -> dict:
    manifest = json.loads((backup_dir / MANIFEST).read_text(encoding="utf-8-sig"))
    if manifest.get("format") != FORMAT:
        raise BackupError(f"unknown backup format {manifest.get('format')!r}")
    return manifest


def _check_tree(root: Path, manifest: dict, *, owners: bool) -> list[str]:
    """What in *root* differs from the manifest (contents always; owners and modes if asked)."""
    problems = []
    for e in manifest["entries"]:
        p = root / e["path"]
        kind = e["kind"]
        if kind == "skipped":
            continue
        if kind == "link":
            if not p.is_symlink() or os.readlink(p) != e["target"]:
                problems.append(f"{e['path']}: link differs")
                continue
        elif not p.exists() or p.is_symlink():
            problems.append(f"{e['path']}: missing")
            continue
        elif kind == "file" and _sha256(p) != e["sha256"]:
            problems.append(f"{e['path']}: content differs")
        elif kind == "sqlite":
            got, want = _describe_db(p), manifest["databases"][e["path"]]
            if got != want:
                problems.append(f"{e['path']}: database differs ({got['integrity']})")
        if owners:
            st = p.lstat()
            if (st.st_uid, st.st_gid) != (e["uid"], e["gid"]):
                problems.append(f"{e['path']}: owner differs")
            if kind != "link" and stat.S_IMODE(st.st_mode) != e["mode"]:
                problems.append(f"{e['path']}: mode differs")
    return problems


def verify(backup_dir: Path) -> list[str]:
    return _check_tree(backup_dir / DATA, _load(backup_dir), owners=False)


def restore(backup_dir: Path, target: Path) -> list[str]:
    manifest = _load(backup_dir)
    problems = verify(backup_dir)
    if problems:
        raise BackupError(f"the backup does not match its manifest: {problems[:5]}")
    if target.exists() or target.is_symlink():
        raise BackupError(
            f"{target} already exists: a restore never overwrites anything"
        )
    data = backup_dir / DATA
    dirs = [e for e in manifest["entries"] if e["kind"] == "dir"]
    for e in dirs:
        (target / e["path"]).mkdir(parents=True, exist_ok=True, mode=0o700)
    for e in manifest["entries"]:
        p = target / e["path"]
        if e["kind"] == "link":
            os.symlink(e["target"], p)
        elif e["kind"] in ("file", "sqlite"):
            shutil.copyfile(data / e["path"], p)
        else:
            continue
        os.lchown(p, e["uid"], e["gid"])
        if e["kind"] != "link":
            os.chmod(p, e["mode"])
    for e in sorted(dirs, key=lambda e: e["path"].count("/"), reverse=True):
        p = target / e["path"]
        os.chown(p, e["uid"], e["gid"])
        os.chmod(p, e["mode"])
    return _check_tree(target, manifest, owners=True)


def main(argv: list[str]) -> int:
    usage = "usage: migration_backup.py backup SRC DEST | verify BACKUP | restore BACKUP TARGET"
    try:
        if len(argv) == 3 and argv[0] == "backup":
            m = backup(Path(argv[1]), Path(argv[2]))
            held = m["held_open_during_backup"]
            print(
                json.dumps(
                    {
                        "ok": True,
                        "databases": {
                            k: v["integrity"] for k, v in m["databases"].items()
                        },
                        "entries": len(m["entries"]),
                        "held_open_during_backup": held,
                    }
                )
            )
            return 0 if not held else 3
        if len(argv) == 2 and argv[0] == "verify":
            problems = verify(Path(argv[1]))
        elif len(argv) == 3 and argv[0] == "restore":
            problems = restore(Path(argv[1]), Path(argv[2]))
        else:
            print(usage, file=sys.stderr)
            return 2
    except (BackupError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps({"ok": not problems, "problems": problems}))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
