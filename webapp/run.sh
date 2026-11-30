#!/usr/bin/env bash
# Start the dashboard: http://127.0.0.1:8091  (API docs: /api/docs). Uses the read-only APP_DB_DSN.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
exec .venv/bin/python -m uvicorn --app-dir webapp api:app --host 127.0.0.1 --port "${PORT:-8091}" "$@"
