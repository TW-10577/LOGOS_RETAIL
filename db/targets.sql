-- Target input in the dashboard (requirements FR-13, NFR-03, NFR-04).
--
-- The monthly targets stay in src.target_monthly (the 月次予算 layout: per month × area, ALL sessions / ALL cv /
-- Organic sessions / Direct and Paid session ratio and CVR). Editing them:
--
--   edit.set_targets(user, area, reason, changes)   the ONLY write path. Checks the user's role in auth.app_user,
--                                                   requires a reason, records every old → new value, and rebuilds
--                                                   the daily targets of the months it touched.
--   meta.target_change_set / meta.target_change     the history: who, when, role, reason; each cell old → new
--   mart.rebuild_target_daily(month, area)          the 目標 sheet's daily split, in SQL (same as load_targets.py)
--
--   dashboard_editor   login used only by the website's save call (EDIT_DB_DSN in .env): may execute
--                      edit.set_targets and nothing else. dashboard_reader stays read-only.
--
-- Safe to run again (setup.sh and restore_db.sh run it after auth.sql).

CREATE SCHEMA IF NOT EXISTS edit;

-- ───────────────────────── history ─────────────────────────
CREATE TABLE IF NOT EXISTS meta.target_change_set (
  set_id      bigserial   PRIMARY KEY,
  changed_at  timestamptz NOT NULL DEFAULT now(),
  changed_by  text        NOT NULL,                 -- login email
  role        text        NOT NULL,                 -- the role at the time of the change
  area        text        NOT NULL REFERENCES dim.site_area,
  reason      text        NOT NULL CHECK (length(btrim(reason)) BETWEEN 1 AND 500),
  n_changes   integer     NOT NULL
);
CREATE TABLE IF NOT EXISTS meta.target_change (
  set_id         bigint  NOT NULL REFERENCES meta.target_change_set,
  month_start    date    NOT NULL,
  area           text    NOT NULL,
  channel_class  text    NOT NULL,
  metric         text    NOT NULL,
  old_value      numeric,                           -- NULL = there was no value
  new_value      numeric,                           -- NULL = the value was cleared
  PRIMARY KEY (set_id, month_start, channel_class, metric)
);
CREATE INDEX IF NOT EXISTS target_change_month_idx ON meta.target_change (area, month_start);
COMMENT ON TABLE meta.target_change_set IS 'One save on the 目標設定 screen: who, when, role, reason (NFR-04).';
COMMENT ON TABLE meta.target_change IS 'Each monthly target value changed by a save: old → new.';

-- ───────────────────────── daily split (目標 sheet) ─────────────────────────
-- Same as load_targets.py derive_daily():
--   ALL sessions / ALL cv / Organic sessions = monthly value ÷ days in month
--   Organic cv = daily Organic sessions × (daily ALL cv ÷ daily ALL sessions)
--   Direct / Paid sessions = daily ALL sessions × session ratio;  cv = those sessions × CVR
-- No ALL sessions for the month → no daily targets (the workbook shows "-").
CREATE OR REPLACE FUNCTION mart.ensure_calendar(p_from date, p_to date) RETURNS void
LANGUAGE sql AS $$
  INSERT INTO dim.calendar (d, fiscal_period, fiscal_month, weekday, week_mon_start, week_wed_start, is_weekend)
  SELECT g::date,
         CASE WHEN extract(month FROM g) >= 8 THEN extract(year FROM g) - 1982 ELSE extract(year FROM g) - 1983 END,
         ((extract(month FROM g)::int - 8 + 12) % 12) + 1,
         extract(isodow FROM g),
         g::date - (extract(isodow FROM g)::int - 1),
         g::date - (((extract(isodow FROM g)::int - 3) % 7 + 7) % 7),
         extract(isodow FROM g) >= 6
  FROM generate_series(p_from, p_to, interval '1 day') g
  ON CONFLICT (d) DO NOTHING
$$;

