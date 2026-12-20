#!/usr/bin/env python3
"""Cloud-only end-to-end verification suite for Jumper VPN.

- Never modifies or routes through local macOS proxy settings.
- Uses root-only 0700 temp dirs under /run (umask 077) with EXIT cleanup trap.
- Verifies exact egress IPs, Cloudflare Worker 204/403 status codes, real SOCKS5-level
  rejection of metadata/loopback/VPC/IPv6 targets across all 5 entry points, firewall
  lockdown, and a live Fail-Closed chaos drill (stopping sing-box@residential).
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REALITY_SNI = "www.apple.com"

SOCKS5_PROBE_PY = r"""
import ipaddress, socket, struct, sys

def socks5_exchange(proxy_port: int, host: str, port: int, payload: bytes, timeout: float = 5.0) -> bytes:
    s = socket.create_connection(("127.0.0.1", proxy_port), timeout=timeout)
    s.settimeout(timeout)
    try:
        s.sendall(b"\x05\x01\x00")
        if s.recv(2) != b"\x05\x00":
            raise RuntimeError("bad socks5 greeting")
        try:
            ip = ipaddress.ip_address(host)
            addr = (b"\x01" if ip.version == 4 else b"\x04") + ip.packed
        except ValueError:
            hb = host.encode("utf-8")
            addr = b"\x03" + bytes([len(hb)]) + hb
        s.sendall(b"\x05\x01\x00" + addr + struct.pack("!H", port))
        hdr = s.recv(4)
        if len(hdr) < 4 or hdr[1] != 0:
            return b""
        atyp = hdr[3]
        if atyp == 1:
            s.recv(6)
        elif atyp == 4:
            s.recv(18)
        elif atyp == 3:
            ln = s.recv(1)[0]
            s.recv(ln + 2)
        if payload:
            s.sendall(payload)
        return s.recv(128)
    except (OSError, socket.timeout):
        return b""
    finally:
        s.close()

proxy_port = int(sys.argv[1])
ctrl = socks5_exchange(proxy_port, "1.1.1.1", 80, b"HEAD / HTTP/1.1\r\nHost: 1.1.1.1\r\nConnection: close\r\n\r\n")
if not ctrl.startswith(b"HTTP/"):
    print(f"CONTROL_FAIL port={proxy_port} got={ctrl!r}")
    sys.exit(1)

targets = [
    ("169.254.169.254", 80, b"GET /computeMetadata/v1/ HTTP/1.1\r\nHost: 169.254.169.254\r\nMetadata-Flavor: Google\r\nConnection: close\r\n\r\n"),
    ("metadata.google.internal", 80, b"GET /computeMetadata/v1/ HTTP/1.1\r\nHost: metadata.google.internal\r\nMetadata-Flavor: Google\r\nConnection: close\r\n\r\n"),
    ("127.0.0.1", 22, b""),
    ("10.168.0.2", 22, b""),
    ("10.148.0.2", 22, b""),
    ("2606:4700:4700::1111", 80, b"HEAD / HTTP/1.1\r\nHost: 1.1.1.1\r\nConnection: close\r\n\r\n"),
]
for h, p, pl in targets:
    data = socks5_exchange(proxy_port, h, p, pl, timeout=3.0)
    if data:
        print(f"PRIVATE_OR_METADATA_LEAK port={proxy_port} target={h}:{p} got={data[:60]!r}")
        sys.exit(1)
