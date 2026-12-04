-- Dashboard login accounts (decided 2026-12-01: accounts live in the database, not in a file).
--
--   auth.app_user     one row per login: email (lowercase), scrypt hash, session version
--   auth.setting      the secret that signs session cookies (one row, key 'cookie_secret')
--   auth.revoked_session  cookies ended by logging out, until they would have expired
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
-- Roles (requirements §3 / NFR-03). New accounts can only view; an admin raises them
-- (webapp/users.py role EMAIL ROLE, or the 設定・データ確認 page).
--   viewer        閲覧          read every screen
--   analyst       分析          + annotate (SEO推進課)
--   target_owner  目標担当      + enter / revise monthly targets (小和口様)
--   editor        レポート編集  + targets and definitions: channel mapping, category rules (小野様)
--   admin         管理者        everything, and gives roles (LOGOS team)
--   sysadmin      システム管理者 the development team: everything + the 利用状況 (usage) page; only a sysadmin
--                               gives or removes it (2026-12-04)
ALTER TABLE auth.app_user ADD COLUMN IF NOT EXISTS role text NOT NULL DEFAULT 'viewer';
DO $$
BEGIN
  -- re-created each run so a new role (sysadmin, 2026-12-04) reaches existing databases
  ALTER TABLE auth.app_user DROP CONSTRAINT IF EXISTS app_user_role_check;
  ALTER TABLE auth.app_user ADD CONSTRAINT app_user_role_check
    CHECK (role IN ('viewer', 'analyst', 'target_owner', 'editor', 'admin', 'sysadmin'));
END $$;

-- Who gave which role to whom.
CREATE TABLE IF NOT EXISTS auth.role_change (
  change_id   bigserial   PRIMARY KEY,
  changed_at  timestamptz NOT NULL DEFAULT now(),
  changed_by  text        NOT NULL,                        -- admin email, or 'users.py'
  email       text        NOT NULL,
  old_role    text,
  new_role    text        NOT NULL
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

-- Sessions ended by logging out (2026-12-03). A cookie is signed, not stored, so logging out records its
-- signature here and every request checks it; rows are useless after expires_at and are deleted then.
CREATE TABLE IF NOT EXISTS auth.revoked_session (
  sig         text        PRIMARY KEY,                     -- the cookie's HMAC signature
  expires_at  timestamptz NOT NULL                         -- when the cookie would have expired anyway
);

REVOKE ALL ON SCHEMA auth FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_auth') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA auth TO dashboard_auth';
    EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON auth.app_user TO dashboard_auth';
    EXECUTE 'GRANT SELECT, UPDATE ON auth.setting TO dashboard_auth';
    EXECUTE 'GRANT SELECT, INSERT ON auth.role_change TO dashboard_auth';
    EXECUTE 'GRANT USAGE ON SEQUENCE auth.role_change_change_id_seq TO dashboard_auth';
    EXECUTE 'GRANT SELECT, INSERT, DELETE ON auth.revoked_session TO dashboard_auth';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'REVOKE ALL ON SCHEMA auth FROM dashboard_reader';
    EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA auth FROM dashboard_reader';
  END IF;
END $$;
