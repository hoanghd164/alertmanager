#!/usr/bin/env bash
# Live demo on a Mac: mock Prometheus (localhost:9090) + the real run.py loop.
#   ./demo/run_demo.sh          -> live demo (Ctrl+C to stop)
#   ./demo/run_demo.sh test     -> run the automated rule tests only
#   ./demo/run_demo.sh web      -> mock + run.py + web UI on http://127.0.0.1:8080
#   HOST=0.0.0.0 ./demo/run_demo.sh web   -> reachable from other devices on the LAN
#   ./demo/run_demo.sh stop     -> kill leftovers of a previous run
#   SCENARIO=off ./demo/run_demo.sh web   -> mock starts EMPTY (no scripted alerts on start);
#                                          feed values with the Test lab or curl .../admin/set
#   SCENARIO=path/to/file.yml ./demo/run_demo.sh web   -> your own scenario
set -euo pipefail
cd "$(dirname "$0")/.."

VENV="${VENV:-$HOME/.venvs/alertmanager-demo}"
PYTHON="$VENV/bin/python"
DEPS="pyyaml requests pymongo flask ruamel.yaml"

stop_leftovers() {
  # processes started by an earlier run of this script (mock, run.py, web.py of project demo)
  # Stops every way this project can have been started: run_demo.sh, a supervisor started by hand
  # (`python run.py`), engines it spawned (`run.py --project X`) and the web (`web.py ...`).
  # The supervisor goes first so it cannot restart the engines we are about to kill.
  pkill -TERM -f "[Pp]ython[0-9.]* (\./|/[^ ]*/)?run\.py($| )" 2>/dev/null || true
  sleep 1
  pkill -f "[r]un\.py --project" 2>/dev/null || true
  pkill -f "[w]eb\.py( |$)" 2>/dev/null || true
  pkill -f "demo/mock_prometheus.py" 2>/dev/null || true
}

if [ "${1:-}" = "stop" ]; then
  stop_leftovers; echo "stopped"; exit 0
fi

# (Re)install when the venv is missing OR incomplete (e.g. an interrupted first install)
if ! "$PYTHON" -c "import yaml, requests, pymongo, flask, ruamel.yaml" >/dev/null 2>&1; then
  echo "preparing virtualenv in $VENV (first run takes a minute, do not press Ctrl+C)..."
  rm -rf "$VENV"
  PY=$(command -v python3.12 || command -v python3)
  "$PY" -m venv "$VENV"
  "$VENV/bin/pip" -q install $DEPS
fi

if [ "${1:-}" = "test" ]; then
  shift
  exec "$PYTHON" demo/test_rules.py "$@"
fi

stop_leftovers
sleep 1
if lsof -iTCP:9090 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "port 9090 is used by another program:"; lsof -iTCP:9090 -sTCP:LISTEN; exit 1
fi

mkdir -p log db
PIDS=""
cleanup() { kill $PIDS 2>/dev/null || true; }
trap cleanup EXIT INT TERM

SCEN="${SCENARIO:-demo/scenario.yml}"
if [ "$SCEN" = "off" ]; then
  "$PYTHON" demo/mock_prometheus.py --port 9090 --quiet &
  echo "mock Prometheus started EMPTY (SCENARIO=off): no scripted alerts"
else
  "$PYTHON" demo/mock_prometheus.py --port 9090 --scenario "$SCEN" --quiet &
  echo "mock Prometheus plays $SCEN once from the start (alerts + resolves within ~2 minutes)"
fi
PIDS="$!"
sleep 1
echo "mock Prometheus  ->  try: curl -s 'localhost:9090/api/v1/query?query=service_status'"
echo "send_msg=false: nothing is sent to Telegram"

if [ "${1:-}" = "web" ]; then
  # run.py writes rotated log/info.log + log/error.log itself (default.logging in main.yml).
  # Its console output (start-up messages, plus every log line while logging.console is true)
  # goes to a small file that is reset on every start.
  "$PYTHON" run.py --project demo > log/demo.console.log 2>&1 &
  PIDS="$PIDS $!"
  echo "run.py (logs: log/info.log + log/error.log, rotated; console: log/demo.console.log, reset each start)"
  echo "web UI: http://$(ipconfig getifaddr en0 2>/dev/null || echo 127.0.0.1):${PORT:-8080}/  (bound to ${HOST:-127.0.0.1})"
  "$PYTHON" web.py --project demo --host "${HOST:-127.0.0.1}" --port "${PORT:-8080}"
else
  "$PYTHON" run.py --project demo
fi
