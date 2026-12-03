"""The trusted start of every Olo process that runs as a trusted identity (independent audit V1).

``olo.executor.install`` copies this file, root-owned, to ``<install>/bin/olo-boot.py`` with
``TRUSTED`` filled in, and every trusted command runs it as::

    <python> -I -S <install>/bin/olo-boot.py ENTRY [ARGS...]

``-I`` ignores ``PYTHON*`` variables, the user's site directory and the script's directory.
``-S`` skips the ``site`` module entirely, so no ``.pth`` file in any site-packages runs or
extends ``sys.path`` and no ``sitecustomize`` or ``usercustomize`` is imported: neither an
editable install's import hook nor a path entry pointing at a writable checkout (``/mnt/c`` is
world-writable in WSL) can take effect.  Then this file puts exactly ``TRUSTED`` on the path
(the root-owned code copy first, the interpreter's site-packages after the standard library, as
plain directories) and refuses to start when the interpreter or any directory on the path, or
any of their ancestors, is not root's or can be written by group or others (a sticky directory
such as ``/tmp`` excepted).

Entries: ``hermes`` (the Hermes CLI), ``operator`` (``olo-operator``), ``executor``
(``olo.executor``) and ``python``, which runs like the interpreter (``-c CODE``, ``-m MODULE`` or
a script) and is what ``<install>/bin/python3`` runs.  ``sys.executable`` is set to that
wrapper, so a cron job set up from here, or any process this one starts with
``sys.executable``, starts inside the same boundary.

Standard library only: it runs before anything is imported from ``TRUSTED``.
"""

import os
import runpy
import stat
import sys

TRUSTED: list = []  # filled in at install: [code copy, *site-packages]
PYTHON_WRAPPER = ""  # filled in at install: <install>/bin/python3

#: Interpreter options the ``python`` entry accepts and ignores (it is always -I -S).
_FLAGS = frozenset({"-u", "-B", "-E", "-s", "-I", "-S", "-O", "-OO", "-q", "-b", "-bb"})


def untrusted(path):
    """Why *path* could be replaced by someone other than root, or [] (independent audit N2).

    Every component from ``/`` down is checked as it is (``lstat``): a symbolic link must
    be root's (in a sticky directory its owner may replace it), then what it points to is
    walked the same way, ``..`` included.  A component that does not exist ends the walk:
    whoever can write the directory it would be created in could create it, so that
    directory must be root's alone, sticky or not."""
    found = []
    pending = [c for c in os.path.join(os.getcwd(), path).split("/") if c]
    here, links = "/", 0
    found += _replaceable("/", os.lstat("/"))
    while pending:
        name = pending.pop(0)
        if name == ".":
            continue
        if name == "..":
            here = os.path.dirname(here)
            continue
        nxt = os.path.join(here, name)
        try:
            st = os.lstat(nxt)
        except (FileNotFoundError, NotADirectoryError):
            if os.lstat(here).st_mode & 0o022:
                found.append(f"{nxt} does not exist and {here} lets others create it")
            return found
        found += _replaceable(nxt, st)
        if not stat.S_ISLNK(st.st_mode):
            here = nxt
            continue
        links += 1
        if links > 40:
            return [*found, f"{path}: too many symbolic links"]
        target = os.readlink(nxt)
        pending[:0] = [c for c in target.split("/") if c]
        if target.startswith("/"):
            here = "/"
    return found


def _replaceable(path, st):
    if st.st_uid != 0:
        return [f"{path} belongs to uid {st.st_uid}"]
    sticky = stat.S_ISDIR(st.st_mode) and st.st_mode & stat.S_ISVTX
    if st.st_mode & 0o022 and not sticky and not stat.S_ISLNK(st.st_mode):
        return [f"{path} is writable by group or others"]
    return []


def _python(args):
    """``python [flags] (-c CODE | -m MODULE | SCRIPT) [ARGS]``."""
    while args and (args[0] in _FLAGS or args[0] in ("-X", "-W")):
        args = args[2:] if args[0] in ("-X", "-W") else args[1:]
    if not args:
        raise SystemExit("olo-boot: an interactive interpreter is not offered")
    if args[0] == "-c":
        sys.argv = ["-c", *args[2:]]
        exec(compile(args[1], "<string>", "exec"), {"__name__": "__main__"})
    elif args[0] == "-m":
        sys.argv = [args[1], *args[2:]]
        runpy.run_module(args[1], run_name="__main__", alter_sys=True)
    else:
        sys.argv = list(args)
        runpy.run_path(args[0], run_name="__main__")


def _hermes(args):
    sys.argv = ["hermes", *args]
    from hermes_cli.main import main

    return main()


def _operator(args):
    from olo.executor.operator import main

    return main(args)


def _executor(args):
    from olo.executor.__main__ import main

    return main(args)


ENTRIES = {
    "hermes": _hermes,
    "operator": _operator,
    "executor": _executor,
    "python": _python,
}


def main():
    if not (sys.flags.isolated and sys.flags.no_site):
        raise SystemExit("olo-boot: run with python -I -S")
    stdlib = [p for p in sys.path if p]
    sys.path[:] = [TRUSTED[0], *stdlib, *TRUSTED[1:]]
    checked = [__file__, sys.executable, PYTHON_WRAPPER, *sys.path]
    problems = [p for d in checked if d for p in untrusted(d)]
    if problems:
        raise SystemExit(
            "olo-boot: refusing to run untrusted code: " + "; ".join(problems)
        )
    # One release for the whole process: an upgrade switches the install's link to another
    # (olo.executor.install._release), and parts of Hermes resolve their own paths.
    sys.path[0] = os.path.realpath(TRUSTED[0])
    if len(sys.argv) < 2 or sys.argv[1] not in ENTRIES:
        raise SystemExit(f"olo-boot: ENTRY must be one of {', '.join(ENTRIES)}")
    if PYTHON_WRAPPER:
        sys.executable = PYTHON_WRAPPER
    return ENTRIES[sys.argv[1]](sys.argv[2:])


if __name__ == "__main__":
    sys.exit(main())
