#!/usr/bin/env bash
# X2 Stage 1 participants isolation against a real, disposable Hindsight 1.2.1
# (scripts/olo/x2/hindsight_isolation_probe.py; report: docs/olo/x2/HINDSIGHT_ISOLATION_REAL.md).
#
# Run as root inside the WSL distro, from anywhere:
#   bash scripts/olo/x2/hindsight_isolation_run.sh stub OUT.json            # loopback stub model, no spend
#   OLO_MODEL_KEY_FILE=<owner's key file> \
#   bash scripts/olo/x2/hindsight_isolation_run.sh real OUT.json [STOP_USD] # deployed model, spend capped
#
# The Olo code under test is an archive of OLO_CANDIDATE (default: the verified X2 candidate), so
# the working tree does not influence the result; the probe itself runs from this checkout.  The
# stack is X1's (scripts/olo/x1/hindsight_probe_stack.sh, from the same archive): a disposable
# PostgreSQL role and database plus a Hindsight server on ::1, all removed on exit.  The model key
# reaches only the server process's environment; the real run's evidence, probe log and server
# log are checked for it before anything is kept (the key is never printed).
#
# Differences from the run that produced docs/olo/x2/*.json: that wrapper lived in a session
# scratch directory and hard-coded its paths, the owner's key file and its output location; the
# commands, stack, probe arguments and key check are otherwise the same.
set -euo pipefail
MODE=${1:?usage: hindsight_isolation_run.sh stub|real OUT.json [STOP_USD]}
OUT=${2:?usage: hindsight_isolation_run.sh stub|real OUT.json [STOP_USD]}
STOP=${3:-4.5}
SHA=${OLO_CANDIDATE:-f3fa3b9e8e3627cd19d44f10fd47daf5c63582c8}
REPO=$(cd "$(dirname "$0")/../../.." && pwd)
PROBE="$REPO/scripts/olo/x2/hindsight_isolation_probe.py"
OLO_PY=${OLO_PY:-/root/olo_linux_venv/bin/python}
SNAP=/var/tmp/olo-x2h-snap
W=/var/tmp/olo-x1-probe                 # the X1 stack's working directory
case "$MODE" in stub|real) ;; *) echo "mode is stub or real" >&2; exit 2 ;; esac
if [[ $MODE == real && ! -r ${OLO_MODEL_KEY_FILE:-} ]]; then
  echo "[run] real mode needs OLO_MODEL_KEY_FILE naming the owner's key file: stopping" >&2; exit 1
fi
KEY_FILE=${OLO_MODEL_KEY_FILE:-}

rm -rf "$SNAP"; mkdir -p "$SNAP"
git -C "$REPO" archive "$SHA" olo scripts/olo tests | tar -x -C "$SNAP"
echo "[run] snapshot of $(git -C "$REPO" rev-parse "$SHA") at $SNAP"
STACK="$SNAP/scripts/olo/x1/hindsight_probe_stack.sh"
cleanup() { OLO_PYTHONPATH="$SNAP" bash "$STACK" down || true; rm -rf "$SNAP"; }
trap cleanup EXIT
FLAG=--stub-llm
[[ $MODE == real ]] && FLAG=--real-model
OLO_PYTHONPATH="$SNAP" bash "$STACK" up $FLAG
unset OLO_MODEL_KEY_FILE DEEPSEEK_API_KEY HINDSIGHT_API_LLM_API_KEY
(cd "$SNAP" && TZ=UTC PYTHONPATH="$SNAP" "$OLO_PY" "$PROBE" \
   --base-url "http://[::1]:18931" --key-file "$W/tenant.key" --bank-prefix "x2$MODE" \
   --work-dir "$W/x2" --mode "$MODE" --stop-at-usd "$STOP" --json-out "$W/result.json") 2>&1 | tee "$W/probe.log"

key_value() {  # prints the key from KEY_FILE (a bare key, or a dotenv naming it); for grep -F only
  local name value
  if grep -q '=' "$KEY_FILE"; then
    for name in DEEPSEEK_API_KEY HINDSIGHT_API_LLM_API_KEY; do
      value=$(sed -n "s/^[[:space:]]*\(export[[:space:]]\+\)\?$name=//p" "$KEY_FILE" | head -n 1 | tr -d '\r\n')
      value=${value#\"}; value=${value%\"}; value=${value#\'}; value=${value%\'}
      [[ -n $value ]] && { printf '%s\n' "$value"; return 0; }
    done
    return 1
  fi
  tr -d '[:space:]' <"$KEY_FILE"; echo
}
if [[ $MODE == real ]]; then
  n=0
  for f in "$W/result.json" "$W/server.log" "$W/probe.log"; do
    [[ -f $f ]] && n=$((n + $(grep -c -F -f <(key_value) "$f" || true)))
  done
  if ((n > 0)); then echo "[run] model key found in the evidence: discarded" >&2; exit 1; fi
  echo "[run] model key absent from the evidence, the probe log and the server log"
fi
cp "$W/result.json" "$OUT"
echo "[run] results written to $OUT"
