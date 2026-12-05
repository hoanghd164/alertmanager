#!/usr/bin/env bash
# Run the alm benchmark on the shared lab server (OPENSTACK-NODE-001) WITHOUT disturbing anything else.
#
#   Mac:     bench/lab.sh [run_bench.py args...]        # rsync the project, then run there over ssh
#   Server:  LAB_ON_SERVER=1 bash /opt/alm-test/src/bench/lab.sh [args...]   (what the Mac side invokes)
#
# Env (Mac side):  SSH_HOST=root@10.10.99.248  SSH_PORT=1324  SSH_KEY=~/Dropbox/sshconfig/sshkey/id_rsa_lab
# Env (server):    CPUS=8 (cpu limit)  MEM=4g (memory limit)  PORT_LO=19100 PORT_HI=19999
#
# Safety rules honoured here: only /opt/alm-test/ is touched; containers are named alm-test-*; the port range is checked
# free before starting; everything started here is stopped by the EXIT trap; no other process/container is touched.
set -u

BASE=/opt/alm-test
SRC=$BASE/src
VENV=$BASE/venv
RESULTS=$BASE/results
CPUS=${CPUS:-8}
MEM=${MEM:-4g}
PORT_LO=${PORT_LO:-19100}
PORT_HI=${PORT_HI:-19999}

# ------------------------------------------------------------------ Mac side
if [ "${LAB_ON_SERVER:-0}" != "1" ]; then
  HERE="$(cd "$(dirname "$0")/.." && pwd)"
  SSH_HOST=${SSH_HOST:-root@10.10.99.248}
  SSH_PORT=${SSH_PORT:-1324}
  SSH_KEY=${SSH_KEY:-$HOME/Dropbox/sshconfig/sshkey/id_rsa_lab}
  KH=${SSH_KNOWN_HOSTS:-${TMPDIR:-/tmp}/alm-lab-known_hosts}      # never touches the user's ~/.ssh/known_hosts
  SSH=(ssh -p "$SSH_PORT" -i "$SSH_KEY" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$KH" "$SSH_HOST")
  "${SSH[@]}" "mkdir -p $SRC $RESULTS" || exit 1
  export COPYFILE_DISABLE=1
  # --delete is limited to the fixed destination $SRC (never anything outside /opt/alm-test/src)
  rsync -a --delete \
    -e "ssh -p $SSH_PORT -i $SSH_KEY -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=$KH" \
    --exclude 'db/' --exclude 'log/' --exclude '.snapshots/' --exclude '__pycache__/' --exclude 'web-mockup/' \
    --exclude 'packaging/wheels-amd64' --exclude 'dist/' --exclude '.git/' --exclude '._*' --exclude '.DS_Store' \
    --exclude 'bench/results-lab/' \
    "$HERE/" "$SSH_HOST:$SRC/" || exit 1
  QARGS=""
  for a in "$@"; do QARGS="$QARGS $(printf '%q' "$a")"; done
  "${SSH[@]}" "LAB_ON_SERVER=1 CPUS=${CPUS} MEM=${MEM} bash $SRC/bench/lab.sh $QARGS"
  rc=$?
  mkdir -p "$HERE/bench/results-lab"
  rsync -a -e "ssh -p $SSH_PORT -i $SSH_KEY -o UserKnownHostsFile=$KH" "$SSH_HOST:$RESULTS/" "$HERE/bench/results-lab/" >/dev/null 2>&1 || true
  exit $rc
fi

# ------------------------------------------------------------------ Server side
NAME="alm-test-bench-$$"
CHILD_PID=""
cleanup() {
  trap - EXIT INT TERM
  if [ -n "$CHILD_PID" ] && kill -0 "$CHILD_PID" 2>/dev/null; then
    kill -TERM -- "-$CHILD_PID" 2>/dev/null || kill -TERM "$CHILD_PID" 2>/dev/null
    sleep 1
    kill -KILL -- "-$CHILD_PID" 2>/dev/null || true
  fi
  # only our own container (name alm-test-bench-<pid>)
  if command -v docker >/dev/null 2>&1; then docker stop -t 3 "$NAME" >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT INT TERM

[ -d "$SRC/bench" ] || { echo "missing $SRC/bench (rsync first)"; exit 1; }
mkdir -p "$RESULTS"
cd "$SRC" || exit 1

# need groups*replicas+1 consecutive free ports; parse --groups/--replicas from the args when given.
GROUPS_N=10
REPL=3
prev=""
for a in "$@"; do
  case "$prev" in
    --groups) GROUPS_N=$a ;;
    --replicas) REPL=$a ;;
  esac
  prev=$a