CREATE OR REPLACE FUNCTION mart.rebuild_target_daily(p_month date, p_area text) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
  m_end  date := (p_month + interval '1 month - 1 day')::date;
  n      numeric := extract(day FROM (p_month + interval '1 month - 1 day'));
  s_all  numeric; cv_all numeric; s_org numeric;
  ds     numeric; dcv numeric; dorg numeric;
  rows_n integer;
BEGIN
  DELETE FROM mart.target_daily WHERE area = p_area AND d BETWEEN p_month AND m_end;
  SELECT
    max(value) FILTER (WHERE channel_class = 'ALL' AND metric = 'sessions'),
    max(value) FILTER (WHERE channel_class = 'ALL' AND metric = 'cv'),
    max(value) FILTER (WHERE channel_class = 'Organic' AND metric = 'sessions')
  INTO s_all, cv_all, s_org
  FROM src.target_monthly WHERE month_start = p_month AND area = p_area;
  IF s_all IS NULL THEN RETURN 0; END IF;
  ds := s_all / n; dcv := coalesce(cv_all, 0) / n; dorg := coalesce(s_org, 0) / n;
  PERFORM mart.ensure_calendar(p_month, m_end);
  INSERT INTO mart.target_daily (d, area, channel_class, metric, value, rule_version)
  SELECT g::date, p_area, x.c, x.k, x.v, '目標sheet-2026-11'
  FROM generate_series(p_month, m_end, interval '1 day') g
  CROSS JOIN (
    SELECT 'ALL' AS c, 'sessions' AS k, ds AS v
    UNION ALL SELECT 'ALL', 'cv', dcv
    UNION ALL SELECT 'Organic', 'sessions', dorg
    UNION ALL SELECT 'Organic', 'cv', CASE WHEN ds <> 0 THEN dorg * dcv / ds ELSE 0 END
    UNION ALL SELECT t.channel_class, 'sessions', ds * t.share
      FROM (SELECT channel_class, max(value) FILTER (WHERE metric = 'session_share') AS share
            FROM src.target_monthly WHERE month_start = p_month AND area = p_area AND channel_class IN ('Direct', 'Paid')
            GROUP BY 1) t WHERE t.share IS NOT NULL
    UNION ALL SELECT t.channel_class, 'cv', ds * t.share * coalesce(t.cvr, 0)
      FROM (SELECT channel_class, max(value) FILTER (WHERE metric = 'session_share') AS share,
                   max(value) FILTER (WHERE metric = 'cvr') AS cvr
            FROM src.target_monthly WHERE month_start = p_month AND area = p_area AND channel_class IN ('Direct', 'Paid')
            GROUP BY 1) t WHERE t.share IS NOT NULL
  ) x;
  GET DIAGNOSTICS rows_n = ROW_COUNT;
  RETURN rows_n;
END $$;

-- ───────────────────────── the write path ─────────────────────────
-- p_changes: [{"month": "2026-12-01", "channel_class": "ALL", "metric": "sessions", "value": 5000000}, …]
-- value null = clear that value. Unchanged values are skipped. Returns the change set id (NULL = nothing changed).
CREATE OR REPLACE FUNCTION edit.set_targets(p_user text, p_area text, p_reason text, p_changes jsonb)
RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  v_user  text := lower(btrim(coalesce(p_user, '')));
  v_role  text;
  v_set   bigint;
  v_batch bigint;
  v_old   numeric;
  v_n     integer := 0;
  v_mon   date[] := '{}';
  r       record;
  m       date;
