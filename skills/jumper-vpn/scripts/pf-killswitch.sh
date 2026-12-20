#!/usr/bin/env bash
# Jumper — macOS Fail-Closed PF Kill-Switch Manager
# Usage:
#   ./pf-killswitch.sh test                   # Non-root syntax dry-run incl. /etc/pf.conf hook order (safe anytime)
#   sudo ./pf-killswitch.sh enable            # Install anchor BEFORE com.apple/*, flush stale states & verify armed
#   sudo ./pf-killswitch.sh disable           # Persist disabled state, flush ONLY Jumper anchor & release PF token
#   sudo ./pf-killswitch.sh install-boot      # Install root LaunchDaemon so PF arms automatically before login
#   sudo ./pf-killswitch.sh uninstall-boot    # Remove LaunchDaemon, /etc/pf.conf hook, and anchor files
#   sudo ./pf-killswitch.sh status            # Verify active PF status, anchor position, rules, tables & token
#   sudo ./pf-killswitch.sh boot              # Internal entrypoint invoked by LaunchDaemon at boot
set -euo pipefail

ROOT="${JUMPER_HOME:-$(pwd)}"
ANCHOR_NAME="com.jumper.killswitch"
ANCHOR_LIVE="/etc/pf.anchors/${ANCHOR_NAME}"
ANCHOR_RULES="/etc/pf.anchors/jumper/${ANCHOR_NAME}.rules"
TABLE_DST_DIR="/etc/pf.anchors/jumper"
PF_CONF="/etc/pf.conf"
PF_BACKUP="/etc/pf.conf.jumper.bak"
TOKEN_FILE="/var/run/jumper-pf.token"
LOCK_DIR="/var/run/jumper-pf.lock"
DAEMON_LABEL="com.jumper.pf-killswitch"
DAEMON_PLIST="/Library/LaunchDaemons/${DAEMON_LABEL}.plist"
LIBEXEC_DST="/usr/local/libexec/jumper-pf-killswitch.sh"
SRC_PF_DIR="${JUMPER_PF_DIR:-${ROOT}/client/pf}"

require_root() {
  if [[ "$(id -u)" -ne 0 ]]; then
    echo "ERROR: Please run with sudo: sudo $0 $*" >&2
    exit 1
  fi
}

acquire_lock() {
  local tries=0
  while ! mkdir "${LOCK_DIR}" 2>/dev/null; do
    tries=$((tries + 1))
    if [[ "${tries}" -ge 50 ]]; then
      echo "ERROR: Timed out waiting for lock ${LOCK_DIR}" >&2
      exit 1
    fi
    sleep 0.1
  done
  trap 'rmdir "${LOCK_DIR}" 2>/dev/null || true' EXIT
}

install_files() {
  if [[ ! -f "${SRC_PF_DIR}/${ANCHOR_NAME}" || ! -f "${SRC_PF_DIR}/cn_v4.txt" || ! -f "${SRC_PF_DIR}/cn_v6.txt" ]]; then
    echo "ERROR: Missing rendered PF artifacts in ${SRC_PF_DIR}. Run scripts/render-configs.py first." >&2
    exit 1
  fi
  install -d -m 0755 -o root -g wheel "${TABLE_DST_DIR}"
  install -m 0644 -o root -g wheel "${SRC_PF_DIR}/cn_v4.txt" "${TABLE_DST_DIR}/cn_v4.txt"
  install -m 0644 -o root -g wheel "${SRC_PF_DIR}/cn_v6.txt" "${TABLE_DST_DIR}/cn_v6.txt"
  install -m 0644 -o root -g wheel "${SRC_PF_DIR}/${ANCHOR_NAME}" "${ANCHOR_RULES}"
}

