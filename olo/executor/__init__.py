"""olo.executor — the privileged executor for the first business action: an approved Gmail draft.

The executor runs under its own OS identity, apart from the business agent's
(which runs the Hermes agent and proposes), the ledger owner's (which owns
olo.db and runs ingestion) and the operators' (which approve).  It alone can
open its store and its credential directory, it reads the ledger itself
(read-only), and it does one thing: create a draft reply exactly as an
operator approved it, at most once, while the approval is live and the
ledger is as it was when proposed and approved.  It never sends.  No Gmail
write is implemented; the only writer is a local outbox.

Modules:
    protocol  the six request shapes, validation, the action hash (stdlib only)
    store     the executor's own database: operator verifiers, requests, events
    outbox    where an approved draft is written (local outbox; no Gmail call)
    server    the two sockets (business agent, operators): peer uid, role, validation,
              the ledger read, approval and state checks
    client    one request to a socket
    operator  ``olo-operator``: the operator's review, approval and rejection
    install   root provisioning: ledger sharing, directories, root-owned code copies and
              launchers, systemd unit
    __main__  ``serve`` and ``enroll``

The business agent proposes through ``olo.actions`` (its ``olo_propose_reply`` tool,
``hermes olo actions``); the action's ledger facts come from ``olo.draft_action``, run here.
Design and limits: docs/olo/m4/ACTION_BOUNDARY.md.
"""
