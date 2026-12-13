#!/usr/bin/env bash
# X1 Hindsight probe stack: a disposable PostgreSQL database + Hindsight server (+ loopback
# stub model), all bound to the IPv6 loopback ::1, for scripts/olo/x1/hindsight_probe.py.
# ::1 rather than 127.0.0.1: inside this WSL distro IPv4 loopback connections are relayed
# through Windows and hang or reset (PostgreSQL on 5432, Hindsight after a few hundred
# requests); the IPv6 loopback stays inside the distro.  Both are loopback-only.
#
# Run as root inside the WSL distro, from the repository root (OLO_PYTHONPATH may point at a
# snapshot of a commit, e.g. `git archive <commit> olo | tar -x -C DIR`, to pin the Olo code):
#   bash scripts/olo/x1/hindsight_probe_stack.sh up [--stub-llm]   # start (deployed config / stub model)
#   bash scripts/olo/x1/hindsight_probe_stack.sh down              # stop and remove everything
#   bash scripts/olo/x1/hindsight_probe_stack.sh all OUT.json      # A then B run, merged results
#   bash scripts/olo/x1/hindsight_probe_stack.sh after OUT.json    # X1 live checks + probe rerun
#   bash scripts/olo/x1/hindsight_probe_stack.sh real stub OUT.json  # real-model script, stub model
#   bash scripts/olo/x1/hindsight_probe_stack.sh real real OUT.json  # real model (deepseek-flash;
#        key from the owner's key file into the server's environment only; spend capped)
#   bash scripts/olo/x1/hindsight_probe_stack.sh verify stub|real OUTDIR  # X1 technical remediation:
#        the 4112d85c8c deployment (OLO_LEGACY_COMMIT) upgraded to this checkout, on one server
#
# What it touches, and nothing else:
#   * system PostgreSQL 14 on loopback port 5432 (reached over ::1): role + database "olo_x1_probe" (dropped on down);
#   * /var/tmp/olo-x1-probe/ (working dir, key files, logs, PIDs; removed on down);
#   * processes it starts itself (killed by recorded PID / process group on down).
# The tenant key and database password are random per run, kept in 0600 files under the
# working dir, never printed.  The Hindsight configuration is the deployed template
# (olo/hindsight/config_option_b.env.template; olo/m3/hindsight/ before X1) plus the deployed
# overrides: LLM provider "none", ApiKeyTenantExtension, auto-consolidation off, LLM tracing on.  With --stub-llm the LLM provider is
# instead an OpenAI-compatible stub on ::1 (strict json_schema responses), so
# LLM-dependent mechanisms can run without any model key: not real-model behaviour.
set -euo pipefail

WORK=/var/tmp/olo-x1-probe
DB=olo_x1_probe
PG_PORT=5432
HS_PORT=${HS_PORT:-18931}
STUB_PORT=${STUB_PORT:-18932}
HS_VENV=${HS_VENV:-/root/olo_m3_hindsight_venv}
OLO_PY=${OLO_PY:-/root/olo_linux_venv/bin/python}
REPO=$(cd "$(dirname "$0")/../../.." && pwd)
# Olo code the probe imports (default: this checkout; set it to a snapshot of a commit to pin it).
OLO_PYTHONPATH=${OLO_PYTHONPATH:-$REPO}
TEMPLATE=${OLO_TEMPLATE:-}
if [[ -z "$TEMPLATE" ]]; then
  for t in "$OLO_PYTHONPATH/olo/hindsight/config_option_b.env.template" \
           "$OLO_PYTHONPATH/olo/m3/hindsight/config_option_b.env.template"; do
    [[ -f "$t" ]] && { TEMPLATE=$t; break; }
  done
fi

psql_admin() { su postgres -c "psql -v ON_ERROR_STOP=1 -q -At -p $PG_PORT $*"; }

wait_http() {  # url seconds
  local i
  for ((i = 0; i < $2; i++)); do
    if curl -s -o /dev/null --max-time 2 "$1"; then return 0; fi
    sleep 1
  done
  return 1
}

