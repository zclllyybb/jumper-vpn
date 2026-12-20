#!/usr/bin/env bash
# Check status of all 6 isolated sing-box services and memory headroom across all 3 Jumper nodes.
# Exits non-zero if ANY service is inactive or unreachable.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="${JUMPER_HOME:-$(pwd)}"
# shellcheck disable=SC1091
source "$ROOT/.secrets.env"

LA_ZONE="${GCP_LA_ZONE:-us-west2-a}"
SG_ZONE="${GCP_SG_ZONE:-asia-southeast1-b}"
FAILED=0

echo "=== 1. GCP LA ($GCP_LA_IP) ==="
if ! gcloud compute ssh jumper-la --zone="$LA_ZONE" --tunnel-through-iap \
  --project="$GCP_PROJECT" --account="$GCP_ACCOUNT" \
  --command="sudo bash -c 'rc=0; for s in vault vault-hy2 daily; do st=\$(systemctl is-active sing-box@\$s || true); echo \"sing-box@\$s: \$st\"; [[ \"\$st\" == active ]] || rc=1; done; free -m | head -n 2; exit \$rc'"; then
  FAILED=1
fi

echo "=== 2. GCP SG ($GCP_SG_IP) ==="
if ! gcloud compute ssh jumper-sg --zone="$SG_ZONE" --tunnel-through-iap \
  --project="$GCP_PROJECT" --account="$GCP_ACCOUNT" \
  --command="sudo bash -c 'rc=0; for s in reality hy2; do st=\$(systemctl is-active sing-box@\$s || true); echo \"sing-box@\$s: \$st\"; [[ \"\$st\" == active ]] || rc=1; done; free -m | head -n 2; exit \$rc'"; then
  FAILED=1
fi

echo "=== 3. ZoroCloud LA Dual-ISP ($ZORO_IP via local-key IAP ProxyJump) ==="
if ! JUMPER_HOME="$ROOT" "$SCRIPT_DIR/ssh-zoro.sh" \
  "bash -c 'rc=0; st=\$(systemctl is-active sing-box@residential || true); echo \"sing-box@residential: \$st\"; [[ \"\$st\" == active ]] || rc=1; free -m | head -n 2; ufw status | head -n 8; exit \$rc'"; then
  FAILED=1
fi

if [[ "$FAILED" -ne 0 ]]; then
  echo "HEALTHCHECK FAILED: one or more services are not active!" >&2
  exit 1
fi
echo "HEALTHCHECK PASSED: all 6 sing-box instances active."
