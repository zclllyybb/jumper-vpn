# Optional extra safety belt for Claude Code CLI:
#   source ./scripts/claude-vault-env.sh
# Under Clash Verge Rev TUN+Rule mode, Claude Desktop & claude CLI already route automatically
# to the LA residential Vault. Sourcing this file additionally pins CLI HTTP(S) traffic to
# 127.0.0.1:17890 (vault-mixed) so it stays Fail-Closed even if Clash is quit or set to Direct.

unset ALL_PROXY all_proxy

export HTTP_PROXY="http://127.0.0.1:17890"
export HTTPS_PROXY="http://127.0.0.1:17890"
export http_proxy="http://127.0.0.1:17890"
export https_proxy="http://127.0.0.1:17890"
export NO_PROXY="localhost,127.0.0.1,::1"
export no_proxy="localhost,127.0.0.1,::1"
export NODE_USE_ENV_PROXY=1

if ! nc -z 127.0.0.1 17890 2>/dev/null; then
  echo "WARNING: 127.0.0.1:17890 (vault-mixed) is NOT listening. Requests will Fail-Closed until Mihomo is running." >&2
else
  echo "Vault CLI env active -> http://127.0.0.1:17890 (HTTP CONNECT, Fail-Closed)"
fi
