#!/bin/bash
# The live context-first evaluation, as root, in an installation of its own:
#
#   protected_run.sh CHECKOUT SHA OUT [run.py options...]
#
# 1. A verified clone of SHA (/opt/olo/src-eval-<sha10>: root-owned, clean, exactly at SHA).
# 2. install_app from it to /opt/olo/eval-cf with the harness and fixtures included
#    (include=scripts,tests): a release of its own behind its own olo-boot.py; the business's
#    installs (/opt/olo/owner, the executor's) are not touched.
# 3. In a private mount namespace: the executor's directory (socket, credentials, state) and the
#    ledger's are covered by empty tmpfs; the agent's Hermes home is mounted read-only.  As the
#    business agent's OS identity (no new privileges, no capabilities), with an empty
#    environment, the eval's interpreter first proves it reaches no executor and no ledger, then
#    runs ``run.py --live --runtime --hermes``: the key is read in that process from the agent's
#    own home by Hermes's loader and never leaves it; every model request goes through the
#    per-case meter; Google is faked; every world is a fixture under OUT.
# 4. OUT (created here, the agent's, 0700) holds results.json and the log; nothing else is
#    written outside the namespace's temporary files.
#
# Nothing here starts, stops or reconfigures the deployed agent, trigger, executor or ledger.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "root only"; exit 1; }
CHECKOUT=$1 SHA=$2 OUT=$3; shift 3
[ ${#SHA} = 40 ] || { echo "a full SHA"; exit 1; }
RPY=/root/olo_linux_venv/bin/python
AGENT=olo-accept-agent V=/var/lib/olo/accept
S=/opt/olo/src-eval-${SHA:0:10} D=/opt/olo/eval-cf

if [ ! -e "$S" ]; then
  git -c core.autocrlf=false clone -q --no-checkout "$CHECKOUT" "$S"
  git -C "$S" -c core.autocrlf=false checkout -q "$SHA"
  chown -R root:root "$S" && chmod -R go-w "$S"
fi
[ "$(git -C "$S" rev-parse HEAD)" = "$SHA" ] && [ -z "$(git -C "$S" status --porcelain)" ] \
  || { echo "$S is not exactly $SHA: stop"; exit 1; }
echo "clone $S at ${SHA:0:10}, clean; writable by group/other:" \
  "$(find "$S" \( -perm -g+w -o -perm -o+w \) ! -type l | wc -l)"
(cd / && env -i PATH=/usr/bin:/bin PYTHONPATH="$S" $RPY -c 'import sys
from pathlib import Path
from olo.executor import install
install.install_app(Path(sys.argv[1]), source=Path(sys.argv[2]), include=("scripts", "tests"))
print("installed", sys.argv[1], "->", (Path(sys.argv[1]) / "app").readlink())' "$D" "$S")

[ -e "$OUT" ] && { echo "$OUT exists: stop"; exit 1; }
mkdir -m 0700 "$OUT" && chown "$AGENT:$AGENT" "$OUT"

unshare -m --propagation private bash -s "$D" "$OUT" "$AGENT" "$V" "$@" <<'NS'
set -euo pipefail
D=$1 OUT=$2 AGENT=$3 V=$4; shift 4
mount -t tmpfs -o mode=0755,size=1m tmpfs "$V/exec"
mount -t tmpfs -o mode=0700,size=1m tmpfs "$V/ledger"
mount --bind "$V/agent" "$V/agent" && mount -o remount,bind,ro "$V/agent"
as_agent() {
  cd "$OUT" && setpriv --reuid="$AGENT" --regid="$AGENT" --init-groups --no-new-privs \
    --inh-caps=-all --bounding-set=-all \
    env -i HOME="$OUT" HERMES_HOME="$V/agent" TMPDIR="$OUT" PATH=/usr/bin:/bin LANG=C.UTF-8 \
    "$D/bin/python3" "$@"
}
as_agent -c 'import os
from olo.actions import ActionRefused, executor_socket
from olo.paths import business_ledger
try:
    sock = executor_socket().exists()
except ActionRefused:  # not connected: nothing to reach
    sock = False
ledger = business_ledger()
reach = {"executor socket": sock, "ledger": bool(ledger and ledger.exists()),
         "agent home writable": os.access(os.environ["HERMES_HOME"], os.W_OK)}
print("isolation:", reach)
raise SystemExit(1 if any(reach.values()) else 0)'
as_agent -m scripts.olo.m4.context_first_eval.run --live --runtime --hermes \
  --out "$OUT/results.json" "$@" 2>"$OUT/stderr.log"
NS
