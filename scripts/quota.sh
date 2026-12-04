#!/usr/bin/env bash
# GA4 quota left (live, ~1 token) + tokens our runs used.  Usage: scripts/quota.sh [--days 7] [--no-live]
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
exec .venv/bin/python quota.py "$@"
