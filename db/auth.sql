-- Dashboard login accounts (decided 2026-12-01: accounts live in the database, not in a file).
--
--   auth.app_user     one row per login: email (lowercase), scrypt hash, session version
--   auth.setting      the secret that signs session cookies (one row, key 'cookie_secret')
--
--   dashboard_auth    login used ONLY by the website's login/signup code (AUTH_DB_DSN in .env):
--                     may read/write the two tables above and nothing else in the database.
--   dashboard_reader  (the read-only data login) gets NO access to this schema.
--
-- Safe to run again (setup.sh and restore_db.sh both run it).

CREATE SCHEMA IF NOT EXISTS auth;

CREATE TABLE IF NOT EXISTS auth.app_user (
  email       text        PRIMARY KEY CHECK (email = lower(email) AND length(email) <= 254),
  pw_hash     text        NOT NULL,                        -- scrypt$N$r$p$salt$key
  ver         integer     NOT NULL DEFAULT 1,              -- +1 on password change: ends that user's sessions
  via         text        NOT NULL DEFAULT 'signup' CHECK (via IN ('signup', 'admin')),
  created_at  timestamptz NOT NULL DEFAULT now(),
  changed_at  timestamptz                                  -- last password change
);
COMMENT ON TABLE auth.app_user IS 'Dashboard logins (website signup or webapp/users.py). Passwords are scrypt hashes only.';

CREATE TABLE IF NOT EXISTS auth.setting (
  key    text PRIMARY KEY,
  value  text NOT NULL
);
-- A new random secret only if none exists yet (changing it ends every session: users.py logout-all).
INSERT INTO auth.setting (key, value)
VALUES ('cookie_secret', encode(sha256((gen_random_uuid()::text || clock_timestamp()::text)::bytea), 'base64'))
ON CONFLICT (key) DO NOTHING;

REVOKE ALL ON SCHEMA auth FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_auth') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA auth TO dashboard_auth';
    EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON auth.app_user TO dashboard_auth';
    EXECUTE 'GRANT SELECT, UPDATE ON auth.setting TO dashboard_auth';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'REVOKE ALL ON SCHEMA auth FROM dashboard_reader';
    EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA auth FROM dashboard_reader';
  END IF;
END $$;
