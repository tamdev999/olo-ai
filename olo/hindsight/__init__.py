"""olo.hindsight — Olo's own access to a business's Hindsight server.

``client``  the loopback-only, no-redirect HTTP client (``HindsightClient``, ``HindsightConfig``)
            every Olo call to Hindsight goes through;
``budget``  the usage guard and token accounting the projection stage checks before it submits;
``lifecycle`` the supervisor's record of Hindsight's starts, and which operations a restart settles;
``refresh`` the mental-model refresh the business bank owes: what it asks for and what settles it;
``setup.sh``, ``config_option_b.env.template``, ``requirements-hindsight.lock``: the
            per-business server's setup, configuration and pinned dependencies.
"""