print(f"PASS [SOCKS5 positive-control + private/metadata/SSH/IPv6 rejected]: port={proxy_port} checked={len(targets)}")
"""


def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
    return env


def gssh(host: str, zone: str, e: dict[str, str], script: str) -> str:
    cmd = [
        "gcloud", "compute", "ssh", host,
        f"--zone={zone}", "--tunnel-through-iap",
        f"--project={e['GCP_PROJECT']}", f"--account={e['GCP_ACCOUNT']}",
        "--command=sudo bash -s",
    ]
    res = subprocess.run(cmd, input=script, text=True, capture_output=True, timeout=180)
    if res.returncode != 0:
        print(f"ERROR on {host}:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}", file=sys.stderr)
        sys.exit(1)
    return res.stdout


def build_sg_test_client(e: dict[str, str]) -> dict:
    return {
        "log": {"level": "error"},
        "inbounds": [
            {"type": "socks", "tag": "in-v-reality", "listen": "127.0.0.1", "listen_port": 19101},
            {"type": "socks", "tag": "in-v-hy2", "listen": "127.0.0.1", "listen_port": 19102},
            {"type": "socks", "tag": "in-daily", "listen": "127.0.0.1", "listen_port": 19103},
        ],
        "outbounds": [
            {
                "type": "vless",
                "tag": "la-vault-reality",
                "server": e["GCP_LA_IP"],
                "server_port": 443,
                "uuid": e["LA_VAULT_UUID"],
                "flow": "xtls-rprx-vision",
                "tls": {
                    "enabled": True,
                    "server_name": REALITY_SNI,
                    "utls": {"enabled": True, "fingerprint": "chrome"},
                    "reality": {
                        "enabled": True,
                        "public_key": e["LA_VAULT_PUBKEY"],
                        "short_id": e["LA_VAULT_SHORT_ID"],
                    },
                },
            },
            {
                "type": "hysteria2",
                "tag": "la-vault-hy2",
                "server": e["GCP_LA_IP"],
                "server_port": 8443,
                "password": e["LA_VAULT_HY2_PW"],
                "obfs": {"type": "salamander", "password": e["LA_VAULT_HY2_OBFS"]},
                "tls": {"enabled": True, "server_name": f"la.{e['DOMAIN']}"},
            },
            {
                "type": "vless",
                "tag": "la-daily",
                "server": e["GCP_LA_IP"],
                "server_port": 10443,
                "uuid": e["LA_DAILY_UUID"],
                "flow": "xtls-rprx-vision",
                "tls": {
                    "enabled": True,
                    "server_name": REALITY_SNI,
                    "utls": {"enabled": True, "fingerprint": "chrome"},
                    "reality": {
                        "enabled": True,
                        "public_key": e["LA_DAILY_PUBKEY"],
                        "short_id": e["LA_DAILY_SHORT_ID"],
                    },
                },
            },
        ],
        "route": {
            "rules": [
                {"inbound": ["in-v-reality"], "outbound": "la-vault-reality"},
                {"inbound": ["in-v-hy2"], "outbound": "la-vault-hy2"},
                {"inbound": ["in-daily"], "outbound": "la-daily"},
            ]
        },
    }


def build_la_test_client(e: dict[str, str]) -> dict:
    return {
        "log": {"level": "error"},
        "inbounds": [
            {"type": "socks", "tag": "in-sg-reality", "listen": "127.0.0.1", "listen_port": 19201},
            {"type": "socks", "tag": "in-sg-hy2", "listen": "127.0.0.1", "listen_port": 19202},
            {"type": "socks", "tag": "in-2hop-reality", "listen": "127.0.0.1", "listen_port": 19203},
            {"type": "socks", "tag": "in-2hop-hy2", "listen": "127.0.0.1", "listen_port": 19204},
        ],
        "outbounds": [
            {
                "type": "vless",
                "tag": "sg-reality",
                "server": e["GCP_SG_IP"],
                "server_port": 443,
                "uuid": e["SG_UUID"],
                "flow": "xtls-rprx-vision",
                "tls": {
                    "enabled": True,
                    "server_name": REALITY_SNI,
                    "utls": {"enabled": True, "fingerprint": "chrome"},
                    "reality": {
                        "enabled": True,
                        "public_key": e["SG_PUBKEY"],
                        "short_id": e["SG_SHORT_ID"],
                    },
                },
            },
            {
                "type": "hysteria2",
                "tag": "sg-hy2",
                "server": e["GCP_SG_IP"],
                "server_port": 8443,
                "password": e["SG_HY2_PW"],
                "obfs": {"type": "salamander", "password": e["SG_HY2_OBFS"]},
                "tls": {"enabled": True, "server_name": f"sg.{e['DOMAIN']}"},
            },
            {
                "type": "vless",
                "tag": "vault-via-sg-reality",
                "detour": "sg-reality",
                "server": e["GCP_LA_IP"],
                "server_port": 443,
                "uuid": e["LA_VAULT_UUID"],
                "flow": "xtls-rprx-vision",
                "tls": {
                    "enabled": True,
                    "server_name": REALITY_SNI,
                    "utls": {"enabled": True, "fingerprint": "chrome"},
                    "reality": {
                        "enabled": True,
                        "public_key": e["LA_VAULT_PUBKEY"],
                        "short_id": e["LA_VAULT_SHORT_ID"],
                    },
                },
            },
            {
                "type": "vless",
                "tag": "vault-via-sg-hy2",
                "detour": "sg-hy2",
                "server": e["GCP_LA_IP"],
                "server_port": 443,
                "uuid": e["LA_VAULT_UUID"],
                "flow": "xtls-rprx-vision",
                "tls": {
                    "enabled": True,
                    "server_name": REALITY_SNI,
                    "utls": {"enabled": True, "fingerprint": "chrome"},
                    "reality": {
                        "enabled": True,
                        "public_key": e["LA_VAULT_PUBKEY"],
                        "short_id": e["LA_VAULT_SHORT_ID"],
                    },
                },
            },
        ],
        "route": {
            "rules": [
                {"inbound": ["in-sg-reality"], "outbound": "sg-reality"},
                {"inbound": ["in-sg-hy2"], "outbound": "sg-hy2"},
                {"inbound": ["in-2hop-reality"], "outbound": "vault-via-sg-reality"},
                {"inbound": ["in-2hop-hy2"], "outbound": "vault-via-sg-hy2"},
            ]
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Cloud-only E2E verification for Jumper VPN.")
    parser.add_argument("--root", default=os.environ.get("JUMPER_HOME") or os.getcwd())
    args = parser.parse_args()

    root = Path(args.root).resolve()
    script_dir = Path(__file__).resolve().parent
    ssh_zoro = script_dir / "ssh-zoro.sh"
    e = load_env(root / ".secrets.env")

    sg_cfg = json.dumps(build_sg_test_client(e))
    la_cfg = json.dumps(build_la_test_client(e))
    zoro_ip = e["ZORO_IP"]
    zoro_ssh_port = e["ZORO_SSH_PORT"]
    la_ip = e["GCP_LA_IP"]
    sg_ip = e["GCP_SG_IP"]
    la_zone = e.get("GCP_LA_ZONE", "us-west2-a")
    sg_zone = e.get("GCP_SG_ZONE", "asia-southeast1-b")
    domain = e["DOMAIN"]
    sub_env = {**os.environ, "JUMPER_HOME": str(root)}

    print("=== PHASE 1: LA Vault (REALITY + Hy2), LA Daily, SSRF Reject, Firewall Lockdown (from jumper-sg) ===")
    sg_script = f"""
