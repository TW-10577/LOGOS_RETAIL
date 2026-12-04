#!/usr/bin/env bash
# One-time local setup: .env with a generated password, Python venv, config.toml, PostgreSQL + schema + seed.
# Safe to run again: each step is skipped if already done.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ ! -f .env ]]; then
  pw=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  printf 'DB_PASSWORD=%s\nRETAIL_DB_DSN=postgresql://retail:%s@127.0.0.1:15435/retail_dashboard\n' "$pw" "$pw" > .env
  chmod 600 .env
  echo "created .env"
fi
[[ -f config.toml ]] || { cp config.example.toml config.toml; chmod 600 config.toml; echo "created config.toml"; }
[[ -x .venv/bin/python ]] || { uv venv -q .venv && uv pip install -q --python .venv/bin/python -r requirements.txt; echo "created .venv"; }

docker compose up -d db
until docker exec ga4-gsc-postgres pg_isready -q -U retail -d retail_dashboard; do sleep 1; done

psql_() { docker exec -i ga4-gsc-postgres psql -v ON_ERROR_STOP=1 -q -U retail -d retail_dashboard "$@"; }
if [[ "$(psql_ -Atc "SELECT to_regclass('meta.import_batch') IS NOT NULL")" != "t" ]]; then
  psql_ < db/schema.sql
  echo "loaded db/schema.sql"
fi
psql_ < db/schema_additions.sql
psql_ < db/seed.sql
psql_ < db/screen_a.sql
psql_ < db/screen_b.sql
psql_ < db/screen_c.sql
# Read-only login for the dashboard API (password generated once, kept in .env as APP_DB_DSN).
if [[ "$(psql_ -Atc "SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader'")" != "1" ]]; then
  rpw=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  psql_ -c "CREATE ROLE dashboard_reader LOGIN PASSWORD '$rpw' NOSUPERUSER NOCREATEDB NOCREATEROLE"
  printf 'APP_DB_DSN=postgresql://dashboard_reader:%s@127.0.0.1:15435/retail_dashboard\n' "$rpw" >> .env
  echo "created role dashboard_reader (APP_DB_DSN in .env)"
fi
psql_ < db/app.sql
psql_ < db/phase1.sql   # AI traffic, run checks, drivers, weekday forecast, keyword trend
psql_ < db/hourly.sql   # hourly GA4 / Search Console tables + app.hour_profile (needs schema app)
psql_ < db/top_nav.sql    # clicks from the top page (job "top_nav")
# Login accounts for the website (auth schema); its own login, AUTH_DB_DSN in .env.
if [[ "$(psql_ -Atc "SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_auth'")" != "1" ]]; then
  apw=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  psql_ -c "CREATE ROLE dashboard_auth LOGIN PASSWORD '$apw' NOSUPERUSER NOCREATEDB NOCREATEROLE"
  printf 'AUTH_DB_DSN=postgresql://dashboard_auth:%s@127.0.0.1:15435/retail_dashboard\n' "$apw" >> .env
  echo "created role dashboard_auth (AUTH_DB_DSN in .env)"
fi
psql_ < db/auth.sql
# Target input (目標設定): its own login that may only call edit.set_targets (EDIT_DB_DSN in .env).
if [[ "$(psql_ -Atc "SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_editor'")" != "1" ]]; then
  epw=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
  psql_ -c "CREATE ROLE dashboard_editor LOGIN PASSWORD '$epw' NOSUPERUSER NOCREATEDB NOCREATEROLE"
  printf 'EDIT_DB_DSN=postgresql://dashboard_editor:%s@127.0.0.1:15435/retail_dashboard\n' "$epw" >> .env
  echo "created role dashboard_editor (EDIT_DB_DSN in .env)"
fi
psql_ < db/targets.sql
psql_ < db/chat.sql
psql_ < db/definitions.sql
psql_ < db/usage.sql
set -a; source .env; set +a
.venv/bin/python load_reference.py
echo "tables: $(psql_ -Atc "SELECT count(*) FROM information_schema.tables WHERE table_schema IN ('meta','dim','src','mart','rule')")"