render_hooked_pf_conf() {
  local src_conf="$1"
  local anchor_ref="$2"
  local out_conf="$3"
  python3 - "$src_conf" "$anchor_ref" "$out_conf" "${ANCHOR_NAME}" <<'PY'
import sys
src_path, anchor_ref, out_path, anchor_name = sys.argv[1:5]
lines = open(src_path, encoding="utf-8").read().splitlines()
filtered = [
    l for l in lines
    if l.strip() not in (
        "# Jumper Fail-Closed Kill-Switch",
        f'anchor "{anchor_name}"',
        f'load anchor "{anchor_name}" from "{anchor_ref}"',
        f'load anchor "{anchor_name}" from "/etc/pf.anchors/{anchor_name}"',
    )
]
hook = [
    "# Jumper Fail-Closed Kill-Switch",
    f'anchor "{anchor_name}"',
    f'load anchor "{anchor_name}" from "{anchor_ref}"',
]
out = []
inserted = False
for l in filtered:
    if not inserted and l.strip() == 'anchor "com.apple/*"':
        out.extend(hook)
        inserted = True
    out.append(l)
if not inserted:
    out.append("")
    out.extend(hook)
open(out_path, "w", encoding="utf-8").write("\n".join(out) + "\n")
PY
}

ensure_pf_conf_hook_and_main_anchor() {
  local need_main_reload=0
  local tmp_conf
  tmp_conf="$(mktemp)"
  render_hooked_pf_conf "${PF_CONF}" "${ANCHOR_LIVE}" "${tmp_conf}"

  if ! cmp -s "${PF_CONF}" "${tmp_conf}"; then
    if [[ ! -f "${PF_BACKUP}" ]]; then
      cp -p "${PF_CONF}" "${PF_BACKUP}"
    fi
    pfctl -n -f "${tmp_conf}" >/dev/null
    install -m 0644 -o root -g wheel "${tmp_conf}" "${PF_CONF}"
    need_main_reload=1
  fi
  rm -f "${tmp_conf}"

  if ! pfctl -s rules 2>/dev/null | grep -Fq "anchor \"${ANCHOR_NAME}\""; then
    need_main_reload=1
  fi

  if [[ "${need_main_reload}" -eq 1 ]]; then
    pfctl -n -f "${PF_CONF}" >/dev/null
    pfctl -f "${PF_CONF}" >/dev/null 2>&1
  fi
}

remove_pf_conf_hook() {
  if grep -Fq "anchor \"${ANCHOR_NAME}\"" "${PF_CONF}"; then
    local tmp
    tmp="$(mktemp)"
    grep -v -E "^# Jumper Fail-Closed Kill-Switch$|^anchor \"${ANCHOR_NAME}\"$|^load anchor \"${ANCHOR_NAME}\" from " "${PF_CONF}" > "${tmp}"
    pfctl -n -f "${tmp}" >/dev/null
    install -m 0644 -o root -g wheel "${tmp}" "${PF_CONF}"
    rm -f "${tmp}"
  fi
}

token_is_live() {
  local tok="$1"
  [[ -n "${tok}" ]] && pfctl -s References 2>/dev/null | grep -Fq "${tok}"
}

verify_armed() {
  local status_line main_ok block4_ok block6_ok tok
  status_line="$(pfctl -s info 2>/dev/null | awk '/^Status:/{print $2}')"
  if [[ "${status_line}" != "Enabled" ]]; then
    echo "VERIFY FAILED: PF global status is '${status_line:-unknown}', expected 'Enabled'." >&2
    return 1
  fi
  main_ok="$(pfctl -s rules 2>/dev/null | grep -Fxc "anchor \"${ANCHOR_NAME}\" all" || true)"
  if [[ "${main_ok}" -lt 1 ]]; then
    if ! pfctl -s rules 2>/dev/null | grep -Fq "anchor \"${ANCHOR_NAME}\""; then
      echo "VERIFY FAILED: anchor \"${ANCHOR_NAME}\" not present in kernel main ruleset." >&2
      return 1
    fi
  fi
  block4_ok="$(pfctl -a "${ANCHOR_NAME}" -s rules 2>/dev/null | grep -Fc "block return out quick inet all ! tagged JUMPER_OK" || true)"
  block6_ok="$(pfctl -a "${ANCHOR_NAME}" -s rules 2>/dev/null | grep -Fc "block return out quick inet6 all ! tagged JUMPER_OK" || true)"
  if [[ "${block4_ok}" -lt 1 || "${block6_ok}" -lt 1 ]]; then
    echo "VERIFY FAILED: Jumper anchor missing IPv4/IPv6 fail-closed block rules." >&2
    return 1
  fi
  if [[ ! -f "${TOKEN_FILE}" ]]; then
    echo "VERIFY FAILED: PF reference token file missing (${TOKEN_FILE})." >&2
    return 1
  fi
  tok="$(cat "${TOKEN_FILE}")"
  if ! token_is_live "${tok}"; then
    echo "VERIFY FAILED: Stored PF reference token is not active in kernel." >&2
    return 1
  fi
  return 0
}

