#!/usr/bin/env bash
# Installe ou met à jour veille-mcp sur une Debian (conteneur LXC), depuis les sources copiées dans /opt/veille-mcp.
set -euo pipefail
APP=/opt/veille-mcp
apt-get update -qq && apt-get install -y -qq python3-venv >/dev/null
id veille >/dev/null 2>&1 || useradd --system --home-dir "$APP" --shell /usr/sbin/nologin veille
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q --upgrade pip
"$APP/.venv/bin/pip" install -q "$APP"
[ -f /etc/veille-mcp.env ] || install -m 0640 -g veille "$APP/deploy/veille-mcp.env.example" /etc/veille-mcp.env
install -m 0644 "$APP/deploy/veille-mcp.service" /etc/systemd/system/veille-mcp.service
systemctl daemon-reload
systemctl enable --now veille-mcp
systemctl restart veille-mcp
