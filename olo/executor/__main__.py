"""``olo.executor`` entry points, run as the executor's identity (``install.launch_argv``).

    serve <config.json>                         serve the business and operator sockets
    enroll <config.json> <operator> <os user>   enrol an operator, who decides from that OS
                                                user only; passphrase on stdin
    enroll <config.json> <operator> <os user> --os-auth
                                                the same, authenticated by that OS user
                                                alone: no passphrase is read or kept
    enroll ... --external                       (with or without --os-auth) the operator may
                                                also approve and execute a write outside
                                                this host (a Gmail draft); without it, its
                                                decisions reach the local outbox only
    gmail-consent <config.json> <client.json>   the executor's own gmail.compose grant
                                                (``gmail_token``), from Google's OAuth client
    gmail-refresh <config.json>                 renew the executor's access token

All run as the executor's user (``runuser -u <exec user> -- <launch_argv>``).
Enrolment opens the executor's own store, which only that user can open: the
business agent's user cannot enrol an operator.  The OS user must be one of
the configuration's ``operator_uids``.
"""

from __future__ import annotations

import pwd
import sys
from pathlib import Path
from typing import Optional


def main(argv: Optional[list[str]] = None) -> int:
    from olo.executor import server, store

    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) == 2 and args[0] == "serve":
        return server.main(args[1:])
    if (args[:1], len(args)) in ((["gmail-consent"], 3), (["gmail-refresh"], 2)):
        from olo.executor import gmail_token

        return gmail_token.main(args)
    flags = args[4:]
    os_auth, external = "--os-auth" in flags, "--external" in flags
    known = len(flags) == len(set(flags)) and set(flags) <= {"--os-auth", "--external"}
    if args[:1] == ["enroll"] and len(args) >= 4 and known:
        cfg = server.Config.load(Path(args[1]))
        uid = pwd.getpwnam(args[3]).pw_uid
        if uid not in cfg.operator_uids:
            print(
                f"olo executor: {args[3]} is not one of this business's operator users",
                file=sys.stderr,
            )
            return 2
        conn = store.connect(cfg.store)
        passphrase = "" if os_auth else sys.stdin.readline().rstrip("\n")
        store.enroll(
            conn,
            cfg.business_id,
            args[2],
            passphrase,
            uid=uid,
            os_auth=os_auth,
            external=external,
        )
        conn.close()
        how = ", authenticated by that OS user alone" if os_auth else ""
        reach = (
            "; it may authorise external actions"
            if external
            else "; its decisions reach the local outbox only"
        )
        print(
            f"olo executor: operator {args[2]} enrolled for {cfg.business_id},"
            f" deciding as {args[3]}{how}{reach}"
        )
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