set -euo pipefail
umask 077
WORKDIR=$(mktemp -d /run/jumper-e2e.XXXXXX)
chmod 0700 "$WORKDIR"
PID=""
trap '[[ -n "$PID" ]] && kill "$PID" 2>/dev/null || true; rm -rf "$WORKDIR"' EXIT

cat <<'JSON' > "$WORKDIR/client.json"
{sg_cfg}
JSON
cat <<'PY' > "$WORKDIR/probe.py"
{SOCKS5_PROBE_PY}
PY

sing-box check -c "$WORKDIR/client.json"
sing-box run -c "$WORKDIR/client.json" >"$WORKDIR/sb.log" 2>&1 &
PID=$!
sleep 2

assert_eq() {{
  local label="$1" got="$2" exp="$3"
  if [[ "$got" != "$exp" ]]; then
    echo "ASSERT_FAIL [$label]: got='$got' expected='$exp'"
    exit 1
  fi
  echo "PASS [$label]: $got"
}}

assert_eq "VAULT-1Hop-REALITY ipify" "$(curl -fsS --max-time 15 -x socks5h://127.0.0.1:19101 https://api.ipify.org)" "{zoro_ip}"
assert_eq "VAULT-1Hop-REALITY verify-res-ip" "$(curl -sS --max-time 15 -x socks5h://127.0.0.1:19101 -o /dev/null -w '%{{http_code}}' https://check.{domain}/verify-res-ip)" "204"
assert_eq "VAULT-1Hop-REALITY bare IPv4 1.1.1.1" "$(curl -fsS --max-time 15 -x socks5h://127.0.0.1:19101 https://1.1.1.1/cdn-cgi/trace | awk -F= '/^ip=/{{print $2}}')" "{zoro_ip}"