arm_pf() {
  local flush_states="${1:-1}"
  if [[ ! -f "${ANCHOR_RULES}" || ! -f "${TABLE_DST_DIR}/cn_v4.txt" || ! -f "${TABLE_DST_DIR}/cn_v6.txt" ]]; then
    echo "ERROR: Installed anchor rules or CIDR tables missing under ${TABLE_DST_DIR}." >&2
    exit 1
  fi
  pfctl -n -f "${ANCHOR_RULES}" >/dev/null
  install -m 0644 -o root -g wheel "${ANCHOR_RULES}" "${ANCHOR_LIVE}"

  ensure_pf_conf_hook_and_main_anchor
  pfctl -a "${ANCHOR_NAME}" -f "${ANCHOR_LIVE}" >/dev/null 2>&1

  local existing_tok=""
  if [[ -f "${TOKEN_FILE}" ]]; then
    existing_tok="$(cat "${TOKEN_FILE}")"
  fi
  if ! token_is_live "${existing_tok}"; then
    local out tok
    if ! out="$(pfctl -E 2>&1)"; then
      echo "ERROR: pfctl -E failed: ${out}" >&2
      exit 1
    fi
    tok="$(printf '%s\n' "${out}" | awk '/Token :/{print $NF}')"
    if [[ -z "${tok}" ]]; then
      echo "ERROR: pfctl -E did not return a reference token: ${out}" >&2
      exit 1
    fi
    umask 077
    printf '%s\n' "${tok}" > "${TOKEN_FILE}"
    chmod 0600 "${TOKEN_FILE}"
  fi

  # Flush stale physical-NIC states so pre-existing direct overseas sessions cannot survive activation
  # (lo0, Apple P2P, and utun0..31/utun1024..1031 use `no state`, so inner TUN traffic stays intact)
  if [[ "${flush_states}" -eq 1 ]]; then
    pfctl -F states >/dev/null 2>&1
  fi

  verify_armed
}

disarm_pf() {
  # Persist disabled state to disk first so a later `/etc/pf.conf` reload by macOS NEVER silently re-arms Jumper
  install -m 0644 -o root -g wheel /dev/stdin "${ANCHOR_LIVE}" <<'EOF'
# Jumper PF Kill-Switch: DISABLED
EOF
  pfctl -a "${ANCHOR_NAME}" -F all >/dev/null 2>&1 || true

  if [[ -f "${TOKEN_FILE}" ]]; then
    local tok
    tok="$(cat "${TOKEN_FILE}")"
    if token_is_live "${tok}"; then
      if pfctl -X "${tok}" >/dev/null 2>&1; then
        rm -f "${TOKEN_FILE}"
      else
        echo "ERROR: Failed to release PF reference token ${tok}; keeping ${TOKEN_FILE}." >&2
        exit 1
      fi
    else
      rm -f "${TOKEN_FILE}"
    fi
  fi
}

cmd="${1:-status}"
case "${cmd}" in
  test)
    if [[ ! -f "${SRC_PF_DIR}/${ANCHOR_NAME}" || ! -f "${SRC_PF_DIR}/cn_v4.txt" || ! -f "${SRC_PF_DIR}/cn_v6.txt" ]]; then
      echo "ERROR: Missing files in ${SRC_PF_DIR}. Run scripts/render-configs.py first." >&2
      exit 1
    fi
    tmp_dir="$(mktemp -d)"
    trap 'rm -rf "${tmp_dir}"' EXIT
    sed "s|/etc/pf.anchors/jumper|${SRC_PF_DIR}|g" "${SRC_PF_DIR}/${ANCHOR_NAME}" > "${tmp_dir}/anchor"
    render_hooked_pf_conf "${PF_CONF}" "${tmp_dir}/anchor" "${tmp_dir}/pf.conf"
    pfctl -n -f "${tmp_dir}/anchor" >/dev/null
    pfctl -n -f "${tmp_dir}/pf.conf" >/dev/null
    python3 - "${tmp_dir}/pf.conf" "${ANCHOR_NAME}" <<'PY'
