-- Editing the definitions on 設定・データ確認 (FR-08, FR-09): channel groups and category (URL) rules.
--
--   edit.set_channel_class(user, channel, class)          チャネルの区分: Organic / Direct / Paid / NULL (全体 only);
--                                                          also marks the channel 確認済み
--   edit.save_area_rule(user, ord, area, pattern, regex)   カテゴリの判定: ord NULL = add a rule, else change that rule
--   edit.delete_area_rule(user, ord)                       カテゴリの判定: remove a rule
--   meta.definition_change                                 the history: who, when, role, what, old → new
--   app.definition_history(limit)                          read by the page
--
-- Each edit function checks the user's role in auth.app_user (editor or admin = 'edit_definitions' in
-- webapp/auth.py), validates the value, and records the change. They are the only write path; the website
-- calls them through dashboard_editor (EDIT_DB_DSN), which may execute them and nothing else.
-- dim.area_url_rule is read live by mart.page_areas(), so a saved rule applies to every screen at once.
--
-- Safe to run again (setup.sh and restore_db.sh run it after targets.sql).

CREATE SCHEMA IF NOT EXISTS edit;

CREATE TABLE IF NOT EXISTS meta.definition_change (
  id          bigserial   PRIMARY KEY,
  changed_at  timestamptz NOT NULL DEFAULT now(),
  changed_by  text        NOT NULL,                 -- login email
  role        text        NOT NULL,                 -- the role at the time of the change
  kind        text        NOT NULL CHECK (kind IN ('channel', 'area_rule')),
  target      text        NOT NULL,                 -- channel name, or the rule number (dim.area_url_rule.ord)
  old_value   jsonb,                                -- NULL = added
  new_value   jsonb                                 -- NULL = deleted
);
CREATE INDEX IF NOT EXISTS definition_change_at_idx ON meta.definition_change (changed_at DESC);
COMMENT ON TABLE meta.definition_change IS 'Edits of チャネルの区分 and カテゴリの判定 on 設定・データ確認: who, when, old → new.';

CREATE OR REPLACE FUNCTION edit._definition_role(p_user text) RETURNS text
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE v_role text;
BEGIN
  SELECT u.role INTO v_role FROM auth.app_user u WHERE u.email = lower(btrim(coalesce(p_user, '')));
  IF v_role IS NULL OR v_role NOT IN ('editor', 'admin', 'sysadmin') THEN
    RAISE EXCEPTION 'this login may not change definitions' USING ERRCODE = '42501';
  END IF;
  RETURN v_role;
END $$;

CREATE OR REPLACE FUNCTION edit.set_channel_class(p_user text, p_channel text, p_class text)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  v_role text := edit._definition_role(p_user);
  v_old  dim.ga4_channel;
BEGIN
  IF p_class IS NOT NULL AND p_class NOT IN ('Organic', 'Direct', 'Paid') THEN
    RAISE EXCEPTION 'unknown channel group' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_old FROM dim.ga4_channel g WHERE g.channel_name = p_channel FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'unknown channel' USING ERRCODE = '22023';
  END IF;
  IF v_old.channel_class IS NOT DISTINCT FROM p_class AND v_old.is_reviewed THEN
    RETURN false;                                   -- nothing to change
  END IF;
  UPDATE dim.ga4_channel SET channel_class = p_class, is_reviewed = true WHERE channel_name = p_channel;
  INSERT INTO meta.definition_change (changed_by, role, kind, target, old_value, new_value)
  VALUES (lower(btrim(p_user)), v_role, 'channel', p_channel,
          jsonb_build_object('channel_class', v_old.channel_class, 'is_reviewed', v_old.is_reviewed),
          jsonb_build_object('channel_class', p_class, 'is_reviewed', true));
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION edit.save_area_rule(p_user text, p_ord integer, p_area text, p_pattern text, p_is_regex boolean)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  v_role    text := edit._definition_role(p_user);
  v_pattern text := btrim(coalesce(p_pattern, ''));
  v_old     dim.area_url_rule;
  v_ord     integer;