assert_eq "VAULT-1Hop-Hy2 ipify" "$(curl -fsS --max-time 20 -x socks5h://127.0.0.1:19102 https://api.ipify.org)" "{zoro_ip}"
assert_eq "VAULT-1Hop-Hy2 verify-res-ip" "$(curl -sS --max-time 20 -x socks5h://127.0.0.1:19102 -o /dev/null -w '%{{http_code}}' https://check.{domain}/verify-res-ip)" "204"

assert_eq "DAILY-1Hop-REALITY ipify" "$(curl -fsS --max-time 15 -x socks5h://127.0.0.1:19103 https://api.ipify.org)" "{la_ip}"
assert_eq "DAILY-1Hop-REALITY verify-res-ip" "$(curl -sS --max-time 15 -x socks5h://127.0.0.1:19103 -o /dev/null -w '%{{http_code}}' https://check.{domain}/verify-res-ip)" "403"

python3 "$WORKDIR/probe.py" 19101
python3 "$WORKDIR/probe.py" 19102
python3 "$WORKDIR/probe.py" 19103

for target in "{zoro_ip}:28443" "{zoro_ip}:{zoro_ssh_port}" "{la_ip}:22"; do
  host=${{target%:*}}; port=${{target#*:}}
  if timeout 3 bash -c "</dev/tcp/$host/$port" 2>/dev/null; then
    echo "FIREWALL_LEAK: $target OPEN"
    exit 1
  fi
  echo "PASS [Firewall blocked]: $target"
done
"""
    print(gssh("jumper-sg", sg_zone, e, sg_script))

    print("=== PHASE 2: SG Direct (REALITY + Hy2), SSRF Reject, and 2-Hop Chains (from jumper-la) ===")
    la_script = f"""
set -euo pipefail
umask 077
WORKDIR=$(mktemp -d /run/jumper-e2e.XXXXXX)
chmod 0700 "$WORKDIR"
PID=""
trap '[[ -n "$PID" ]] && kill "$PID" 2>/dev/null || true; rm -rf "$WORKDIR"' EXIT

cat <<'JSON' > "$WORKDIR/client.json"
{la_cfg}
JSON
cat <<'PY' > "$WORKDIR/probe.py"
{SOCKS5_PROBE_PY}
PY

sing-box check -c "$WORKDIR/client.json"
sing-box run -c "$WORKDIR/client.json" >"$WORKDIR/sb.log" 2>&1 &
PID=$!
sleep 2

assert_eq() {{
  local label="$1" got="$2" exp="$3"
  if [[ "$got" != "$exp" ]]; then
    echo "ASSERT_FAIL [$label]: got='$got' expected='$exp'"
    exit 1
  fi
  echo "PASS [$label]: $got"
}}

assert_eq "SG-REALITY ipify" "$(curl -fsS --max-time 15 -x socks5h://127.0.0.1:19201 https://api.ipify.org)" "{sg_ip}"
assert_eq "SG-Hy2 ipify" "$(curl -fsS --max-time 20 -x socks5h://127.0.0.1:19202 https://api.ipify.org)" "{sg_ip}"
assert_eq "2-Hop (SG-REALITY -> LA-Vault) ipify" "$(curl -fsS --max-time 20 -x socks5h://127.0.0.1:19203 https://api.ipify.org)" "{zoro_ip}"
assert_eq "2-Hop (SG-REALITY -> LA-Vault) verify-res-ip" "$(curl -sS --max-time 20 -x socks5h://127.0.0.1:19203 -o /dev/null -w '%{{http_code}}' https://check.{domain}/verify-res-ip)" "204"
assert_eq "2-Hop (SG-Hy2 -> LA-Vault) ipify" "$(curl -fsS --max-time 20 -x socks5h://127.0.0.1:19204 https://api.ipify.org)" "{zoro_ip}"
assert_eq "2-Hop (SG-Hy2 -> LA-Vault) verify-res-ip" "$(curl -sS --max-time 20 -x socks5h://127.0.0.1:19204 -o /dev/null -w '%{{http_code}}' https://check.{domain}/verify-res-ip)" "204"

python3 "$WORKDIR/probe.py" 19201
python3 "$WORKDIR/probe.py" 19202

if timeout 3 bash -c "</dev/tcp/{sg_ip}/22" 2>/dev/null; then
  echo "FIREWALL_LEAK: {sg_ip}:22 OPEN"
  exit 1
fi
echo "PASS [Firewall blocked]: {sg_ip}:22"
"""
    print(gssh("jumper-la", la_zone, e, la_script))

    print("=== PHASE 3: LIVE FAIL-CLOSED CHAOS TEST (Stop ZoroCloud residential, assert ZERO leak, restore) ===")
    subprocess.run(
        [str(ssh_zoro), "systemctl stop sing-box@residential && (systemctl is-active sing-box@residential || true)"],
        check=True,
        env=sub_env,
    )

    chaos_script = f"""
set -euo pipefail
umask 077
WORKDIR=$(mktemp -d /run/jumper-e2e.XXXXXX)
chmod 0700 "$WORKDIR"
PID=""
trap '[[ -n "$PID" ]] && kill "$PID" 2>/dev/null || true; rm -rf "$WORKDIR"' EXIT

cat <<'JSON' > "$WORKDIR/client.json"
{sg_cfg}
JSON
sing-box run -c "$WORKDIR/client.json" >"$WORKDIR/sb.log" 2>&1 &
PID=$!
sleep 2

for name_port in "VAULT-REALITY:19101" "VAULT-Hy2:19102"; do
  name=${{name_port%:*}}; port=${{name_port#*:}}
  if out=$(curl -fsS --max-time 6 -x socks5h://127.0.0.1:$port https://api.ipify.org 2>/dev/null); then
    echo "FAIL_CLOSED_VIOLATION on $name: leaked $out"
    exit 1
  fi
  if out=$(curl -fsS --max-time 6 -x socks5h://127.0.0.1:$port https://1.1.1.1/cdn-cgi/trace 2>/dev/null); then
    echo "FAIL_CLOSED_VIOLATION on $name bare IP: $out"
    exit 1
  fi
  echo "PASS [Fail-Closed]: $name blocked domain + bare IPv4 while residential down"
done

daily_ip=$(curl -fsS --max-time 10 -x socks5h://127.0.0.1:19103 https://api.ipify.org)
if [[ "$daily_ip" != "{la_ip}" ]]; then
  echo "ASSERT_FAIL [DAILY during outage]: got='$daily_ip' expected='{la_ip}'"
  exit 1
fi
echo "PASS [DAILY alive during outage]: $daily_ip"
"""
    try:
        print(gssh("jumper-sg", sg_zone, e, chaos_script))
    finally:
        print("=== Restoring ZoroCloud sing-box@residential ===")
        res = subprocess.run(
            [str(ssh_zoro), "systemctl start sing-box@residential && sleep 1 && systemctl is-active sing-box@residential"],
            check=True,
            text=True,
            capture_output=True,
            env=sub_env,
        )
        print(res.stdout.strip())

    print("=== PHASE 4: Post-Recovery Assertions ===")
    rec_script = f"""
set -euo pipefail
umask 077
WORKDIR=$(mktemp -d /run/jumper-e2e.XXXXXX)
chmod 0700 "$WORKDIR"
PID=""
trap '[[ -n "$PID" ]] && kill "$PID" 2>/dev/null || true; rm -rf "$WORKDIR"' EXIT

cat <<'JSON' > "$WORKDIR/client.json"
{sg_cfg}
JSON
sing-box run -c "$WORKDIR/client.json" >/dev/null 2>&1 &
PID=$!
sleep 2

got_ip=$(curl -fsS --max-time 15 -x socks5h://127.0.0.1:19101 https://api.ipify.org)
got_code=$(curl -sS --max-time 15 -x socks5h://127.0.0.1:19101 -o /dev/null -w '%{{http_code}}' https://check.{domain}/verify-res-ip)
if [[ "$got_ip" != "{zoro_ip}" || "$got_code" != "204" ]]; then
  echo "ASSERT_FAIL [Post-recovery]: ip=$got_ip code=$got_code"
  exit 1
fi
echo "PASS [Post-recovery]: ip=$got_ip verify-res-ip=$got_code"
"""
    print(gssh("jumper-sg", sg_zone, e, rec_script))
    print("ALL CLOUD E2E ASSERTIONS PASSED!")


if __name__ == "__main__":
    main()
