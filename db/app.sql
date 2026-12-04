-- The read layer for screens A, B and C.  Safe to run again.
--
--   app.setting          open decisions as one-row settings (the screens follow them)
--   app.*  functions     one per screen block, fixed column names — the frontend reads ONLY these
--   dashboard_reader     read-only login for the API: may call app.*, cannot see src / mart / dim
--
-- Every app function is SECURITY DEFINER with a fixed search_path, so the reader needs no rights
-- on the tables underneath. Names below are always schema-qualified.

CREATE SCHEMA IF NOT EXISTS app;

-- ───────────────────────── settings ─────────────────────────
CREATE TABLE IF NOT EXISTS app.setting (
    key         text PRIMARY KEY,
    value       text NOT NULL,
    allowed     text[],                    -- NULL = free value
    note        text NOT NULL,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
INSERT INTO app.setting (key, value, allowed, note) VALUES
  ('yoy_rule_daily', 'same_date', ARRAY['same_date', 'same_weekday'],
   '日次の昨年対比: same_date = 前年の同じ日付（日次シート）、same_weekday = 364日前・同じ曜日（週次シートと同じ）。SEO責任者の回答待ち'),
  ('compare_default', 'ly', ARRAY['ly', 'prev'],
   'B画面の初期比較: ly = 前年同週、prev = 前週'),
  ('keyword_flat_range', '0.3', NULL,
   'キーワード順位の変化がこの幅未満なら「横ばい」（暫定）'),
  ('paid_target_on_hold', 'true', ARRAY['true', 'false'],
   'Paid の目標は区分が実績と合わないため判定保留（〇△×の代わりに ⚠）。確認後 false'),
  ('mark_good', '1.0', NULL, '〇 の下限（目標対比）。QA No.3'),
  ('mark_caution', '0.9', NULL, '△ の下限（目標対比）。これ未満は ×。QA No.3')
ON CONFLICT (key) DO NOTHING;

-- Change a setting (owner only). The CVR threshold unit lives in rule.condition, so it is
-- changed there through the same call: key 'seo2_unit', value 'relative' or 'points'.
CREATE OR REPLACE FUNCTION app.set_setting(p_key text, p_value text) RETURNS text
LANGUAGE plpgsql AS $$
DECLARE a text[];
BEGIN
  IF p_key = 'seo2_unit' THEN
    IF p_value NOT IN ('relative', 'points') THEN RAISE EXCEPTION 'seo2_unit must be relative or points'; END IF;
    UPDATE rule.condition SET unit = p_value
     WHERE rule_code = 'SEO2' AND valid_from = (SELECT max(valid_from) FROM rule.condition WHERE rule_code = 'SEO2');
    RETURN 'rule.condition SEO2 unit = ' || p_value;
  END IF;
  SELECT allowed INTO a FROM app.setting WHERE key = p_key;
  IF NOT FOUND THEN RAISE EXCEPTION 'unknown setting %', p_key; END IF;
  IF a IS NOT NULL AND NOT p_value = ANY (a) THEN RAISE EXCEPTION '% must be one of %', p_key, a; END IF;
  UPDATE app.setting SET value = p_value, updated_at = now() WHERE key = p_key;
  RETURN p_key || ' = ' || p_value;
END $$;

CREATE OR REPLACE FUNCTION app.get(p_key text) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT value FROM app.setting WHERE key = p_key
$$;

-- 〇 / △ / × from an achievement ratio (QA No.3); '⚠' when the target is on hold.
CREATE OR REPLACE FUNCTION app.mark(ratio numeric, on_hold boolean DEFAULT false) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT CASE WHEN ratio IS NULL THEN NULL
              WHEN on_hold THEN '⚠'
              WHEN ratio >= app.get('mark_good')::numeric THEN '〇'
              WHEN ratio >= app.get('mark_caution')::numeric THEN '△'
              ELSE '×' END
$$;

-- What the screens show as settings (read-only for the API).
CREATE OR REPLACE FUNCTION app.settings()
RETURNS TABLE (key text, value text, note text, updated_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT key, value, note, updated_at FROM app.setting
  UNION ALL
  SELECT 'seo_rule_' || rule_code, threshold || ' ' || unit || CASE WHEN is_provisional THEN '（暫定）' ELSE '' END,
         '判断条件の閾値（rule.condition）', NULL
  FROM (SELECT DISTINCT ON (rule_code) * FROM rule.condition WHERE rule_code LIKE 'SEO%'
        ORDER BY rule_code, valid_from DESC) c
$$;

-- ───────────────────────── common: data freshness (as-of labels on every screen) ─────────────────────────
CREATE OR REPLACE FUNCTION app.data_freshness()
RETURNS TABLE (source text, label_ja text, last_date date, loaded_at timestamptz, note text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT 'ga4', 'GA4', (SELECT max(d) FROM src.ga4_area_total_daily),
         (SELECT max(loaded_at) FROM meta.import_batch WHERE source_system = 'GA4'), '直近3日は毎日取り直し'
  UNION ALL
  SELECT 'gsc', 'Search Console', (SELECT max(d) FROM src.gsc_site_daily),
         (SELECT max(loaded_at) FROM meta.import_batch WHERE source_system = 'GSC'), '2〜3日遅れ・日付は米国太平洋時間'
  UNION ALL
  SELECT 'rank', '定点（順位ツール）', (SELECT max(d) FROM src.rank_check_daily),
         (SELECT max(loaded_at) FROM meta.import_batch WHERE source_system = 'RANK_TOOL'), '注力KW集計から読込'
  UNION ALL
  SELECT 'target', '目標（月次予算）', (SELECT max(d) FROM mart.target_daily),
         (SELECT max(loaded_at) FROM meta.import_batch WHERE sheet_name = '月次予算'), '通販5カテゴリ集計 › 月次予算'
  UNION ALL
  SELECT 'inspection', 'URL検査', (SELECT max(inspected_at)::date FROM src.gsc_url_inspection),
         (SELECT max(inspected_at) FROM src.gsc_url_inspection), '毎週・クリック減の上位ページ'
$$;

-- ───────────────────────── Screen A ─────────────────────────
-- A-1/A-2: KPI cards and channel table. p_grain = 'day' | 'week' | 'month'; p_start = that day /
-- the Monday / the 1st. One row per channel class (ALL, Organic, Direct, Paid, Other).
CREATE OR REPLACE FUNCTION app.a_channels(p_grain text, p_start date, p_area text DEFAULT '全体')
RETURNS TABLE (channel_class text, sessions bigint, cv bigint, cvr numeric,
               target_sessions numeric, target_cv numeric, target_cvr numeric,
               ach_sessions numeric, ach_cv numeric, mark_sessions text, mark_cv text,
               ly_sessions bigint, ly_cv bigint, yoy_sessions numeric, yoy_cv numeric, ly_rule text,
               prev_sessions bigint, prev_cv bigint, wow_sessions numeric, wow_cv numeric,
               share_sessions numeric, share_cv numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH base AS (
    SELECT v.channel_class, v.sessions::bigint AS s, v.cv::bigint AS c, v.target_sessions AS ts, v.target_cv AS tc,
           (CASE WHEN app.get('yoy_rule_daily') = 'same_weekday' THEN v.ly_wday_sessions ELSE v.ly_date_sessions END)::bigint AS ls,
           (CASE WHEN app.get('yoy_rule_daily') = 'same_weekday' THEN v.ly_wday_cv ELSE v.ly_date_cv END)::bigint AS lc,
           app.get('yoy_rule_daily') AS rule,
           p.sessions::bigint AS ps, p.cv::bigint AS pc, v.share_sessions AS shs, v.share_cv AS shc
    FROM mart.v_a_daily v
    LEFT JOIN mart.v_a_daily p ON p.d = v.d - 1 AND p.area = v.area AND p.channel_class = v.channel_class
    WHERE p_grain = 'day' AND v.d = p_start AND v.area = p_area
    UNION ALL
    SELECT w.channel_class, w.sessions, w.cv, w.target_sessions, w.target_cv, w.ly_sessions, w.ly_cv,
           'same_weekday', w.prev_sessions, w.prev_cv, w.share_sessions, w.share_cv
    FROM mart.v_a_weekly w WHERE p_grain = 'week' AND w.week_start = p_start AND w.area = p_area
    UNION ALL
    SELECT m.channel_class, m.sessions, m.cv, m.target_sessions, m.target_cv, m.ly_sessions, m.ly_cv,
           'same_month', pm.sessions, pm.cv, m.share_sessions, m.share_cv
    FROM mart.v_a_monthly m
    LEFT JOIN mart.v_a_monthly pm ON pm.month_start = (m.month_start - interval '1 month')::date
                                 AND pm.area = m.area AND pm.channel_class = m.channel_class
    WHERE p_grain = 'month' AND m.month_start = p_start AND m.area = p_area)
  SELECT channel_class, s, c, c::numeric / NULLIF(s, 0),
         ts, tc, tc / NULLIF(ts, 0),
         s / NULLIF(ts, 0), c / NULLIF(tc, 0),
         app.mark(s / NULLIF(ts, 0), channel_class = 'Paid' AND app.get('paid_target_on_hold') = 'true'),
         app.mark(c / NULLIF(tc, 0), channel_class = 'Paid' AND app.get('paid_target_on_hold') = 'true'),
         ls, lc, s::numeric / NULLIF(ls, 0), c::numeric / NULLIF(lc, 0), rule,
         ps, pc, s::numeric / NULLIF(ps, 0) - 1, c::numeric / NULLIF(pc, 0) - 1,
         shs, shc
  FROM base
  ORDER BY array_position(ARRAY['ALL', 'Organic', 'Direct', 'Paid', 'Other'], channel_class)
$$;

-- A-3: daily trend for one channel between two dates: actual, target, last year (per setting).
CREATE OR REPLACE FUNCTION app.a_trend(p_from date, p_to date, p_channel text DEFAULT 'Organic', p_area text DEFAULT '全体')
RETURNS TABLE (d date, sessions bigint, cv bigint, target_sessions numeric, target_cv numeric,
               ly_sessions bigint, ly_cv bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT v.d, v.sessions::bigint, v.cv::bigint, v.target_sessions, v.target_cv,
         (CASE WHEN app.get('yoy_rule_daily') = 'same_weekday' THEN v.ly_wday_sessions ELSE v.ly_date_sessions END)::bigint,
         (CASE WHEN app.get('yoy_rule_daily') = 'same_weekday' THEN v.ly_wday_cv ELSE v.ly_date_cv END)::bigint
  FROM mart.v_a_daily v
  WHERE v.area = p_area AND v.channel_class = p_channel AND v.d BETWEEN p_from AND p_to
  ORDER BY v.d
$$;

-- A-4: month-end forecast (進捗確認).
CREATE OR REPLACE FUNCTION app.a_forecast(p_asof date, p_area text DEFAULT '全体')
RETURNS TABLE (channel_class text, month_target numeric, target_to_date numeric, actual_to_date numeric,
               progress numeric, landing numeric, landing_vs_target numeric, mark text,
               gap numeric, days_left int, extra_per_day numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT f.channel_class, f.month_target, f.target_to_date, f.actual_to_date, f.progress, f.landing,
         f.landing / NULLIF(f.month_target, 0),
         app.mark(f.landing / NULLIF(f.month_target, 0), f.channel_class = 'Paid' AND app.get('paid_target_on_hold') = 'true'),
         f.gap, f.days_left, f.per_day
  FROM mart.a_forecast(p_asof, p_area) f
  ORDER BY array_position(ARRAY['Organic', 'ALL', 'Paid', 'Direct'], f.channel_class)
$$;

-- A-5: 44期 progress (year to date, current half, full year).
CREATE OR REPLACE FUNCTION app.a_fy_progress(p_asof date, p_area text DEFAULT '全体')
RETURNS TABLE (channel_class text, metric text, ytd_actual numeric, ytd_target numeric, ach numeric, mark text,
               half_label text, half_target numeric, half_used numeric, year_target numeric, year_used numeric,
               days_elapsed int, half_days int, year_days int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT p.channel_class, p.metric, p.ytd_actual, p.ytd_target, p.ytd_actual / NULLIF(p.ytd_target, 0),
         app.mark(p.ytd_actual / NULLIF(p.ytd_target, 0)),
         p.half_label, p.half_target, p.ytd_actual / NULLIF(p.half_target, 0),
         p.year_target, p.ytd_actual / NULLIF(p.year_target, 0),
         p.days_elapsed, p.half_days, p.year_days
  FROM mart.a_fy_progress(p_asof, p_area) p
$$;

-- A-6: rules ① and ② for a Monday–Sunday week, with the comment in the SEO team's wording.
CREATE OR REPLACE FUNCTION app.a_rules(p_week date, p_area text DEFAULT '全体')
RETURNS TABLE (rule_code text, label_ja text, threshold numeric, unit text, is_provisional boolean,
               prev_value numeric, curr_value numeric, change_rel numeric, change_pts numeric, fired boolean,
               finding text, comment_ja text, d_organic bigint, d_paid bigint, d_direct bigint, d_other bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT r.rule_code,
         CASE r.rule_code WHEN 'SEO1' THEN '① 集客状況' ELSE '② 購入効率' END,
         r.threshold, r.unit, r.is_provisional, r.prev_value, r.curr_value, r.change_rel, r.change_pts, r.fired,
         r.finding,
         CASE r.finding
           WHEN 'none' THEN '閾値内（対応不要）'
           WHEN 'increase' THEN '増加（増加時の対応は確認中）'
           WHEN 'organic_down' THEN 'オーガニック減が主因 → SEO担当へFB'
           WHEN 'paid_down' THEN '広告流入減が主因 → 広告担当へFB'
           WHEN 'both_down_organic_primary' THEN '両方減少：減少寄与の大きいオーガニックを主因として報告'
           WHEN 'both_down_paid_primary' THEN '両方減少：減少寄与の大きい広告を主因として報告'
           WHEN 'other_down' THEN '減少（オーガニック・広告以外が主因）'
           WHEN 'traffic_quality' THEN 'セッション増＋CV横ばい/減 → 流入の質を確認'
           WHEN 'product_page_side' THEN 'セッション横ばい＋CVR減 → 商品・価格・ページ側を確認'
           WHEN 'improvement' THEN 'CVR・セッションとも増 → 改善要因を確認'
           ELSE '判断表の分岐に該当なし（例：セッション横ばい＋CVR増）→ 担当者が確認' END,
         r.d_organic, r.d_paid, r.d_direct, r.d_other
  FROM mart.seo_rules(p_week, p_area) r
$$;

-- ───────────────────────── Screen B ─────────────────────────
-- p_compare NULL = the compare_default setting.
CREATE OR REPLACE FUNCTION app.b_search_totals(p_week date, p_compare text DEFAULT NULL)
RETURNS TABLE (period text, clicks bigint, impressions bigint, ctr numeric, avg_position numeric, days int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT * FROM mart.b_search_totals(p_week, coalesce(p_compare, app.get('compare_default')))
$$;

CREATE OR REPLACE FUNCTION app.b_brand(p_week date, p_compare text DEFAULT NULL)
RETURNS TABLE (segment text, clicks_cur bigint, clicks_cmp bigint, impr_cur bigint, impr_cmp bigint,
               pos_cur numeric, pos_cmp numeric, unattributed_clicks_cur bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH b AS (SELECT * FROM mart.b_brand(p_week, coalesce(p_compare, app.get('compare_default')))),
       t AS (SELECT clicks FROM mart.b_search_totals(p_week, coalesce(p_compare, app.get('compare_default'))) WHERE period = 'current')
  SELECT CASE WHEN b.is_brand THEN 'brand' ELSE 'non_brand' END, b.clicks_cur, b.clicks_cmp, b.impr_cur, b.impr_cmp,
         b.pos_cur, b.pos_cmp,
         (SELECT t.clicks FROM t) - (SELECT sum(clicks_cur) FROM b)::bigint     -- anonymised queries
  FROM b ORDER BY b.is_brand DESC
$$;

DROP FUNCTION IF EXISTS app.b_pages(date, text, int);
CREATE OR REPLACE FUNCTION app.b_pages(p_week date, p_compare text DEFAULT NULL, p_limit int DEFAULT 50)
RETURNS TABLE (page text, path text, areas text, clicks_cmp bigint, clicks_cur bigint, click_change bigint,
               impr_cmp bigint, impr_cur bigint, pos_cmp numeric, pos_cur numeric,
               ga4_organic_cmp bigint, ga4_organic_cur bigint, possible_new_url text, new_url_clicks bigint,
               index_verdict text, coverage_state text, google_canonical text, last_crawl date, inspected_at timestamptz,
               status text, moved_to text, moved_to_clicks_cur bigint,
               first_seen date, last_seen date, moved_to_first_seen date, archive_start date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  -- Timeline from OUR archive (Search Console keeps 16 months; ours starts at archive_start):
  -- first_seen / last_seen = first and last week the page had impressions in Google;
  -- moved_to_first_seen = first week the moved-to URL had impressions (≈ when the move happened).
  -- The inspection columns are the page's status on inspected_at (today's status, not that week's).
  -- status: 'moved' = Google's canonical is another URL (redirect); 'indexed' = in Google normally;
  -- 'problem' = inspected but not indexed; 'unknown' = not inspected. moved_to_clicks_cur = clicks the
  -- target URL (or, without inspection, a same-file-name URL) received this week.
  SELECT b.page, regexp_replace(b.page, '^https?://[^/]+', ''), b.areas, b.clicks_cmp, b.clicks_cur, b.click_change,
         b.impr_cmp, b.impr_cur, b.pos_cmp, b.pos_cur, b.ga4_organic_cmp, b.ga4_organic_cur,
         b.possible_new_url, b.new_url_clicks,
         i.verdict, i.coverage_state, i.google_canonical, i.last_crawl_time::date, i.inspected_at,
         CASE WHEN i.url IS NULL THEN 'unknown'
              WHEN i.google_canonical IS NOT NULL AND i.google_canonical <> b.page THEN 'moved'
              WHEN i.verdict = 'PASS' THEN 'indexed'
              ELSE 'problem' END,
         CASE WHEN i.google_canonical IS NOT NULL AND i.google_canonical <> b.page THEN i.google_canonical
              ELSE b.possible_new_url END,
         CASE WHEN i.google_canonical IS NOT NULL AND i.google_canonical <> b.page
              THEN (SELECT w.clicks FROM mart.gsc_page_weekly w WHERE w.week_start = p_week AND w.page = i.google_canonical)
              ELSE b.new_url_clicks END,
         (SELECT min(w.week_start) FROM mart.gsc_page_weekly w WHERE w.page = b.page AND w.impressions > 0),
         (SELECT max(w.week_start) FROM mart.gsc_page_weekly w WHERE w.page = b.page AND w.impressions > 0),
         (SELECT min(w.week_start) FROM mart.gsc_page_weekly w
           WHERE w.impressions > 0 AND w.page = CASE WHEN i.google_canonical IS NOT NULL AND i.google_canonical <> b.page
                                                     THEN i.google_canonical ELSE b.possible_new_url END),
         (SELECT min(week_start) FROM mart.gsc_page_weekly)
  FROM mart.b_pages(p_week, coalesce(p_compare, app.get('compare_default')), p_limit) b
  LEFT JOIN mart.v_url_inspection_latest i ON i.url = b.page
  ORDER BY b.click_change, b.clicks_cmp DESC, b.page
$$;

CREATE OR REPLACE FUNCTION app.b_page_queries(p_page text, p_week date, p_compare text DEFAULT NULL, p_limit int DEFAULT 30)
RETURNS TABLE (query text, is_brand boolean, clicks_cmp bigint, clicks_cur bigint, pos_cmp numeric, pos_cur numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT * FROM mart.b_page_queries(p_page, p_week, coalesce(p_compare, app.get('compare_default')), p_limit)
$$;

-- Events to mark on charts (Google updates, page changes) in a date range.
CREATE OR REPLACE FUNCTION app.events(p_from date, p_to date)
RETURNS TABLE (d date, event_type text, scope text, description text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT d, event_type, scope, description FROM src.event_log WHERE d BETWEEN p_from AND p_to ORDER BY d
$$;

-- ───────────────────────── Screen C ─────────────────────────
-- C-1: rank list. p_grain = 'week' (Monday) | 'month' (1st); p_team NULL = both.
CREATE OR REPLACE FUNCTION app.c_keywords(p_grain text, p_start date, p_team text DEFAULT NULL)
RETURNS TABLE (keyword_id int, keyword text, team text, avg_position numeric, prev_position numeric, change numeric,
               movement text, clicks bigint, impressions bigint, ctr numeric, position_method text,
               rank_self numeric, rank_mouse numeric, target_rank numeric, target_status text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH k AS (
    SELECT keyword_id, keyword, team, position, prev_position, change, clicks, impressions, ctr, position_method,
           rank_self, rank_mouse, target_rank, target_status
    FROM mart.v_keyword_weekly WHERE p_grain = 'week' AND period_start = p_start
    UNION ALL
    SELECT keyword_id, keyword, team, position, prev_position, change, clicks, impressions, ctr, position_method,
           rank_self, rank_mouse, target_rank, target_status
    FROM mart.v_keyword_monthly WHERE p_grain = 'month' AND period_start = p_start)
  SELECT k.keyword_id, k.keyword, k.team, k.position, k.prev_position, k.change,
         CASE WHEN k.change IS NULL THEN NULL
              WHEN k.change >= app.get('keyword_flat_range')::numeric THEN 'up'
              WHEN k.change <= -app.get('keyword_flat_range')::numeric THEN 'down'
              ELSE 'flat' END,
         k.clicks, k.impressions, k.ctr, k.position_method, k.rank_self, k.rank_mouse, k.target_rank, k.target_status
  FROM k
  WHERE p_team IS NULL OR k.team = p_team
  ORDER BY k.keyword_id
$$;

-- C-2: trend of one keyword.
CREATE OR REPLACE FUNCTION app.c_keyword_trend(p_keyword_id int, p_grain text, p_from date, p_to date)
RETURNS TABLE (period_start date, avg_position numeric, position_method text, rank_self numeric, rank_mouse numeric,
               clicks bigint, impressions bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT period_start, position, position_method, rank_self, rank_mouse, clicks, impressions
  FROM mart.v_keyword_weekly WHERE p_grain = 'week' AND keyword_id = p_keyword_id AND period_start BETWEEN p_from AND p_to
  UNION ALL
  SELECT period_start, position, position_method, rank_self, rank_mouse, clicks, impressions
  FROM mart.v_keyword_monthly WHERE p_grain = 'month' AND keyword_id = p_keyword_id AND period_start BETWEEN p_from AND p_to
  UNION ALL
  SELECT d, position, 'daily', rank_self, rank_mouse, clicks, impressions
  FROM mart.v_keyword_daily WHERE p_grain = 'day' AND keyword_id = p_keyword_id AND d BETWEEN p_from AND p_to
  ORDER BY 1
$$;

-- Top page box: up / down / flat per team (flat range from the setting).
CREATE OR REPLACE FUNCTION app.c_movers(p_week date)
RETURNS TABLE (team text, up bigint, down bigint, flat bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT * FROM mart.keyword_movers(p_week, NULL, app.get('keyword_flat_range')::numeric) ORDER BY team DESC
$$;

-- ───────────────────────── read-only role ─────────────────────────
-- The login role itself (with its password) is created by scripts/setup.sh; this grants it app only.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'REVOKE ALL ON SCHEMA meta, dim, src, mart, rule FROM dashboard_reader';
    EXECUTE 'GRANT USAGE ON SCHEMA app TO dashboard_reader';
    EXECUTE 'REVOKE ALL ON ALL TABLES IN SCHEMA app FROM dashboard_reader';
    EXECUTE 'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA app TO dashboard_reader';
    EXECUTE 'REVOKE EXECUTE ON FUNCTION app.set_setting(text, text) FROM dashboard_reader';
  END IF;
END $$;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA app TO dashboard_reader';
    EXECUTE 'REVOKE EXECUTE ON FUNCTION app.set_setting(text, text) FROM dashboard_reader';
  END IF;
END $$;

-- B-6: monthly trend of the whole Search Console history: site totals and brand / non-brand.
-- days = days loaded in the month (a partial month shows fewer); *_ly = same month a year earlier.
CREATE OR REPLACE FUNCTION app.b_monthly_trend()
RETURNS TABLE (month_start date, days int, days_in_month int,
               clicks bigint, impressions bigint, ctr numeric, avg_position numeric,
               brand_clicks bigint, brand_impr bigint, brand_ctr numeric,
               nonbrand_clicks bigint, nonbrand_impr bigint, nonbrand_ctr numeric, nonbrand_position numeric,
               clicks_ly bigint, nonbrand_clicks_ly bigint, brand_impr_ly bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH s AS (
    SELECT date_trunc('month', d)::date AS m, count(*)::int AS days, sum(clicks) AS clicks, sum(impressions) AS impr,
           sum(position * impressions) / NULLIF(sum(impressions), 0) AS pos
    FROM src.gsc_site_daily GROUP BY 1),
  b AS (
    SELECT date_trunc('month', d)::date AS m,
           sum(clicks) FILTER (WHERE is_brand) AS bc, sum(impressions) FILTER (WHERE is_brand) AS bi,
           sum(clicks) FILTER (WHERE NOT is_brand) AS nc, sum(impressions) FILTER (WHERE NOT is_brand) AS ni,
           sum(pos_x_impr) FILTER (WHERE NOT is_brand) / NULLIF(sum(impressions) FILTER (WHERE NOT is_brand), 0) AS npos
    FROM mart.gsc_brand_daily GROUP BY 1),
  j AS (SELECT s.*, b.bc, b.bi, b.nc, b.ni, b.npos FROM s LEFT JOIN b USING (m))
  SELECT j.m, j.days, extract(day FROM (j.m + interval '1 month - 1 day'))::int,
         j.clicks, j.impr, j.clicks::numeric / NULLIF(j.impr, 0), j.pos,
         j.bc, j.bi, j.bc::numeric / NULLIF(j.bi, 0),
         j.nc, j.ni, j.nc::numeric / NULLIF(j.ni, 0), j.npos,
         ly.clicks, ly.nc, ly.bi
  FROM j LEFT JOIN j ly ON ly.m = (j.m - interval '1 year')::date AND ly.days = j.days
  ORDER BY j.m
$$;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    REVOKE EXECUTE ON FUNCTION app.b_monthly_trend() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION app.b_monthly_trend() TO dashboard_reader;
  END IF;
END $$;

-- A, custom range (期間指定): the same columns as a_channels, for any from–to range.
--   last year = the same range 364 days earlier (same weekdays, as 週次); previous = the range of the
--   same length just before. A target is shown only when every day in the range has one (44期 onward).
CREATE OR REPLACE FUNCTION app.a_range(p_from date, p_to date, p_area text DEFAULT '全体')
RETURNS TABLE (channel_class text, sessions bigint, cv bigint, cvr numeric,
               target_sessions numeric, target_cv numeric, target_cvr numeric,
               ach_sessions numeric, ach_cv numeric, mark_sessions text, mark_cv text,
               ly_sessions bigint, ly_cv bigint, yoy_sessions numeric, yoy_cv numeric, ly_rule text,
               prev_sessions bigint, prev_cv bigint, wow_sessions numeric, wow_cv numeric,
               share_sessions numeric, share_cv numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH n AS (SELECT (p_to - p_from + 1) AS days),
  agg AS (
    SELECT v.channel_class,
           sum(v.sessions) FILTER (WHERE v.d BETWEEN p_from AND p_to)::bigint AS s,
           sum(v.cv) FILTER (WHERE v.d BETWEEN p_from AND p_to)::bigint AS c,
           CASE WHEN count(v.target_sessions) FILTER (WHERE v.d BETWEEN p_from AND p_to) = (SELECT days FROM n)
                THEN sum(v.target_sessions) FILTER (WHERE v.d BETWEEN p_from AND p_to) END AS ts,
           CASE WHEN count(v.target_cv) FILTER (WHERE v.d BETWEEN p_from AND p_to) = (SELECT days FROM n)
                THEN sum(v.target_cv) FILTER (WHERE v.d BETWEEN p_from AND p_to) END AS tc,
           sum(v.sessions) FILTER (WHERE v.d BETWEEN p_from - 364 AND p_to - 364)::bigint AS ls,
           sum(v.cv) FILTER (WHERE v.d BETWEEN p_from - 364 AND p_to - 364)::bigint AS lc,
           sum(v.sessions) FILTER (WHERE v.d BETWEEN p_from - (SELECT days FROM n) AND p_from - 1)::bigint AS ps,
           sum(v.cv) FILTER (WHERE v.d BETWEEN p_from - (SELECT days FROM n) AND p_from - 1)::bigint AS pc
    FROM mart.v_a_daily v
    WHERE v.area = p_area
      AND (v.d BETWEEN p_from AND p_to OR v.d BETWEEN p_from - 364 AND p_to - 364
           OR v.d BETWEEN p_from - (SELECT days FROM n) AND p_from - 1)
    GROUP BY v.channel_class),
  al AS (SELECT s, c FROM agg WHERE channel_class = 'ALL')
  SELECT a.channel_class, a.s, a.c, a.c::numeric / NULLIF(a.s, 0),
         a.ts, a.tc, a.tc / NULLIF(a.ts, 0),
         a.s / NULLIF(a.ts, 0), a.c / NULLIF(a.tc, 0),
         app.mark(a.s / NULLIF(a.ts, 0), a.channel_class = 'Paid' AND app.get('paid_target_on_hold') = 'true'),
         app.mark(a.c / NULLIF(a.tc, 0), a.channel_class = 'Paid' AND app.get('paid_target_on_hold') = 'true'),
         a.ls, a.lc, a.s::numeric / NULLIF(a.ls, 0), a.c::numeric / NULLIF(a.lc, 0), 'same_weekday',
         a.ps, a.pc, a.s::numeric / NULLIF(a.ps, 0) - 1, a.c::numeric / NULLIF(a.pc, 0) - 1,
         a.s::numeric / NULLIF((SELECT s FROM al), 0), a.c::numeric / NULLIF((SELECT c FROM al), 0)
  FROM agg a
  WHERE a.s IS NOT NULL
  ORDER BY array_position(ARRAY['ALL', 'Organic', 'Direct', 'Paid', 'Other'], a.channel_class)
$$;

-- First and last date each screen can show (bounds for the calendar pickers).
CREATE OR REPLACE FUNCTION app.data_bounds()
RETURNS TABLE (source text, first_date date, last_date date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT 'ga4', min(d), max(d) FROM src.ga4_area_total_daily
  UNION ALL SELECT 'gsc', min(d), max(d) FROM src.gsc_site_daily
  UNION ALL SELECT 'keyword', min(d), max(d) FROM src.gsc_query_daily
$$;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    REVOKE EXECUTE ON FUNCTION app.a_range(date, date, text), app.data_bounds() FROM PUBLIC;
    GRANT EXECUTE ON FUNCTION app.a_range(date, date, text), app.data_bounds() TO dashboard_reader;
  END IF;
END $$;