done
NEED=$((GROUPS_N * REPL + 1))
free_range() {  # prints a base port whose NEED ports are all free (checked via ss), or nothing
  local used base ok i
  used=$(ss -Hltn 2>/dev/null | awk '{n=split($4,a,":"); print a[n]}' | sort -un)
  for base in $(seq "$PORT_LO" 97 $((PORT_HI - NEED))); do
    ok=1
    for i in $(seq 0 $((NEED - 1))); do
      if echo "$used" | grep -qx "$((base + i))"; then ok=0; break; fi
    done
    if [ "$ok" = 1 ]; then echo "$base"; return; fi
  done
}
BASE_PORT=$(free_range)
[ -n "$BASE_PORT" ] || { echo "no free port range of $NEED in $PORT_LO-$PORT_HI"; exit 1; }
echo "lab: using ports $BASE_PORT..$((BASE_PORT + NEED - 1)); load: $(cut -d' ' -f1-3 /proc/loadavg); cpus=$CPUS mem=$MEM"

TS=$(date +%Y%m%d-%H%M%S)
OUT="$RESULTS/bench-$TS.json"
BENCH_ARGS=(--base-port "$BASE_PORT" --json-out "$OUT" "$@")
# --sweep picks its own free ports per run; keep the explicit base port only for single runs
case " $* " in
  *" --sweep"*) BENCH_ARGS=(--json-out "$OUT" "$@") ;;
esac

# prefer a container only if a local python 3.10 image already exists (never pull)
IMG=""
if command -v docker >/dev/null 2>&1; then
  IMG=$(docker images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '^python:3\.10' | head -n1)
fi
SITE=$VENV/lib/python3.10/site-packages
if [ -n "$IMG" ] && docker run --rm --network host -v "$BASE:$BASE" -e PYTHONPATH="$SITE" "$IMG" python -c 'import requests, yaml, ruamel.yaml' >/dev/null 2>&1; then
  echo "lab: running in container $NAME from image $IMG"
  docker run --rm --cpus="$CPUS" --memory="$MEM" --name "$NAME" --network host -v "$BASE:$BASE" -w "$SRC" \
    -e PYTHONPATH="$SITE" -e PYTHONDONTWRITEBYTECODE=1 "$IMG" python bench/run_bench.py "${BENCH_ARGS[@]}" &
  CHILD_PID=$!
else
  echo "lab: no usable local python 3.10 image; running with $VENV under nice, CPU limit $CPUS"
  PY=$VENV/bin/python
  LIM=()
  if command -v systemd-run >/dev/null 2>&1 && systemd-run --scope --quiet -p CPUQuota=100% true >/dev/null 2>&1; then
    LIM=(systemd-run --scope --quiet -p "CPUQuota=$((CPUS * 100))%" -p "MemoryMax=$(echo "$MEM" | tr a-z A-Z)")
  fi                                   # no CPU pinning (other workloads use unknown cores); `nice` keeps us polite
  PYTHONDONTWRITEBYTECODE=1 setsid nice -n 10 "${LIM[@]}" "$PY" bench/run_bench.py "${BENCH_ARGS[@]}" &
  CHILD_PID=$!
fi
wait "$CHILD_PID"
rc=$?
CHILD_PID=""
echo "lab: result file $OUT (rc=$rc)"
exit $rc
