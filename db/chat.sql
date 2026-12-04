-- Dashboard AI chat: each logged-in user's conversations (decided 2026-12-03).
--
--   chat.message   one row per question or answer; chat_id groups a conversation; user_email = the login
--
-- Written and read only by the website's login code (dashboard_auth, AUTH_DB_DSN in .env), so the read-only
-- data login dashboard_reader stays read-only. Each request only reads the logged-in user's own rows.
-- Safe to run again (setup.sh and restore_db.sh both run it).

CREATE SCHEMA IF NOT EXISTS chat;

CREATE TABLE IF NOT EXISTS chat.message (
  id          bigserial   PRIMARY KEY,
  user_email  text        NOT NULL CHECK (user_email = lower(user_email)),
  chat_id     uuid        NOT NULL,
  role        text        NOT NULL CHECK (role IN ('user', 'assistant')),
  content     text        NOT NULL,
  meta        jsonb       NOT NULL DEFAULT '{}'::jsonb,   -- answers: data looked up, unverified numbers, model, view
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS message_user_chat ON chat.message (user_email, chat_id, id);
COMMENT ON TABLE chat.message IS 'Dashboard AI chat history per login (questions and AI answers).';

REVOKE ALL ON SCHEMA chat FROM PUBLIC;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_auth') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA chat TO dashboard_auth';
    EXECUTE 'GRANT SELECT, INSERT, DELETE ON chat.message TO dashboard_auth';
    EXECUTE 'GRANT USAGE ON SEQUENCE chat.message_id_seq TO dashboard_auth';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'REVOKE ALL ON SCHEMA chat FROM dashboard_reader';
  END IF;
END $$;