import sys
lines = [l.strip() for l in open(sys.argv[1]).read().splitlines()]
name = sys.argv[2]
assert lines.index(f'anchor "{name}"') < lines.index('anchor "com.apple/*"'), "Jumper anchor is NOT before com.apple/*!"
PY
    v4_cnt="$(wc -l < "${SRC_PF_DIR}/cn_v4.txt" | tr -d ' ')"
    v6_cnt="$(wc -l < "${SRC_PF_DIR}/cn_v6.txt" | tr -d ' ')"
    echo "PF DRY-RUN PASSED: anchor valid, ordered BEFORE com.apple/*, cn_v4=${v4_cnt} pure CN CIDRs, cn_v6=${v6_cnt} CN CIDRs (live PF untouched)."
    ;;

  enable)
    require_root "$@"
    acquire_lock
    install_files
    arm_pf 1
    echo "ENABLED & VERIFIED: Jumper PF kill-switch armed (anchor=${ANCHOR_NAME}, stale physical-NIC states flushed)."
    ;;

  boot)
    require_root "$@"
    acquire_lock
    arm_pf 1
    echo "$(date '+%Y-%m-%d %H:%M:%S') Jumper PF kill-switch armed and verified at boot."
    ;;

  disable)
    require_root "$@"
    acquire_lock
    disarm_pf
    echo "DISABLED: Jumper PF anchor flushed, disk anchor set to DISABLED (immune to pf.conf reload), and PF token released."
    ;;

  install-boot)
    require_root "$@"
    acquire_lock
    install_files
    install -d -m 0755 -o root -g wheel /usr/local/libexec
    install -m 0755 -o root -g wheel "$0" "${LIBEXEC_DST}"
    install -m 0644 -o root -g wheel "${SRC_PF_DIR}/${DAEMON_LABEL}.plist" "${DAEMON_PLIST}"
    arm_pf 1
    rmdir "${LOCK_DIR}" 2>/dev/null || true
    trap - EXIT
    launchctl bootout system "${DAEMON_PLIST}" 2>/dev/null || true
    launchctl bootstrap system "${DAEMON_PLIST}"
    sleep 0.5
    acquire_lock
    verify_armed
    echo "INSTALLED & VERIFIED: Boot LaunchDaemon (${DAEMON_PLIST}) active; single PF reference token confirmed."
    ;;

  uninstall-boot)
    require_root "$@"
    acquire_lock
    launchctl bootout system "${DAEMON_PLIST}" 2>/dev/null || true
    rm -f "${DAEMON_PLIST}" "${LIBEXEC_DST}"
    disarm_pf
    remove_pf_conf_hook
    rm -rf "${ANCHOR_LIVE}" "${TABLE_DST_DIR}"
    pfctl -f "${PF_CONF}" >/dev/null 2>&1 || true
    echo "UNINSTALLED: LaunchDaemon, anchor, CIDR tables, and /etc/pf.conf hook removed cleanly."
    ;;

  status)
    require_root "$@"
    echo "=== PF Global Status ==="
    pfctl -s info 2>/dev/null | head -n 5 || true
    echo "=== Jumper Anchor (${ANCHOR_NAME}) ==="
    pfctl -a "${ANCHOR_NAME}" -s rules 2>/dev/null | wc -l | awk '{print "Active rules:", $1}'
    pfctl -a "${ANCHOR_NAME}" -t cn_v4 -T show 2>/dev/null | wc -l | awk '{print "cn_v4 entries:", $1}'
    pfctl -a "${ANCHOR_NAME}" -t cn_v6 -T show 2>/dev/null | wc -l | awk '{print "cn_v6 entries:", $1}'
    echo "=== Boot LaunchDaemon ==="
    if [[ -f "${DAEMON_PLIST}" ]]; then echo "Installed: ${DAEMON_PLIST}"; else echo "Not installed"; fi
    echo "=== Enforcement Verification ==="
    if verify_armed; then
      echo "STATE: ARMED & VERIFIED"
    else
      echo "STATE: NOT ARMED"
      exit 1
    fi
    ;;

  *)
    echo "Usage: $0 {test|enable|disable|install-boot|uninstall-boot|status}" >&2
    exit 1
    ;;
esac
