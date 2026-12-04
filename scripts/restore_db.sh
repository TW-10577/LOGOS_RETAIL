#!/usr/bin/env bash
# Restore a full backup made by scripts/backup_db.sh, then verify every table against its manifest.
#
#   scripts/restore_db.sh backups/retail_dashboard_YYYYMMDD_HHMM.dump              → into retail_dashboard
#   scripts/restore_db.sh backups/retail_dashboard_YYYYMMDD_HHMM.dump other_db     → into another database
#
# On a new machine: run scripts/setup.sh first (creates the container, .env and the logins), then this.
# The target database is DROPPED and recreated — the script asks before touching retail_dashboard.
# Logins are not in the dump: the read-only dashboard_reader is re-granted from db/app.sql.
set -euo pipefail
cd "$(dirname "$0")/.."
DUMP="${1:?usage: scripts/restore_db.sh <file.dump> [database]}"
DB="${2:-retail_dashboard}"
C=ga4-gsc-postgres
MANIFEST="${DUMP%.dump}.manifest.tsv"
[[ -f "$DUMP" ]] || { echo "no such file: $DUMP"; exit 1; }

# 1. Checksum (if the .sha256 file came with it).
if [[ -f "$DUMP.sha256" ]]; then
  ( cd "$(dirname "$DUMP")" && sha256sum -c --quiet "$(basename "$DUMP").sha256" ) && echo "checksum OK"
else
  echo "warning: no $DUMP.sha256 — file not verified"
fi

if [[ "$DB" == "retail_dashboard" ]]; then
  read -r -p "This replaces the database retail_dashboard with the backup. Continue? [y/N] " ok
  [[ "$ok" == "y" || "$ok" == "Y" ]] || { echo "cancelled"; exit 1; }
fi

# 2. Fresh database, restore with 4 parallel jobs (the file is copied into the container first:
#    parallel restore needs a seekable file).
docker exec "$C" pg_isready -q -U retail || { echo "database container is not running (run scripts/setup.sh)"; exit 1; }
docker exec "$C" psql -q -U retail -d postgres -c "DROP DATABASE IF EXISTS \"$DB\" WITH (FORCE)" -c "CREATE DATABASE \"$DB\""
docker cp "$DUMP" "$C:/tmp/restore.dump"
echo "restoring into $DB …"
start=$(date +%s)
docker exec "$C" pg_restore -U retail -d "$DB" --jobs=4 --no-owner --no-privileges --exit-on-error /tmp/restore.dump
docker exec "$C" rm -f /tmp/restore.dump
echo "restored in $(( $(date +%s) - start ))s"

# 3. Read-only login and grants (logins live outside the dump).
if [[ "$(docker exec "$C" psql -At -U retail -d postgres -c "SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader'")" == "1" ]]; then
  docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U retail -d "$DB" < db/app.sql 2>&1 | grep -v NOTICE || true
  docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U retail -d "$DB" < db/phase1.sql 2>&1 | grep -v NOTICE || true
  echo "dashboard_reader re-granted on $DB"
else
  echo "note: no dashboard_reader login on this server — run scripts/setup.sh to create it"
fi
# Dashboard login accounts (auth schema): re-grant to dashboard_auth.
docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U retail -d "$DB" < db/auth.sql 2>&1 | grep -v NOTICE || true
# Target input: history tables, edit function, grants to dashboard_editor (run scripts/setup.sh if that login is missing).
docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U retail -d "$DB" < db/targets.sql 2>&1 | grep -v NOTICE || true
docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U retail -d "$DB" < db/chat.sql 2>&1 | grep -v NOTICE || true
docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U retail -d "$DB" < db/definitions.sql 2>&1 | grep -v NOTICE || true
docker exec -i "$C" psql -q -v ON_ERROR_STOP=1 -U retail -d "$DB" < db/usage.sql 2>&1 | grep -v NOTICE || true

# 4. Verify every table against the manifest.
if [[ -f "$MANIFEST" ]]; then
  bad=0; n=0
  while IFS=$'\t' read -r tbl rows dmin dmax; do
    [[ "$tbl" == "schema.table" ]] && continue
    n=$((n + 1))
    got=$(docker exec "$C" psql -At -U retail -d "$DB" -c "SELECT count(*) FROM $tbl" 2>/dev/null || echo "missing")
    if [[ "$got" != "$rows" ]]; then echo "  MISMATCH $tbl: backup $rows, restored $got"; bad=$((bad + 1)); fi
  done < "$MANIFEST"
  if [[ $bad -eq 0 ]]; then echo "verified: all $n tables have the same row counts as the backup"; else echo "$bad of $n tables differ"; exit 1; fi
else
  echo "warning: no manifest next to the dump — row counts not verified"
fi
