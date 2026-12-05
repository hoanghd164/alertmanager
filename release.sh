#!/usr/bin/env bash
# Build a CLEAN copy of the project to deploy on a server (nothing is deleted in the source tree).
#
#   ./release.sh /tmp/alertmanager-release            -> copy into a folder
#   ./release.sh /tmp/alertmanager-release.tar.gz     -> or a tarball
#   WITH_DEMO=1 ./release.sh ...                      -> also ship config/demo (has no use on prod)
#
# Left OUT on purpose:
#   db/ log/                     runtime data of this machine (state, events, logs, web session key)
#   __pycache__ *.pyc            caches
#   config/projects.yml          the registry of THIS machine: copying it would enable demo/test on prod.
#                                deploy.sh creates it and enables only the project you name.
#   config/*/.backup  .trash     local edit history / deleted projects
#   config/demo                  laptop playground (contains whatever tokens you put there)
#   .git  .DS_Store  *.tmp  *.bak
#
# Kept: code, web/, docs/, README*, demo/ + config/test (the web "Test lab" needs them), config/<prod project>/.
set -euo pipefail
cd "$(dirname "$0")"

DEST="${1:-}"
[ -n "$DEST" ] || { sed -n 2,5p "$0"; exit 1; }

EXCLUDES=(
  --exclude='/db/' --exclude='/log/'
  --exclude='__pycache__/' --exclude='*.pyc'
  --exclude='/config/projects.yml'
  --exclude='/config/*/.backup/' --exclude='/config/.trash/'
  --exclude='.git/' --exclude='.DS_Store' --exclude='*.tmp' --exclude='*.bak' --exclude='.web_secret'
  --exclude='/release.sh' --exclude='/dist/' --exclude='/packaging/wheels-*/'
)
[ "${WITH_DEMO:-0}" = "1" ] || EXCLUDES+=(--exclude='/config/demo/')

if [[ "$DEST" == *.tar.gz ]]; then
  STAGE="$(mktemp -d)"
  rsync -a "${EXCLUDES[@]}" ./ "$STAGE/alertmanager/"
  tar -C "$STAGE" -czf "$DEST" alertmanager
  SRC="$STAGE/alertmanager"
else
  mkdir -p "$DEST"
  rsync -a --delete "${EXCLUDES[@]}" ./ "$DEST/"
  SRC="$DEST"
fi

echo "release built: $DEST"
echo "files: $(find "$SRC" -type f | wc -l)   size: $(du -sh "$SRC" | cut -f1)"
echo
echo "projects shipped:"
for d in "$SRC"/config/*/; do [ -f "$d/main.yml" ] && echo "  - $(basename "$d")"; done
echo
echo "secrets inside (bot tokens / passwords) - check they are the PRODUCTION ones:"
grep -rEl "[0-9]{8,}:[A-Za-z0-9_-]{30,}|(password|passwd): +[^'\" ]" "$SRC/config" 2>/dev/null | sed "s|$SRC/|  - |" || true
echo
echo "on the server:  cd <folder> && ./deploy.sh install <project>"