BEGIN
  IF p_area IS NULL OR p_area = '全体' OR NOT EXISTS (SELECT 1 FROM dim.site_area a WHERE a.area = p_area) THEN
    RAISE EXCEPTION 'unknown category' USING ERRCODE = '22023';
  END IF;
  IF length(v_pattern) = 0 OR length(v_pattern) > 10000 THEN
    RAISE EXCEPTION 'the pattern must be 1–10000 characters' USING ERRCODE = '22023';
  END IF;
  IF p_is_regex IS NULL THEN
    RAISE EXCEPTION 'say whether the pattern is a regular expression' USING ERRCODE = '22023';
  END IF;
  IF p_is_regex THEN
    BEGIN
      PERFORM '' ~ v_pattern;
    EXCEPTION WHEN invalid_regular_expression THEN
      RAISE EXCEPTION 'not a valid regular expression: %', SQLERRM USING ERRCODE = '22023';
    END;
  END IF;
  IF p_ord IS NULL THEN
    LOCK TABLE dim.area_url_rule IN SHARE ROW EXCLUSIVE MODE;
    SELECT coalesce(max(r.ord), 0) + 1 INTO v_ord FROM dim.area_url_rule r;
    INSERT INTO dim.area_url_rule (ord, area, pattern, is_regex) VALUES (v_ord, p_area, v_pattern, p_is_regex);
  ELSE
    SELECT * INTO v_old FROM dim.area_url_rule r WHERE r.ord = p_ord FOR UPDATE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'unknown rule' USING ERRCODE = '22023';
    END IF;
    IF v_old.area = p_area AND v_old.pattern = v_pattern AND v_old.is_regex = p_is_regex THEN
      RETURN p_ord;                                 -- nothing to change
    END IF;
    v_ord := p_ord;
    UPDATE dim.area_url_rule SET area = p_area, pattern = v_pattern, is_regex = p_is_regex WHERE ord = p_ord;
  END IF;
  INSERT INTO meta.definition_change (changed_by, role, kind, target, old_value, new_value)
  VALUES (lower(btrim(p_user)), v_role, 'area_rule', v_ord::text,
          CASE WHEN p_ord IS NULL THEN NULL
               ELSE jsonb_build_object('area', v_old.area, 'pattern', v_old.pattern, 'is_regex', v_old.is_regex) END,
          jsonb_build_object('area', p_area, 'pattern', v_pattern, 'is_regex', p_is_regex));
  RETURN v_ord;
END $$;

CREATE OR REPLACE FUNCTION edit.delete_area_rule(p_user text, p_ord integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  v_role text := edit._definition_role(p_user);
  v_old  dim.area_url_rule;
BEGIN
  DELETE FROM dim.area_url_rule r WHERE r.ord = p_ord RETURNING * INTO v_old;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'unknown rule' USING ERRCODE = '22023';
  END IF;
  INSERT INTO meta.definition_change (changed_by, role, kind, target, old_value, new_value)
  VALUES (lower(btrim(p_user)), v_role, 'area_rule', p_ord::text,
          jsonb_build_object('area', v_old.area, 'pattern', v_old.pattern, 'is_regex', v_old.is_regex), NULL);
  RETURN true;
END $$;

CREATE OR REPLACE FUNCTION app.definition_history(p_limit integer DEFAULT 100)
RETURNS TABLE (changed_at timestamptz, changed_by text, kind text, target text, old_value jsonb, new_value jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT c.changed_at, c.changed_by, c.kind, c.target, c.old_value, c.new_value
  FROM meta.definition_change c ORDER BY c.id DESC LIMIT least(greatest(coalesce(p_limit, 100), 1), 500)
$$;

-- ───────────────────────── grants ─────────────────────────
REVOKE ALL ON SCHEMA edit FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION edit._definition_role(text), edit.set_channel_class(text, text, text),
  edit.save_area_rule(text, integer, text, text, boolean), edit.delete_area_rule(text, integer),
  app.definition_history(integer) FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_editor') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA edit TO dashboard_editor';
    EXECUTE 'GRANT EXECUTE ON FUNCTION edit.set_channel_class(text, text, text),
             edit.save_area_rule(text, integer, text, text, boolean), edit.delete_area_rule(text, integer)
             TO dashboard_editor';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'GRANT EXECUTE ON FUNCTION app.definition_history(integer) TO dashboard_reader';
  END IF;
END $$;
