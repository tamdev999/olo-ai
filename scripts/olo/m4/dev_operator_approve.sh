#!/bin/bash
# Development only: approve one action on the accept test executor as dev-operator.
# Run as root, installed root-owned beside dev_operator_approve.py (EXTRACTION_ACTIVATION.md §7.8,
# §7.11). Refuses unless the executor is configured as a test executor; what dev-operator may
# authorise there (local drafts, Gmail drafts through its gmail.draft grant, Calendar moves
# through its calendar.move grant, the reply confirming a move through its gmail.send grant) the executor
# enforces itself (ACTION_BOUNDARY.md §3, an operator's reach).
set -euo pipefail
[ "$#" -eq 1 ] || { echo "usage: $0 <request id>" >&2; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
/root/olo_linux_venv/bin/python -I - /var/lib/olo/accept/exec/executor.json <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
problems = [why for why, bad in (
    ("business is not accept", d.get("business_id") != "accept"),
    ("not a test executor", d.get("test_executor") is not True),
    ("draft_writer is neither local nor gmail", d.get("draft_writer", "local") not in ("local", "gmail")),
) if bad]
if problems:
    sys.exit("dev-operator: refused: " + "; ".join(problems))
PY
cd /
exec runuser -u olo-dev-op -- env -i PATH=/usr/bin:/bin LANG=C.UTF-8 \
  /root/olo_linux_venv/bin/python -I -S "$HERE/dev_operator_approve.py" "$1"
