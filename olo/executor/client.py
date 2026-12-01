"""Talking to a business's executor from the business side: one request, one reply."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any


class ExecutorUnavailable(ConnectionError):
    """The executor is not running, not reachable from this identity, or hung up."""


def request(
    socket_path: Path, payload: dict[str, Any], *, timeout: float = 30.0
) -> dict[str, Any]:
    """Send *payload* (with its ``op``) and return the executor's reply."""
    frame = json.dumps(payload).encode("utf-8") + b"\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(socket_path))
            s.sendall(frame)
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
    except OSError as exc:
        raise ExecutorUnavailable(
            f"executor at {socket_path}: {exc.strerror or exc}"
        ) from exc
    if not buf:
        raise ExecutorUnavailable(
            f"executor at {socket_path} closed the connection without a reply"
        )
    return json.loads(buf)
