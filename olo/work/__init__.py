"""olo.work — the scheduled work pass: what every run of the worker does once collection is over
(X2; specification §4, §6).

* ``settings`` — the models a pass may use, read from ``olo.models`` in the worker's config.yaml.
* ``owed``     — what the business's records leave owed.
* ``turns``    — which piece of it is attempted next, and of which share.
* ``run``      — the pass itself, its lease, its steps and what its result says.
* ``report``   — what the last pass left undone, and the work items there are, for the operator.

``olo.runner.main`` runs a pass after each source's collection, whether that succeeded or not.
"""
from __future__ import annotations

from olo.work.run import Worked, run_pass
from olo.work.settings import Models, configured

__all__ = ["Models", "Worked", "configured", "run_pass"]
