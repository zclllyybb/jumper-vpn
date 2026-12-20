#!/usr/bin/env bash
# Connect to ZoroCloud LA Dual-ISP VPS using an operator-local-only Ed25519 key via
# GCP IAP + jumper-la ProxyCommand. Zero private keys are stored on jumper-la.
set -euo pipefail

ROOT="${JUMPER_HOME:-$(pwd)}"
# shellcheck disable=SC1091
source "$ROOT/.secrets.env"

LA_ZONE="${GCP_LA_ZONE:-us-west2-a}"
KEY_PATH="${ZORO_OPS_KEY:-$ROOT/secrets/id_ed25519_zoro_ops}"

exec ssh \
  -i "$KEY_PATH" \
  -o IdentitiesOnly=yes \
  -o BatchMode=yes \
  -o StrictHostKeyChecking=accept-new \
  -o ProxyCommand="gcloud compute ssh jumper-la --zone=$LA_ZONE --tunnel-through-iap --project=$GCP_PROJECT --account=$GCP_ACCOUNT -- -W %h:%p" \
  -p "$ZORO_SSH_PORT" \
  "root@$ZORO_IP" \
  "$@"