BEGIN
  SELECT u.role INTO v_role FROM auth.app_user u WHERE u.email = v_user;
  IF v_role IS NULL OR v_role NOT IN ('target_owner', 'editor', 'admin', 'sysadmin') THEN
    RAISE EXCEPTION 'this login may not change targets' USING ERRCODE = '42501';
  END IF;
  IF p_reason IS NULL OR length(btrim(p_reason)) = 0 THEN
    RAISE EXCEPTION 'a reason is required' USING ERRCODE = '22023';
  END IF;
  IF length(btrim(p_reason)) > 500 THEN
    RAISE EXCEPTION 'reason is longer than 500 characters' USING ERRCODE = '22023';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM dim.site_area a WHERE a.area = p_area) THEN
    RAISE EXCEPTION 'unknown area %', p_area USING ERRCODE = '22023';
  END IF;
  IF jsonb_typeof(p_changes) IS DISTINCT FROM 'array' OR jsonb_array_length(p_changes) NOT BETWEEN 1 AND 500 THEN
    RAISE EXCEPTION 'changes must be a list of 1–500 values' USING ERRCODE = '22023';
  END IF;

  INSERT INTO meta.target_change_set (changed_by, role, area, reason, n_changes)
  VALUES (v_user, v_role, p_area, btrim(p_reason), 0) RETURNING set_id INTO v_set;
  INSERT INTO meta.import_batch (source_system, file_name, sheet_name, file_sha256, loaded_by, note)
  VALUES ('MANUAL', 'dashboard 目標設定', '目標設定 ' || v_set, 'target-edit-' || v_set, v_user, btrim(p_reason))
  RETURNING batch_id INTO v_batch;

  FOR r IN
    SELECT (e->>'month')::date AS mon, e->>'channel_class' AS cls, e->>'metric' AS met,
           CASE WHEN jsonb_typeof(e->'value') = 'number' THEN (e->>'value')::numeric
                WHEN e->'value' IS NULL OR jsonb_typeof(e->'value') = 'null' THEN NULL
                ELSE 'NaN'::numeric END AS val
    FROM jsonb_array_elements(p_changes) e
  LOOP
    IF r.mon IS NULL OR r.mon <> date_trunc('month', r.mon)::date OR r.mon NOT BETWEEN '2020-08-01' AND '2040-07-01' THEN
      RAISE EXCEPTION 'month must be the 1st of a month: %', r.mon USING ERRCODE = '22023';
    END IF;
    IF (r.cls, r.met) NOT IN (('ALL', 'sessions'), ('ALL', 'cv'), ('Organic', 'sessions'),
                              ('Direct', 'session_share'), ('Direct', 'cvr'), ('Paid', 'session_share'), ('Paid', 'cvr')) THEN
      RAISE EXCEPTION 'not an input item: % %', r.cls, r.met USING ERRCODE = '22023';
    END IF;
    IF r.val = 'NaN'::numeric OR r.val < 0
       OR (r.met IN ('session_share', 'cvr') AND r.val > 1)
       OR (r.met IN ('sessions', 'cv') AND r.val > 1e9) THEN
      RAISE EXCEPTION 'value out of range: % % %', r.cls, r.met, r.val USING ERRCODE = '22023';
    END IF;

    v_old := NULL;
    SELECT t.value INTO v_old FROM src.target_monthly t
    WHERE t.month_start = r.mon AND t.area = p_area AND t.channel_class = r.cls AND t.metric = r.met;
    CONTINUE WHEN v_old IS NOT DISTINCT FROM r.val;

    IF r.val IS NULL THEN
      DELETE FROM src.target_monthly t
      WHERE t.month_start = r.mon AND t.area = p_area AND t.channel_class = r.cls AND t.metric = r.met;
    ELSE
      INSERT INTO src.target_monthly (batch_id, month_start, area, channel_class, metric, value)
      VALUES (v_batch, r.mon, p_area, r.cls, r.met, r.val)
      ON CONFLICT (month_start, area, channel_class, metric)
      DO UPDATE SET value = EXCLUDED.value, batch_id = EXCLUDED.batch_id;
    END IF;
    INSERT INTO meta.target_change (set_id, month_start, area, channel_class, metric, old_value, new_value)
    VALUES (v_set, r.mon, p_area, r.cls, r.met, v_old, r.val);
    v_n := v_n + 1;
    IF NOT r.mon = ANY (v_mon) THEN v_mon := v_mon || r.mon; END IF;
  END LOOP;

  IF v_n = 0 THEN                       -- nothing differed: leave no empty change set behind
    DELETE FROM meta.target_change_set s WHERE s.set_id = v_set;
    DELETE FROM meta.import_batch b WHERE b.batch_id = v_batch;
    RETURN NULL;
  END IF;
  UPDATE meta.target_change_set s SET n_changes = v_n WHERE s.set_id = v_set;
  UPDATE meta.import_batch b SET row_count = v_n,
         period_from = (SELECT min(x) FROM unnest(v_mon) x),
         period_to = (SELECT (max(x) + interval '1 month - 1 day')::date FROM unnest(v_mon) x)
  WHERE b.batch_id = v_batch;
  FOREACH m IN ARRAY v_mon LOOP
    PERFORM mart.rebuild_target_daily(m, p_area);
  END LOOP;
  RETURN v_set;
