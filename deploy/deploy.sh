#!/usr/bin/env bash
# Déploie veille-mcp dans le CT 113 depuis le PC. Rejouable.
# Jetons relus sans les afficher : analyse Claude dans le CT 130 (/etc/claude-ops/veille.env, créé par
# ~/Projects/claude-ops/deploy.sh) et bot Telegram « Ma maison » dans le CT 120 (/etc/disk-dashboard.env).
set -euo pipefail
PVE=${PVE:-proxmox}
CTID=${CTID:-113}
cd "$(dirname "$0")/.."
tar --exclude=.venv --exclude=.git --exclude=__pycache__ -czf - . | ssh "$PVE" "cat > /tmp/veille-mcp.tgz"
ssh "$PVE" CTID="$CTID" bash -s <<'REMOTE'
set -euo pipefail
pct push "$CTID" /tmp/veille-mcp.tgz /tmp/veille-mcp.tgz && rm /tmp/veille-mcp.tgz
pct exec "$CTID" -- bash -c 'mkdir -p /opt/veille-mcp && tar -xzf /tmp/veille-mcp.tgz -C /opt/veille-mcp && rm /tmp/veille-mcp.tgz && /opt/veille-mcp/deploy/install.sh'
get() { pct exec "$1" -- sed -n "s/^$2=//p" "$3" 2>/dev/null || true; }
set_env() {  # remplace ou ajoute une variable dans /etc/veille-mcp.env, valeur passée par stdin (jamais en argument)
  pct exec "$CTID" -- python3 -c '
import sys, re
k, v = sys.argv[1], sys.stdin.read().strip()
p = "/etc/veille-mcp.env"; s = open(p).read()
s = re.sub(rf"(?m)^#?\s*{k}=.*$", lambda m: f"{k}={v}", s) if re.search(rf"(?m)^#?\s*{k}=", s) else s.rstrip("\n") + f"\n{k}={v}\n"
open(p, "w").write(s)' "$1"
}
for kv in "VEILLE_DATA=/var/lib/veille-mcp" "VEILLE_TZ=Europe/Paris" "CLAUDE_VEILLE_URL=http://192.168.1.230:8792" \
          "VEILLE_ALLOWED_HOSTS=192.168.1.213:8000,veille-mcp:8000,veille.kaeli.cz"; do
  printf '%s' "${kv#*=}" | set_env "${kv%%=*}"
done
get 130 VEILLE_TOKEN /etc/claude-ops/veille.env | set_env CLAUDE_VEILLE_TOKEN
get 120 TELEGRAM_TOKEN /etc/disk-dashboard.env | set_env TELEGRAM_TOKEN
get 120 TELEGRAM_CHAT_ID /etc/disk-dashboard.env | set_env TELEGRAM_CHAT_ID
pct exec "$CTID" -- systemctl restart veille-mcp
sleep 3
pct exec "$CTID" -- systemctl is-active veille-mcp
REMOTE
