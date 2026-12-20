#!/usr/bin/env bash
# Deploy one isolated, least-privilege sing-box@<instance>.service unit on a Linux node.
# Run as root on the target server, piping the rendered JSON config on stdin:
#   sudo bash deploy-node-unit.sh <instance_name> [--bind-priv-port] [--acme] < config.json
#
# Examples:
#   sudo bash deploy-node-unit.sh vault --bind-priv-port < la-vault.json
#   sudo bash deploy-node-unit.sh vault-hy2 --acme < la-vault-hy2.json
#   sudo bash deploy-node-unit.sh daily < la-daily.json
#   sudo bash deploy-node-unit.sh reality --bind-priv-port < sg-reality.json
#   sudo bash deploy-node-unit.sh hy2 --acme < sg-hy2.json
#   sudo bash deploy-node-unit.sh residential < zoro-residential.json
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <instance_name> [--bind-priv-port] [--acme] < config.json" >&2
  exit 1
fi

INSTANCE="$1"
shift

BIND_PRIV=0
USE_ACME=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --bind-priv-port) BIND_PRIV=1 ;;
    --acme) USE_ACME=1 ;;
    *) echo "Unknown flag: $1" >&2; exit 1 ;;
  esac
  shift
done

SB_USER="sb-${INSTANCE}"
CFG_PATH="/etc/sing-box/${INSTANCE}.json"
STATE_DIR="/var/lib/sing-box-${INSTANCE}"
DROPIN_DIR="/etc/systemd/system/sing-box@${INSTANCE}.service.d"

if ! id -u "$SB_USER" >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin "$SB_USER"
fi

install -d -m 0755 /etc/sing-box
install -d -m 0700 -o "$SB_USER" -g "$SB_USER" "$STATE_DIR"
install -d -m 0755 "$DROPIN_DIR"

TMP_CFG="$(mktemp)"
trap 'rm -f "$TMP_CFG"' EXIT
cat > "$TMP_CFG"
sing-box check -c "$TMP_CFG"
install -m 0600 -o "$SB_USER" -g "$SB_USER" "$TMP_CFG" "$CFG_PATH"

CAPS_BLOCK=""
if [[ "$BIND_PRIV" -eq 1 ]]; then
  CAPS_BLOCK=$'CapabilityBoundingSet=\nCapabilityBoundingSet=CAP_NET_BIND_SERVICE\nAmbientCapabilities=\nAmbientCapabilities=CAP_NET_BIND_SERVICE'
else
  CAPS_BLOCK=$'CapabilityBoundingSet=\nAmbientCapabilities='
fi

ACME_ENV=""
if [[ "$USE_ACME" -eq 1 ]]; then
  ACME_ENV="Environment=HOME=${STATE_DIR}"
fi

cat <<EOF > "${DROPIN_DIR}/hardening.conf"
[Service]
User=${SB_USER}
Group=${SB_USER}
ExecStart=
ExecStart=/usr/bin/sing-box -D ${STATE_DIR} -c ${CFG_PATH} run
${CAPS_BLOCK}
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
ReadWritePaths=${STATE_DIR}
${ACME_ENV}
StateDirectoryMode=0700
EOF

systemctl daemon-reload
systemctl enable --now "sing-box@${INSTANCE}.service"
systemctl restart "sing-box@${INSTANCE}.service"
sleep 1
systemctl is-active "sing-box@${INSTANCE}.service"
