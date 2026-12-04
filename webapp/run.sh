#!/usr/bin/env bash
# Start the dashboard: http://127.0.0.1:8091  (API docs: /api/docs). Uses the read-only APP_DB_DSN.
# BIND_HOST in .env: 127.0.0.1 (default, this machine only) or 0.0.0.0 (reachable by IP from the LAN).
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
exec .venv/bin/python -m uvicorn --app-dir webapp api:app --host "${BIND_HOST:-127.0.0.1}" --port "${PORT:-8091}" "$@"