END $$;

-- ───────────────────────── read side (dashboard_reader) ─────────────────────────
-- Monthly input values of one 期 (fiscal period: 44 = 2026-08 … 2027-07), with the last change per value.
CREATE OR REPLACE FUNCTION app.targets_monthly(p_area text, p_fy int)
RETURNS TABLE (month_start date, channel_class text, metric text, value numeric,
               changed_at timestamptz, changed_by text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH r AS (SELECT make_date(p_fy + 1982, 8, 1) AS f, make_date(p_fy + 1983, 7, 1) AS t)
  SELECT t.month_start, t.channel_class, t.metric, t.value, lc.changed_at, lc.changed_by
  FROM r JOIN src.target_monthly t ON t.area = p_area AND t.month_start BETWEEN r.f AND r.t
  LEFT JOIN LATERAL (
    SELECT s.changed_at, s.changed_by FROM meta.target_change c JOIN meta.target_change_set s USING (set_id)
    WHERE c.area = t.area AND c.month_start = t.month_start AND c.channel_class = t.channel_class AND c.metric = t.metric
    ORDER BY s.changed_at DESC LIMIT 1) lc ON true
  ORDER BY t.month_start, t.channel_class, t.metric
$$;

-- Change history (newest first). p_fy NULL = every 期.
CREATE OR REPLACE FUNCTION app.target_history(p_area text, p_fy int DEFAULT NULL, p_limit int DEFAULT 200)
RETURNS TABLE (set_id bigint, changed_at timestamptz, changed_by text, role text, reason text,
               month_start date, channel_class text, metric text, old_value numeric, new_value numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT s.set_id, s.changed_at, s.changed_by, s.role, s.reason,
         c.month_start, c.channel_class, c.metric, c.old_value, c.new_value
  FROM meta.target_change_set s JOIN meta.target_change c USING (set_id)
  WHERE s.area = p_area
    AND (p_fy IS NULL OR c.month_start BETWEEN make_date(p_fy + 1982, 8, 1) AND make_date(p_fy + 1983, 7, 1))
  ORDER BY s.changed_at DESC, c.month_start,
           array_position(ARRAY['ALL', 'Organic', 'Direct', 'Paid'], c.channel_class), c.metric
  LIMIT greatest(1, least(p_limit, 1000))
$$;

-- Where the starting values came from (the last load of 月次予算 from the workbook).
CREATE OR REPLACE FUNCTION app.target_source()
RETURNS TABLE (file_name text, loaded_at timestamptz, period_from date, period_to date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT b.file_name, b.loaded_at, b.period_from, b.period_to FROM meta.import_batch b
  WHERE b.sheet_name = '月次予算' ORDER BY b.loaded_at DESC LIMIT 1
$$;

-- ───────────────────────── grants ─────────────────────────
REVOKE ALL ON SCHEMA edit FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION edit.set_targets(text, text, text, jsonb) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION app.targets_monthly(text, int), app.target_history(text, int, int), app.target_source() FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_editor') THEN
    EXECUTE 'GRANT USAGE ON SCHEMA edit TO dashboard_editor';
    EXECUTE 'GRANT EXECUTE ON FUNCTION edit.set_targets(text, text, text, jsonb) TO dashboard_editor';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'GRANT EXECUTE ON FUNCTION app.targets_monthly(text, int), app.target_history(text, int, int), app.target_source() TO dashboard_reader';
    EXECUTE 'REVOKE ALL ON SCHEMA edit FROM dashboard_reader';
  END IF;
END $$;
