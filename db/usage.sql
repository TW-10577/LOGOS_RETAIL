-- Dashboard usage tracking (decided 2026-12-04): which screens and tabs people open, how long they actively
-- stay on each, and what they click — to see what users find useful and improve the dashboard.
--
--   usage.event   one row per page view, per ~15 s of active time on a screen, or per click on a button / link
--
-- Written by the website's login code (dashboard_auth, AUTH_DB_DSN), like chat.message; read only by the
-- 利用状況 page, which only the System Admin role (sysadmin) can open. Nothing typed into inputs is recorded.
-- Rows older than 180 days are deleted when the page is opened.
--
--   app.recent_changes(limit)   every logged change in one list (definitions, accounts, targets), for that page
--
-- Safe to run again (setup.sh and restore_db.sh run it after definitions.sql).

CREATE SCHEMA IF NOT EXISTS usage;

CREATE TABLE IF NOT EXISTS usage.event (
  id          bigserial   PRIMARY KEY,
  at          timestamptz NOT NULL DEFAULT now(),
  user_email  text        NOT NULL CHECK (user_email = lower(user_email)),
  session_id  uuid        NOT NULL,                -- one browser tab from page load to close
  kind        text        NOT NULL CHECK (kind IN ('view', 'time', 'action')),
  screen      text        NOT NULL,                -- route: top, a, b, c, chk, targets, usage
  tab         text        NOT NULL DEFAULT '',     -- tab within the screen, if any
  detail      text        NOT NULL DEFAULT '',     -- action: what was clicked (button id / label)
  ms          integer     NOT NULL DEFAULT 0 CHECK (ms BETWEEN 0 AND 600000)   -- time: active milliseconds
);
CREATE INDEX IF NOT EXISTS event_at_idx ON usage.event (at);
CREATE INDEX IF NOT EXISTS event_user_idx ON usage.event (user_email, at);
COMMENT ON TABLE usage.event IS 'Dashboard usage: page views, active time per screen/tab, clicks. Kept 180 days.';

REVOKE ALL ON SCHEMA usage FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_auth') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA usage TO dashboard_auth';
    EXECUTE 'GRANT SELECT, INSERT, DELETE ON usage.event TO dashboard_auth';
    EXECUTE 'GRANT USAGE ON SEQUENCE usage.event_id_seq TO dashboard_auth';
    EXECUTE 'GRANT SELECT ON chat.message TO dashboard_auth';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'REVOKE ALL ON SCHEMA usage FROM dashboard_reader';
  END IF;
END $$;

CREATE OR REPLACE FUNCTION app.role_ja(p_role text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE p_role WHEN 'viewer' THEN '閲覧' WHEN 'analyst' THEN '分析' WHEN 'target_owner' THEN '目標担当'
                     WHEN 'editor' THEN 'レポート編集' WHEN 'admin' THEN '管理者'
                     WHEN 'sysadmin' THEN 'システム管理者' ELSE p_role END
$$;

-- Every logged change, newest first: 定義 (channel groups, category rules), アカウント (roles, users, password
-- reissue), 目標 (target saves). Called only by the 利用状況 endpoint, which allows only the System Admin role.
CREATE OR REPLACE FUNCTION app.recent_changes(p_limit integer DEFAULT 100)
RETURNS TABLE (changed_at timestamptz, changed_by text, area text, what text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT * FROM (
    SELECT c.changed_at, c.changed_by, CASE c.kind WHEN 'channel' THEN 'チャネルの区分' ELSE 'カテゴリの判定' END,
           CASE WHEN c.kind = 'channel'
                THEN c.target || '：' || coalesce(c.old_value->>'channel_class', 'その他') || ' → ' || coalesce(c.new_value->>'channel_class', 'その他')
                WHEN c.old_value IS NULL THEN '追加 ' || (c.new_value->>'area') || '：' || left(c.new_value->>'pattern', 80)
                WHEN c.new_value IS NULL THEN '削除 ' || (c.old_value->>'area') || '：' || left(c.old_value->>'pattern', 80)
                ELSE '変更 ' || (c.new_value->>'area') || '：' || left(c.new_value->>'pattern', 80) END
    FROM meta.definition_change c
    UNION ALL
    SELECT r.changed_at, r.changed_by, 'アカウント',
           r.email || '：' || CASE WHEN r.new_role = 'removed' THEN '削除'
                                   WHEN r.new_role = 'password_reset' THEN 'パスワード再発行'
                                   WHEN r.old_role IS NULL THEN '追加（' || app.role_ja(r.new_role) || '）'
                                   ELSE app.role_ja(r.old_role) || ' → ' || app.role_ja(r.new_role) END
    FROM auth.role_change r
    UNION ALL
    SELECT t.changed_at, t.changed_by, '目標設定', t.area || '：' || t.n_changes || '件 — ' || left(t.reason, 80)
    FROM meta.target_change_set t
  ) x ORDER BY 1 DESC LIMIT least(greatest(coalesce(p_limit, 100), 1), 500)
$$;
REVOKE EXECUTE ON FUNCTION app.recent_changes(integer) FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'GRANT EXECUTE ON FUNCTION app.recent_changes(integer) TO dashboard_reader';
  END IF;
END $$;