start_bg() {  # pidfile logfile cmd...  (own session, so down can kill its whole group)
  local pidfile=$1 log=$2; shift 2
  setsid nohup "$@" >"$log" 2>&1 </dev/null &
  echo $! >"$pidfile"
}

#: Mode C's model key: the file the owner names in OLO_MODEL_KEY_FILE (a bare key or a dotenv
#: with DEEPSEEK_API_KEY / HINDSIGHT_API_LLM_API_KEY), read into the server process's environment
#: only.  No default and no search: without it, Mode C does not start.
KEY_FILES=(${OLO_MODEL_KEY_FILE:-})

model_key() {  # prints nothing; sets MODEL_KEY from the first readable key file
  MODEL_KEY=""
  local f name value
  for f in "${KEY_FILES[@]}"; do
    [[ -r "$f" ]] || continue
    if grep -q '=' "$f"; then          # dotenv-style
      for name in DEEPSEEK_API_KEY HINDSIGHT_API_LLM_API_KEY; do
        value=$(sed -n "s/^[[:space:]]*\(export[[:space:]]\+\)\?$name=//p" "$f" | head -n 1 | tr -d '\r\n')
        value=${value#\"}; value=${value%\"}; value=${value#\'}; value=${value%\'}
        if [[ -n "$value" ]]; then MODEL_KEY=$value; return 0; fi
      done
    else                               # a bare key: strip whitespace, CR and LF
      value=$(tr -d '[:space:]' <"$f")
      if [[ -n "$value" ]]; then MODEL_KEY=$value; return 0; fi
    fi
    return 1                           # the first readable file decides
  done
  return 1
}

up() {
  local stub=0 real=0
  [[ "${1:-}" == "--stub-llm" ]] && stub=1
  [[ "${1:-}" == "--real-model" ]] && real=1
  if ((real)) && ! model_key; then
    echo "[stack] no readable model key in ${KEY_FILES[*]}: stopping" >&2; exit 1
  fi
  [[ -f "$TEMPLATE" ]] || { echo "[stack] deployed config template not found (set OLO_TEMPLATE)" >&2; exit 1; }
  if [[ -e "$WORK" ]]; then echo "[stack] $WORK exists: run down first" >&2; exit 1; fi
  if psql_admin "-c \"SELECT 1 FROM pg_database WHERE datname='$DB'\"" | grep -q 1; then
    echo "[stack] database $DB exists: run down first" >&2; exit 1
  fi
  mkdir -p "$WORK/home"; chmod 700 "$WORK"
  umask 077
  python3 -c 'import secrets; print(secrets.token_urlsafe(32))' >"$WORK/tenant.key"
  python3 -c 'import secrets; print(secrets.token_hex(24))' >"$WORK/db.pass"
  local pass; pass=$(cat "$WORK/db.pass")

  # Disposable role + database; extensions created by the superuser (not trusted ones).
  su postgres -c "psql -v ON_ERROR_STOP=1 -q -p $PG_PORT" <<SQL
CREATE ROLE $DB LOGIN PASSWORD '$pass';
CREATE DATABASE $DB OWNER $DB;
\c $DB
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS btree_gin;
SQL

  if ((stub)); then
    start_bg "$WORK/stub.pid" "$WORK/stub.log" "$OLO_PY" -I "$REPO/scripts/olo/x1/hindsight_stub_llm.py" --port "$STUB_PORT"
    wait_http "http://[::1]:$STUB_PORT/v1/models" 20 || { echo "[stack] stub did not start" >&2; exit 1; }
  fi

  # Deployed template, then the deployed overrides, then this probe's disposable endpoints.
  local line
  while IFS= read -r line; do
    line=${line%$'\r'}            # a CRLF checkout must not put \r into values
    line=${line//'${BUSINESS_ID}'/x1probe}; line=${line//'${PORT}'/$HS_PORT}
    local name=${line%%=*} value=${line#*=}
    # One pair of surrounding quotes is the .env's quoting, not the value (python-dotenv reads it so).
    if [[ $value == \'*\' || $value == \"*\" ]]; then value=${value:1:${#value}-2}; fi
    export "$name=$value"
  done < <(grep -E '^[A-Z][A-Z0-9_]*=' "$TEMPLATE")
  export HINDSIGHT_API_DATABASE_URL="postgresql://$DB:$pass@[::1]:$PG_PORT/$DB"
  export HINDSIGHT_API_HOST=::1 HINDSIGHT_API_PORT=$HS_PORT
  export HINDSIGHT_API_TENANT_EXTENSION=hindsight_api.extensions.builtin.tenant:ApiKeyTenantExtension
  HINDSIGHT_API_TENANT_API_KEY=$(cat "$WORK/tenant.key"); export HINDSIGHT_API_TENANT_API_KEY
  export HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION=false
  # olo/hindsight/setup.sh (C6) appends this to every deployed .env: the budget guard
  # (olo.hindsight.budget.UsageGuard) refuses to run without server-side LLM tracing.
  export HINDSIGHT_API_LLM_TRACE_ENABLED=true
  export HF_HOME=/var/cache/huggingface HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
  export HOME="$WORK/home"
  if ((stub)); then
    export HINDSIGHT_API_LLM_PROVIDER=openai HINDSIGHT_API_LLM_MODEL=stub-model
    export HINDSIGHT_API_LLM_BASE_URL="http://[::1]:$STUB_PORT/v1"
    export HINDSIGHT_API_LLM_API_KEY=loopback-stub-placeholder   # not a credential: the stub ignores it
    export HINDSIGHT_API_LLM_STRICT_SCHEMA=true                   # schemas arrive as JSON, not prose
    export HINDSIGHT_API_LLM_MAX_RETRIES=0
    echo "stub" >"$WORK/mode"
  elif ((real)); then
    # The template's model settings, exactly as setup.sh writes them for --provider deepseek.
    [[ $HINDSIGHT_API_LLM_PROVIDER == deepseek && $HINDSIGHT_API_LLM_MODEL == deepseek-flash ]] || {
      echo "[stack] template does not configure deepseek-flash" >&2; exit 1; }
    echo "real" >"$WORK/mode"
  else
    export HINDSIGHT_API_LLM_PROVIDER=none
    unset HINDSIGHT_API_LLM_MODEL HINDSIGHT_API_LLM_STRICT_SCHEMA HINDSIGHT_API_LLM_EXTRA_BODY
    echo "none" >"$WORK/mode"
  fi
  if ((real)); then
    # The key reaches the server's environment only: not an argument, not exported to this shell.
    HINDSIGHT_API_LLM_API_KEY=$MODEL_KEY start_bg "$WORK/server.pid" "$WORK/server.log" \
      "$HS_VENV/bin/hindsight-api" --host ::1 --port "$HS_PORT"
    MODEL_KEY=""
  else
    start_bg "$WORK/server.pid" "$WORK/server.log" "$HS_VENV/bin/hindsight-api" --host ::1 --port "$HS_PORT"
  fi
  if ! wait_http "http://[::1]:$HS_PORT/health" 180; then
    echo "[stack] Hindsight did not become healthy; last log lines:" >&2
    tail -n 40 "$WORK/server.log" | grep -v -i -E 'password|api_key|token' >&2 || true
    exit 1
  fi
  echo "[stack] up: mode=$(cat "$WORK/mode") hindsight=http://[::1]:$HS_PORT key=$WORK/tenant.key"
}

kill_group() {  # pidfile
  [[ -f "$1" ]] || return 0
  local pid; pid=$(cat "$1")
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do kill -0 "$pid" 2>/dev/null || break; sleep 0.5; done
    kill -KILL -- "-$pid" 2>/dev/null || true
  fi
  rm -f "$1"
}

down() {
  kill_group "$WORK/server.pid"
  kill_group "$WORK/stub.pid"
  su postgres -c "psql -q -At -p $PG_PORT" >/dev/null <<SQL || true
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB' AND pid <> pg_backend_pid();
DROP DATABASE IF EXISTS $DB;
DROP ROLE IF EXISTS $DB;
SQL
  rm -rf "$WORK"
  echo "[stack] down: server, stub, database, role and $WORK removed"
}

all() {
  local out=${1:?usage: all OUT.json}
  tmp=$(mktemp -d /var/tmp/olo-x1-results.XXXXXX)   # global: the EXIT trap runs after return
  trap 'down; rm -rf "$tmp"' EXIT
  for mode in none stub; do
    if [[ $mode == stub ]]; then up --stub-llm; else up; fi
    (cd "$REPO" && PYTHONPATH="$OLO_PYTHONPATH" "$OLO_PY" scripts/olo/x1/hindsight_probe.py \
        --base-url "http://[::1]:$HS_PORT" --key-file "$WORK/tenant.key" --bank-prefix "x1probe-$mode" \
        --stub-url "http://[::1]:$STUB_PORT" $([[ $mode == stub ]] && echo --stub-llm) \
        --json-out "$tmp/$mode.json")
    down
  done
  "$OLO_PY" - "$tmp/none.json" "$tmp/stub.json" "$out" "${TEMPLATE#$OLO_PYTHONPATH/}" "${OLO_CODE_LABEL:-this checkout}" <<'PY'
import json, sys
a, b, out = sys.argv[1:4]
merged = {"template": sys.argv[4], "olo_code": sys.argv[5],
          "A_deployed_config_llm_none": json.load(open(a)),
          "B_loopback_stub_model": json.load(open(b))}
json.dump(merged, open(out, "w"), indent=2, sort_keys=False)
PY
  echo "[stack] results written to $out"
}

after() {  # X1 "after" verification: per mode, the before-probe, then the live X1 checks
  local out=${1:?usage: after OUT.json}
  tmp=$(mktemp -d /var/tmp/olo-x1-results.XXXXXX)   # global: the EXIT trap runs after return
  trap 'down; rm -rf "$tmp"' EXIT
  for mode in none stub; do
    local stubflag=""
    [[ $mode == stub ]] && stubflag=--stub-llm
    up $stubflag
    (cd "$REPO" && PYTHONPATH="$OLO_PYTHONPATH" "$OLO_PY" scripts/olo/x1/hindsight_probe.py \
        --base-url "http://[::1]:$HS_PORT" --key-file "$WORK/tenant.key" --bank-prefix "x1rerun-$mode" \
        --stub-url "http://[::1]:$STUB_PORT" $stubflag --json-out "$tmp/before-$mode.json" >"$tmp/before-$mode.log")
    (cd "$REPO" && PYTHONPATH="$OLO_PYTHONPATH" "$OLO_PY" scripts/olo/x1/x1_live_after.py \
        --base-url "http://[::1]:$HS_PORT" --key-file "$WORK/tenant.key" --bank-prefix "x1after-$mode" \
        --work-dir "$WORK/after" $stubflag --json-out "$tmp/after-$mode.json")
    down
  done
  "$OLO_PY" - "$tmp" "$out" "${TEMPLATE#$OLO_PYTHONPATH/}" "${OLO_CODE_LABEL:-this checkout}" <<'PY'
import json, sys
tmp, out, template, code = sys.argv[1:5]
load = lambda n: json.load(open(f"{tmp}/{n}.json"))
merged = {"template": template, "olo_code": code,
          "A_deployed_config_llm_none": load("after-none"),
          "B_loopback_stub_model": load("after-stub"),
          "before_probe_rerun": {"A_deployed_config_llm_none": load("before-none"),
                                 "B_loopback_stub_model": load("before-stub")}}
json.dump(merged, open(out, "w"), indent=2)
PY
  echo "[stack] results written to $out"
}

key_absent() {  # FILE...: 0 when none of the files holds the model key (the key is never printed)
  model_key || return 0
  local f n=0
  for f in "$@"; do
    [[ -f $f ]] && n=$((n + $(grep -c -F -f <(printf '%s\n' "$MODEL_KEY") "$f" || true)))
  done
  MODEL_KEY=""
  ((n == 0))
}

real_run() {  # MODE OUT.json: the real-model verification (MODE real), or the same script on the stub
  local mode=${1:?usage: real MODE OUT.json} out=${2:?usage: real MODE OUT.json} flag=--stub-llm
  [[ $mode == real ]] && flag=--real-model
  trap down EXIT
  up "$flag"
  (cd "$REPO" && PYTHONPATH="$OLO_PYTHONPATH" "$OLO_PY" scripts/olo/x1/x1_real_model.py \
      --base-url "http://[::1]:$HS_PORT" --key-file "$WORK/tenant.key" --bank-prefix "x1$mode" \
      --work-dir "$WORK/real" --mode "$mode" --stop-at-usd "${OLO_STOP_AT_USD:-4.5}" \
      ${OLO_REAL_EXTRA_ARGS:-} \
      --json-out "$WORK/result.json")
  if [[ $mode == real ]]; then
    if key_absent "$WORK/result.json" "$WORK/server.log"; then
      echo "[stack] model key absent from the evidence and the server log"
    else
      echo "[stack] the model key appears in the evidence or the server log: evidence discarded" >&2
      exit 1
    fi
  fi
  cp "$WORK/result.json" "$out"
  echo "[stack] results written to $out"
}

verify_run() {  # MODE OUTDIR: the remediation verification (x1_remediation_verify.py), real or stub
  local mode=${1:?usage: verify MODE OUTDIR} out=${2:?usage: verify MODE OUTDIR} flag=--stub-llm
  [[ $mode == real ]] && flag=--real-model
  trap down EXIT
  up "$flag"
  # The deployment the remediation upgrades: the pre-remediation candidate's code, archived.
  mkdir -p "$WORK/legacy-olo"
  git -C "$REPO" archive "${OLO_LEGACY_COMMIT:-4112d85c8c}" | tar -x -C "$WORK/legacy-olo"
  local common=(--base-url "http://[::1]:$HS_PORT" --key-file "$WORK/tenant.key"
                --bank-prefix "x1v$mode" --work-dir "$WORK/verify" --mode "$mode"
                --stop-at-usd "${OLO_STOP_AT_USD:-3.0}")
  (cd "$REPO" && PYTHONPATH="$WORK/legacy-olo" "$OLO_PY" scripts/olo/x1/x1_remediation_verify.py \
      legacy "${common[@]}" --legacy-scripts "$WORK/legacy-olo/scripts/olo/x1" \
      --json-out "$WORK/legacy.json") 2>&1 | tee "$WORK/legacy.log"
  (cd "$REPO" && PYTHONPATH="$OLO_PYTHONPATH" "$OLO_PY" scripts/olo/x1/x1_remediation_verify.py \
      verify "${common[@]}" --legacy-json "$WORK/legacy.json" \
      --json-out "$WORK/verify.json") 2>&1 | tee "$WORK/verify.log"
  if [[ $mode == real ]]; then
    if key_absent "$WORK/legacy.json" "$WORK/verify.json" "$WORK/legacy.log" "$WORK/verify.log" \
        "$WORK/server.log"; then
      echo "[stack] model key absent from the evidence and the server log"
    else
      echo "[stack] the model key appears in the evidence or the server log: evidence discarded" >&2
      exit 1
    fi
  fi
  mkdir -p "$out"
  cp "$WORK/legacy.json" "$WORK/verify.json" "$WORK/legacy.log" "$WORK/verify.log" "$out/"
  echo "[stack] results written to $out"
}

case "${1:-}" in
  up) shift; up "$@" ;;
  real) shift; real_run "$@" ;;
  verify) shift; verify_run "$@" ;;
  down) down ;;
  all) shift; all "$@" ;;
  after) shift; after "$@" ;;
  *) echo "usage: $0 up [--stub-llm|--real-model] | down | all OUT.json | after OUT.json | real real|stub OUT.json | verify real|stub OUTDIR" >&2; exit 2 ;;
esac
