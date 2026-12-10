"""olo/context_first — the business agent understands the customer (docs/olo/m4/CONTEXT_FIRST.md).

The agent reads the customer's email in full context, through tools bound to the run's
verified customer, chooses an action among the facts the tools issued (handles), and submits
one proposal that code checks for what code can check: that every handle was issued in this
run and is still fresh, that the slot is allowed and free, that the move changes something,
that every quote is the customer's own words.  Code never reads what the customer meant.  The
approval and the executor are unchanged.

Off unless the profile opts in (``flag``).

Modules:

- ``flag``      whether this profile runs the context-first agent (``olo.context_first``).
- ``runs``      the run store: a run bound to one verified customer, the handles its tools
                issued, every submission and its verdict, and the offers sent to customers.
- ``render``    times and days as code writes them: slot labels, the day table, placeholders.
- ``prompt``    the run context the trigger starts the agent with.
- ``tools``     the agent's tools, scoped to the run's customer.
- ``proposal``  the proposal envelope and the checks made before the operator sees it.
- ``critic``    a second, fresh model reading: does the outcome contradict the customer?

No side effects at import time.
"""

__all__: list[str] = []
