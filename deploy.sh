#!/usr/bin/env bash
# Install / update the alertmanager on a Linux server (Debian/Ubuntu). Run as root.
#   ./deploy.sh install [vng]    -> venv, requirements, config/projects.yml (enables the given
#                                   project), two systemd units (supervisor + web), start
#   ./deploy.sh update           -> git pull (if a git checkout), pip install, restart both units
# Projects are enabled/disabled afterwards from the web console (Projects tab) - no restart.
set -euo pipefail
PROJECT="${2:-}"
APP=/etc/alertmanager
SRC=$APP/source
VENV=$APP/venv
WEB_HOST="${WEB_HOST:-127.0.0.1}"     # keep 127.0.0.1 and put Nginx (HTTPS) in front
WEB_PORT="${WEB_PORT:-8080}"

install_units() {
  cat > /etc/systemd/system/alertmanager.service <<UNIT
[Unit]
Description=Prometheus Telegram Alertmanager (supervisor: one engine per enabled project)
After=network-online.target

[Service]
WorkingDirectory=$SRC
ExecStart=$VENV/bin/python $SRC/run.py
Restart=always
RestartSec=5
KillMode=mixed
TimeoutStopSec=30
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
UNIT
  cat > /etc/systemd/system/alertmanager-web.service <<UNIT
[Unit]
Description=Alertmanager web console
After=network-online.target

[Service]
WorkingDirectory=$SRC
ExecStart=$VENV/bin/python $SRC/web.py --host $WEB_HOST --port $WEB_PORT
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
}

case "${1:-}" in
  install)
    apt-get install -y python3-venv python3-pip git >/dev/null
    mkdir -p "$APP"
    if [ ! -e "$SRC" ]; then
      ln -s "$(cd "$(dirname "$0")" && pwd)" "$SRC"
    fi
    [ -x "$VENV/bin/python" ] || python3 -m venv "$VENV"
    "$VENV/bin/pip" -q install -r "$SRC/requirements.txt"
    mkdir -p "$SRC/log" "$SRC/db"
    "$VENV/bin/python" "$SRC/projects.py" init $PROJECT >/dev/null
    for d in $("$VENV/bin/python" -c "import sys; sys.path.insert(0,'$SRC'); import projects; print(' '.join(projects.enabled()))"); do
      "$VENV/bin/python" "$SRC/rulefmt.py" "$SRC/config/$d"
    done
    install_units
    systemctl enable --now alertmanager.service alertmanager-web.service
    echo "engine: journalctl -u alertmanager -f    web: http://$WEB_HOST:$WEB_PORT/"
    ;;
  update)
    if [ -d "$SRC/.git" ]; then git -C "$SRC" pull --ff-only; fi
    "$VENV/bin/pip" -q install -r "$SRC/requirements.txt"
    for d in $("$VENV/bin/python" -c "import sys; sys.path.insert(0,'$SRC'); import projects; print(' '.join(projects.enabled()))"); do
      "$VENV/bin/python" "$SRC/rulefmt.py" "$SRC/config/$d"
    done
    install_units
    systemctl restart alertmanager.service alertmanager-web.service
    systemctl --no-pager status alertmanager.service alertmanager-web.service | head -20
    ;;
  *) sed -n 2,5p "$0"; exit 1 ;;
esac
