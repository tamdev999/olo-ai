"""olo/context_first — what a business-agent run may refer to, and how facts enter its text.

Modules:

- ``runs``      the run store: a run bound to one verified customer, the handles its tools
                issued (a proposal refers to facts only by the handles issued in its own run),
                and every submission with its verdict.
- ``render``    times and days as code writes them: slot labels, the day table, and the
                ``{{placeholder}}`` filling by which facts enter a reply.

No side effects at import time.
"""

__all__: list[str] = []
