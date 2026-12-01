"""olo.executor — the privileged executor for the first business action: an approved Gmail draft.

The executor runs under its own OS identity, apart from the business's user
(which runs the Hermes agent, ingestion and the ``hermes olo`` CLI).  It alone
can open its store and its credential directory, and it does one thing:
create a draft reply exactly as an operator approved it, at most once, while
the approval is live and the ledger is as it was when approved.  It never
sends.  No Gmail write is implemented; the only writer is a local outbox.

Modules:
    protocol  the six request shapes, validation, the action hash (stdlib only)
    store     the executor's own database: operator verifiers, requests, events
    outbox    where an approved draft is written (local outbox; no Gmail call)
    server    the socket server: peer uid, validation, approval and state checks
    client    one request from the business side
    install   root provisioning: directories, root-owned code copy, systemd unit
    __main__  ``serve`` and ``enroll``

The business side builds a proposal from the ledger in ``olo.draft_action`` and talks to
the executor through ``olo.actions`` (the agent's proposal tool, ``hermes olo actions``).
Design and limits: docs/olo/m4/ACTION_BOUNDARY.md.
"""
