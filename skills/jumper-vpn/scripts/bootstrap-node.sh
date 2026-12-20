#!/usr/bin/env bash
# Initialize a Jumper node (Ubuntu 24.04 / Debian 12):
# - Installs official SagerNet sing-box, vnStat, ufw, jq
# - Applies trans-Pacific high-BDP sysctl tuning (BBR + fq + 32MB buffers + PMTU)
# - Disables default monolithic sing-box.service (we use isolated sing-box@<instance>.service units)
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

apt-get update -y
apt-get install -y --no-install-recommends curl ca-certificates gnupg ufw jq vnstat

install -d -m 0755 /etc/apt/keyrings
curl -fsSL https://sing-box.app/gpg.key -o /etc/apt/keyrings/sagernet.asc
chmod a+r /etc/apt/keyrings/sagernet.asc
cat <<'EOF' > /etc/apt/sources.list.d/sagernet.sources
Types: deb
URIs: https://deb.sagernet.org/
Suites: *
Components: *
Enabled: yes
Signed-By: /etc/apt/keyrings/sagernet.asc
EOF

apt-get update -y
apt-get install -y sing-box

systemctl disable --now sing-box.service 2>/dev/null || true
systemctl enable --now vnstat 2>/dev/null || true

cat <<'EOF' > /etc/sysctl.d/99-jumper.conf
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = bbr
net.core.rmem_max = 33554432
net.core.wmem_max = 33554432
net.ipv4.tcp_rmem = 4096 87380 33554432
net.ipv4.tcp_wmem = 4096 65536 33554432
net.ipv4.tcp_mtu_probing = 1
net.ipv4.tcp_fastopen = 3
net.ipv4.tcp_slow_start_after_idle = 0
EOF
sysctl --system >/dev/null

mkdir -p /etc/sing-box /var/lib/sing-box
chmod 750 /etc/sing-box /var/lib/sing-box

sing-box version
echo "BBR=$(sysctl -n net.ipv4.tcp_congestion_control) QDISC=$(sysctl -n net.core.default_qdisc)"
