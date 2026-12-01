"""Where an approved draft goes.  Today: a local outbox in the executor's own directory.

No Gmail write exists: Olo holds no ``gmail.compose`` grant.  ``LocalOutbox``
records each approved draft as one JSON file named by its idempotency key,
created with ``O_EXCL`` so a key is written at most once, and ``find`` lets an
interrupted execution adopt what it already wrote.  A Gmail writer, when
granted, keeps this interface: ``find`` by the key (stored on the draft) and
``create`` once.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional


class LocalOutbox:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def find(self, key: str) -> Optional[str]:
        """The draft id already written for *key*, or None."""
        return f"local:{key}" if self._path(key).exists() else None

    def create(self, key: str, draft: dict[str, Any]) -> str:
        """Write the draft for *key* exactly once; return its id."""
        fd = os.open(self._path(key), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(
                {"idempotency_key": key, "sent": False, **draft}, fh, sort_keys=True
            )
            fh.flush()
            os.fsync(fh.fileno())
        return f"local:{key}"
