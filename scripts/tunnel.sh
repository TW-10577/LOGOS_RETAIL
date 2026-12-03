#!/usr/bin/env bash
# Publish the dashboard (webapp/run.sh, port 8091) on a Microsoft Dev Tunnel.
#
#   scripts/tunnel.sh            # create the tunnel once (if needed) and host it; Ctrl+C stops it
#   scripts/tunnel.sh --url      # print the public URL only
#
# The URL is public (anonymous access): the dashboard's own login is the gate, and self-signup is
# off (SIGNUP_OPEN=0 in .env), so only accounts an admin creates can get in.
# The tunnel only works while this PC is on, WSL is running, and both run.sh and this script run.
# First time: devtunnel.exe user login -d   (Microsoft account device login).
set -euo pipefail
cd "$(dirname "$0")/.."

DEVTUNNEL="${DEVTUNNEL:-$(command -v devtunnel || command -v devtunnel.exe || true)}"
if [ -z "$DEVTUNNEL" ]; then
  DEVTUNNEL=$(ls /mnt/c/Users/*/AppData/Local/Microsoft/WinGet/Packages/Microsoft.devtunnel_*/devtunnel.exe 2>/dev/null | head -1 || true)
fi
[ -n "$DEVTUNNEL" ] || { echo "devtunnel CLI not found (winget install Microsoft.devtunnel)"; exit 1; }

NAME="${TUNNEL_NAME:-seo-dashboard}"
PORT="${PORT:-8091}"

if ! "$DEVTUNNEL" show "$NAME" >/dev/null 2>&1; then
  echo "creating tunnel $NAME (persistent, anonymous access) …"
  "$DEVTUNNEL" create "$NAME" --allow-anonymous --expiration 30d
  "$DEVTUNNEL" port create "$NAME" -p "$PORT" --protocol http
fi

if [ "${1:-}" = "--url" ]; then
  "$DEVTUNNEL" show "$NAME" | grep -Eo 'https://[^ ]+' | sort -u
  exit 0
fi

curl -s --noproxy '*' -o /dev/null --max-time 5 "http://127.0.0.1:$PORT/login" \
  || echo "warning: nothing answers on port $PORT — start webapp/run.sh first"
exec "$DEVTUNNEL" host "$NAME"
