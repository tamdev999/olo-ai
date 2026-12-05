#!/bin/bash
# Development only: approve one local-outbox draft on the accept test executor as dev-operator.
# Run as root, installed root-owned beside dev_operator_approve.py (EXTRACTION_ACTIVATION.md §7.8).
# Refuses unless the executor writes to its local outbox only and holds no Gmail write credential.
set -euo pipefail
[ "$#" -eq 1 ] || { echo "usage: $0 <request id>" >&2; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
/root/olo_linux_venv/bin/python -I - /var/lib/olo/accept/exec/executor.json <<'PY'
import json, os, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
problems = [why for why, bad in (
    ("business is not accept", d.get("business_id") != "accept"),
    ("draft_writer is not local", d.get("draft_writer", "local") != "local"),
    ("no local outbox", not d.get("outbox")),
    ("a Gmail write credential exists", bool(d.get("credential")) and os.path.exists(d["credential"])),
) if bad]
if problems:
    sys.exit("dev-operator: refused: " + "; ".join(problems))
PY
cd /
exec runuser -u olo-dev-op -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
  /root/olo_linux_venv/bin/python -I -S "$HERE/dev_operator_approve.py" "$1"
