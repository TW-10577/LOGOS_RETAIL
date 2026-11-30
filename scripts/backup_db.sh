#!/usr/bin/env bash
# Full backup of the dashboard database (all history, incl. the Search Console archive that Google
# deletes after 16 months).
#
#   scripts/backup_db.sh                 → backups/retail_dashboard_<YYYYMMDD_HHMM>.dump  (+ .sha256, .manifest.tsv)
#   scripts/backup_db.sh /some/folder    → same files in that folder
#
# One file, PostgreSQL custom format, zstd-compressed (pg_dump 16). Restore with scripts/restore_db.sh.
# Contains company-confidential GA4 / Search Console data: keep it on company-controlled storage.
# Not included (never in a dump): login passwords, .env, config.toml, the Google login.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT_DIR="${1:-backups}"
mkdir -p "$OUT_DIR"
STAMP=$(date +%Y%m%d_%H%M)
BASE="$OUT_DIR/retail_dashboard_$STAMP"
C=ga4-gsc-postgres
psql_() { docker exec -i "$C" psql -v ON_ERROR_STOP=1 -X -q -At -U retail -d retail_dashboard "$@"; }

docker exec "$C" pg_isready -q -U retail -d retail_dashboard || { echo "database container is not running"; exit 1; }

# 1. Manifest: exact row count and date range of every table, to verify a restore against.
echo "writing manifest…"
psql_ <<'SQL' > "$BASE.manifest.tsv"
SELECT 'schema.table', 'rows', 'min_date', 'max_date'
UNION ALL
SELECT * FROM (
  SELECT n.nspname || '.' || c.relname,
         (xpath('/row/n/text()', query_to_xml(format('SELECT count(*) AS n FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text,
         CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns k WHERE k.table_schema = n.nspname AND k.table_name = c.relname AND k.column_name = 'd')
              THEN (xpath('/row/v/text()', query_to_xml(format('SELECT min(d) AS v FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text END,
         CASE WHEN EXISTS (SELECT 1 FROM information_schema.columns k WHERE k.table_schema = n.nspname AND k.table_name = c.relname AND k.column_name = 'd')
              THEN (xpath('/row/v/text()', query_to_xml(format('SELECT max(d) AS v FROM %I.%I', n.nspname, c.relname), false, true, '')))[1]::text END
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE c.relkind = 'r' AND n.nspname IN ('meta', 'dim', 'src', 'mart', 'rule', 'app')
  ORDER BY 1) t;
SQL
sed -i 's/|/\t/g' "$BASE.manifest.tsv"

# 2. The dump, streamed out of the container into one file.
echo "dumping (the 7 GB Search Console archive takes several minutes)…"
start=$(date +%s)
docker exec "$C" pg_dump -U retail -d retail_dashboard --format=custom --compress=zstd:6 --no-owner --no-privileges > "$BASE.dump.part"
mv "$BASE.dump.part" "$BASE.dump"
secs=$(( $(date +%s) - start ))

# 3. Checksum, so a copy can be verified after it is moved or downloaded.
( cd "$OUT_DIR" && sha256sum "$(basename "$BASE.dump")" > "$(basename "$BASE.dump").sha256" )

db_size=$(psql_ -c "SELECT pg_size_pretty(pg_database_size('retail_dashboard'))")
echo
echo "backup:    $BASE.dump  ($(du -h "$BASE.dump" | cut -f1), database $db_size, ${secs}s)"
echo "checksum:  $BASE.dump.sha256"
echo "manifest:  $BASE.manifest.tsv  ($(($(wc -l < "$BASE.manifest.tsv") - 1)) tables)"
echo "restore:   scripts/restore_db.sh $BASE.dump"
