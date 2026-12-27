#!/usr/bin/env bash
# Install cicd on this host: user, tree, env file, systemd unit.
# Run from the repo root as root, after `task install && task build`. It does NOT touch
# Postgres or the proxy — do those first/last per docs/deploy.md.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP=/opt/cicd/app
ENVFILE=/etc/cicd/cicd.env

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }

if ! id cicd >/dev/null 2>&1; then
  useradd --system --create-home --home-dir /opt/cicd --shell /usr/sbin/nologin cicd
fi

install -d -o cicd -g cicd -m 0755 /opt/cicd
if [ "$SRC" != "$APP" ]; then
  install -d -o cicd -g cicd "$APP"
  git -C "$SRC" archive --format=tar HEAD | tar -x -C "$APP"
  # The build products live outside git; they are what the backend serves.
  install -d "$APP/frontend/dist"
  cp -a "$SRC/frontend/dist/." "$APP/frontend/dist/"
fi

install -d -m 0750 -o root -g cicd /etc/cicd
if [ ! -f "$ENVFILE" ]; then
  install -m 0640 -o root -g cicd "$APP/.env.example" "$ENVFILE"
  echo "wrote $ENVFILE from .env.example — edit it before starting (API docs are fine to keep, but DEMO mode is on)"
fi

install -m 0644 "$APP/deploy/cicd.service" /etc/systemd/system/cicd.service
systemctl daemon-reload
systemctl enable cicd

echo
echo "installed. next: edit $ENVFILE, then"
echo "  systemctl start cicd && curl -fsS http://127.0.0.1:8000/api/healthz"
echo "and put deploy/nginx.conf + deploy/oauth2-proxy.cfg in front (docs/auth.md)."
