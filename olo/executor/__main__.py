"""``olo.executor`` entry points, run as the executor's identity (``install.launch_argv``).

    serve <config.json>                         serve the business and operator sockets
    enroll <config.json> <operator> <os user>   enrol an operator, who decides from that OS
                                                user only; passphrase on stdin
    enroll <config.json> <operator> <os user> --os-auth
                                                the same, authenticated by that OS user
                                                alone: no passphrase is read or kept
    enroll ... --may=<grant>                    the operator may also approve and execute
                                                that one action outside this host
                                                (``store.GRANTS``: gmail.draft creates a
                                                Gmail draft, never sends; calendar.move
                                                moves a Calendar event, emailing no one;
                                                gmail.send sends the reply confirming a
                                                move, approved with it);
                                                without one, its decisions reach the
                                                local outbox only
    enroll ... --delegated                      the operator decides for the owner (a
                                                development operator, a demo's approving
                                                process): its grants count only where the
                                                configuration sets test_executor
    gmail-consent <config.json> <client.json>   the executor's own gmail.compose grant
                                                (``gmail_token``), from Google's OAuth client
    gmail-refresh <config.json>                 renew the executor's access token
    calendar-consent <config.json> <client.json>
                                                the executor's own calendar.events grant,
                                                a separate consent by the calendar's owner
    calendar-refresh <config.json>              renew its access token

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
    from olo.executor import config, server, store

    args = list(argv if argv is not None else sys.argv[1:])
    if len(args) == 2 and args[0] == "serve":
        return server.main(args[1:])
    tokens = {"gmail-consent": 3, "gmail-refresh": 2}
    tokens |= {"calendar-consent": 3, "calendar-refresh": 2}
    if args and tokens.get(args[0]) == len(args):
        from olo.executor import gmail_token

        return gmail_token.main(args)
    flags = args[4:]
    grants = {f.removeprefix("--may=") for f in flags if f.startswith("--may=")}
    switches = {f for f in flags if not f.startswith("--may=")}
    os_auth, delegated = "--os-auth" in switches, "--delegated" in switches
    known = (
        len(flags) == len(set(flags))
        and switches <= {"--os-auth", "--delegated"}
        and grants <= store.GRANTS
    )
    if args[:1] == ["enroll"] and len(args) >= 4 and known:
        cfg = config.Config.load(Path(args[1]))
        uid = pwd.getpwnam(args[3]).pw_uid
        if uid not in cfg.operator_uids:
            print(
                f"olo executor: {args[3]} is not one of this business's operator users",
                file=sys.stderr,
            )
            return 2
        if delegated and grants and not cfg.test_executor:
            print(
                "olo executor: a delegated operator's grants count on a test executor only,"
                " and this configuration does not set test_executor",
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
            reach=frozenset(grants),
            delegated=delegated,
        )
        conn.close()
        how = ", authenticated by that OS user alone" if os_auth else ""
        reach = (
            f"; it may authorise {', '.join(sorted(grants))}"
            if grants
            else "; its decisions reach the local outbox only"
        )
        role = ", as a delegated operator (test executors only)" if delegated else ""
        print(
            f"olo executor: operator {args[2]} enrolled for {cfg.business_id},"
            f" deciding as {args[3]}{how}{reach}{role}"
        )
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
