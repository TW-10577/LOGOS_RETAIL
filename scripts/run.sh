#!/usr/bin/env bash
# Run the sync with the database connection from .env.  Usage: scripts/run.sh check | daily | backfill --source gsc ...
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; source .env; set +a
exec .venv/bin/python ga4_gsc_sync.py "$@"
