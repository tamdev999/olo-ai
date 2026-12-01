"""``olo.executor`` entry points, run as the executor's identity (``install.launch_argv``).

    serve <config.json>                         serve the business and operator sockets
    enroll <config.json> <operator>             enrol an operator; passphrase on stdin

Both run as the executor's user (``runuser -u <exec user> -- <launch_argv>``).
Enrolment opens the executor's own store, which only that user can open: the
business agent's user cannot enrol an operator.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional


def main(argv: Optional[list[str]] = None) -> int:
    from olo.executor import server, store

    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) == 2 and args[0] == "serve":
        return server.main(args[1:])
    if len(args) == 3 and args[0] == "enroll":
        cfg = server.Config.load(Path(args[1]))
        conn = store.connect(cfg.store)
        store.enroll(conn, cfg.business_id, args[2], sys.stdin.readline().rstrip("\n"))
        conn.close()
        print(f"olo executor: operator {args[2]} enrolled for {cfg.business_id}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
