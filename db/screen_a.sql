-- Screen A (集客サマリー): the calculations of 通販5カテゴリ集計 › 日次 / 週次 / 月次 / 進捗確認,
-- plus the SEO team's rules ① and ②.  Safe to run again (CREATE OR REPLACE / IF NOT EXISTS).
--
-- Counts are stored; every ratio below is calculated here, never stored.
-- Channel classes come from dim.ga4_channel (= チャネル定義). 'ALL' is GA4's own total
-- (src.ga4_area_total_daily), which is NOT the sum of the channel rows — as in the workbook,
-- where ALL comes from columns L–N of the area sheets. 'Other' = channels with no class.

-- ───────────────────────── daily actuals per channel class ─────────────────────────
CREATE OR REPLACE VIEW mart.v_channel_daily AS
SELECT t.d, t.area, 'ALL'::text AS channel_class, t.sessions, t.purchases AS cv
FROM src.ga4_area_total_daily t
UNION ALL
SELECT c.d, c.area, COALESCE(g.channel_class, 'Other'), sum(c.sessions), sum(c.purchases)
FROM src.ga4_area_channel_daily c
LEFT JOIN dim.ga4_channel g USING (channel_name)
GROUP BY c.d, c.area, COALESCE(g.channel_class, 'Other');

COMMENT ON VIEW mart.v_channel_daily IS
  'GA4 sessions and CV (eコマース購入数) per day × area × channel class. ALL = GA4 total.';

-- ───────────────────────── 日次: day with target and last year ─────────────────────────
-- Last year two ways (the workbook differs by sheet, decision pending):
--   ly_date_*  = same calendar date, 365 days back   (日次 sheet: the row 365 rows above)
--   ly_wday_*  = same weekday, 364 days back          (週次 sheet)
CREATE OR REPLACE VIEW mart.v_a_daily AS
SELECT a.d, a.area, a.channel_class,
       a.sessions, a.cv,
       ts.value AS target_sessions, tc.value AS target_cv,
       l1.sessions AS ly_date_sessions, l1.cv AS ly_date_cv,
       l2.sessions AS ly_wday_sessions, l2.cv AS ly_wday_cv,
       a.sessions::numeric / NULLIF(al.sessions, 0) AS share_sessions,
       a.cv::numeric / NULLIF(al.cv, 0)             AS share_cv
FROM mart.v_channel_daily a
LEFT JOIN mart.target_daily ts ON ts.d = a.d AND ts.area = a.area AND ts.channel_class = a.channel_class AND ts.metric = 'sessions'
LEFT JOIN mart.target_daily tc ON tc.d = a.d AND tc.area = a.area AND tc.channel_class = a.channel_class AND tc.metric = 'cv'
LEFT JOIN mart.v_channel_daily l1 ON l1.d = a.d - 365 AND l1.area = a.area AND l1.channel_class = a.channel_class
LEFT JOIN mart.v_channel_daily l2 ON l2.d = a.d - 364 AND l2.area = a.area AND l2.channel_class = a.channel_class
LEFT JOIN mart.v_channel_daily al ON al.d = a.d AND al.area = a.area AND al.channel_class = 'ALL';

-- ───────────────────────── 週次: Monday–Sunday, last year = 364 days back ─────────────────────────
CREATE OR REPLACE VIEW mart.v_a_weekly AS
WITH w AS (
  SELECT c.week_mon_start AS week_start, v.area, v.channel_class,
         count(*) AS days, sum(v.sessions) AS sessions, sum(v.cv) AS cv,
         sum(v.target_sessions) AS target_sessions, sum(v.target_cv) AS target_cv,
         sum(v.ly_wday_sessions) AS ly_sessions, sum(v.ly_wday_cv) AS ly_cv
  FROM mart.v_a_daily v JOIN dim.calendar c USING (d)
  GROUP BY 1, 2, 3)
SELECT w.*,
       w.sessions::numeric / NULLIF(al.sessions, 0) AS share_sessions,
       w.cv::numeric / NULLIF(al.cv, 0)             AS share_cv,
       p.sessions AS prev_sessions, p.cv AS prev_cv
FROM w
LEFT JOIN w al ON al.week_start = w.week_start AND al.area = w.area AND al.channel_class = 'ALL'
LEFT JOIN w p  ON p.week_start = w.week_start - 7 AND p.area = w.area AND p.channel_class = w.channel_class;

-- ───────────────────────── 月次: calendar month, last year = same month a year earlier ─────────────────────────
CREATE OR REPLACE VIEW mart.v_a_monthly AS
WITH m AS (
  SELECT date_trunc('month', d)::date AS month_start, area, channel_class,
         count(*) AS days, sum(sessions) AS sessions, sum(cv) AS cv,
         sum(target_sessions) AS target_sessions, sum(target_cv) AS target_cv
  FROM mart.v_a_daily GROUP BY 1, 2, 3)
SELECT m.*,
       ly.sessions AS ly_sessions, ly.cv AS ly_cv,
       m.sessions::numeric / NULLIF(al.sessions, 0) AS share_sessions,
       m.cv::numeric / NULLIF(al.cv, 0)             AS share_cv
FROM m
LEFT JOIN m ly ON ly.month_start = (m.month_start - interval '1 year')::date AND ly.area = m.area AND ly.channel_class = m.channel_class
LEFT JOIN m al ON al.month_start = m.month_start AND al.area = m.area AND al.channel_class = 'ALL';

-- ───────────────────────── 進捗確認: month-end forecast as of a date ─────────────────────────
-- Same arithmetic as the sheet:  E = actual_to_date ÷ target_to_date;  F (着地見込み) = month_target × E;
-- G (目標差) = month_target − F;  H (残日数) = days in month − day(asof);  I (1日当たり追加必要) = G ÷ H.
-- Only sessions, for ALL / Organic / Paid (広告), as in the sheet; Direct added.
CREATE OR REPLACE FUNCTION mart.a_forecast(asof date, p_area text DEFAULT '全体')
RETURNS TABLE (channel_class text, month_target numeric, target_to_date numeric, actual_to_date numeric,
               progress numeric, landing numeric, gap numeric, days_left int, per_day numeric)
LANGUAGE sql STABLE AS $$
  WITH b AS (
    SELECT v.channel_class,
           (SELECT sum(t.value) FROM mart.target_daily t
             WHERE t.area = p_area AND t.channel_class = v.channel_class AND t.metric = 'sessions'
               AND t.d BETWEEN date_trunc('month', asof)::date
                           AND (date_trunc('month', asof) + interval '1 month - 1 day')::date) AS month_target,
           sum(v.target_sessions) AS target_to_date,
           sum(v.sessions)        AS actual_to_date
    FROM mart.v_a_daily v
    WHERE v.area = p_area AND v.channel_class IN ('ALL', 'Organic', 'Direct', 'Paid')
      AND v.d BETWEEN date_trunc('month', asof)::date AND asof
    GROUP BY v.channel_class)
  SELECT channel_class, month_target, target_to_date, actual_to_date,
         actual_to_date / NULLIF(target_to_date, 0),
         month_target * actual_to_date / NULLIF(target_to_date, 0),
         month_target - month_target * actual_to_date / NULLIF(target_to_date, 0),
         (extract(day FROM (date_trunc('month', asof) + interval '1 month - 1 day')) - extract(day FROM asof))::int,
         (month_target - month_target * actual_to_date / NULLIF(target_to_date, 0))
           / NULLIF((extract(day FROM (date_trunc('month', asof) + interval '1 month - 1 day')) - extract(day FROM asof)), 0)
  FROM b
$$;

-- ───────────────────────── 44期 progress: year to date, first/second half, full year ─────────────────────────
-- Fiscal year starts in August; 上期 = Aug–Jan, 下期 = Feb–Jul (月次予算 上期合計 / 下期合計 / 合計).
CREATE OR REPLACE FUNCTION mart.a_fy_progress(asof date, p_area text DEFAULT '全体')
RETURNS TABLE (channel_class text, metric text, ytd_actual numeric, ytd_target numeric,
               half_label text, half_target numeric, year_target numeric,
               days_elapsed int, half_days int, year_days int)
LANGUAGE sql STABLE AS $$
  WITH p AS (
    SELECT make_date(CASE WHEN extract(month FROM asof) >= 8 THEN extract(year FROM asof)::int
                          ELSE extract(year FROM asof)::int - 1 END, 8, 1) AS fy_start),
  h AS (
    SELECT fy_start,
           CASE WHEN asof < (fy_start + interval '6 months')::date THEN fy_start
                ELSE (fy_start + interval '6 months')::date END AS half_start,
           CASE WHEN asof < (fy_start + interval '6 months')::date THEN '上期' ELSE '下期' END AS half_label
    FROM p),
  m AS (SELECT unnest(ARRAY['sessions', 'cv']) AS metric),
  c AS (SELECT unnest(ARRAY['ALL', 'Organic']) AS channel_class)
  SELECT c.channel_class, m.metric,
         (SELECT sum(CASE m.metric WHEN 'sessions' THEN v.sessions ELSE v.cv END) FROM mart.v_channel_daily v
           WHERE v.area = p_area AND v.channel_class = c.channel_class AND v.d BETWEEN h.fy_start AND asof),
         (SELECT sum(t.value) FROM mart.target_daily t
           WHERE t.area = p_area AND t.channel_class = c.channel_class AND t.metric = m.metric
             AND t.d BETWEEN h.fy_start AND asof),
         h.half_label,
         (SELECT sum(t.value) FROM mart.target_daily t
           WHERE t.area = p_area AND t.channel_class = c.channel_class AND t.metric = m.metric
             AND t.d >= h.half_start AND t.d < (h.half_start + interval '6 months')::date),
         (SELECT sum(t.value) FROM mart.target_daily t
           WHERE t.area = p_area AND t.channel_class = c.channel_class AND t.metric = m.metric
             AND t.d >= h.fy_start AND t.d < (h.fy_start + interval '1 year')::date),
         (asof - h.fy_start + 1)::int,
         ((h.half_start + interval '6 months')::date - h.half_start)::int,
         ((h.fy_start + interval '1 year')::date - h.fy_start)::int
  FROM h, m, c
$$;

-- ───────────────────────── SEO rules ① and ② ─────────────────────────
-- rule.condition was written for J3–J5 only; open it to the SEO rules.
ALTER TABLE rule.condition DROP CONSTRAINT IF EXISTS condition_rule_code_check;
ALTER TABLE rule.condition ADD CONSTRAINT condition_rule_code_check
  CHECK (rule_code IN ('J3', 'J4', 'J5', 'SEO1', 'SEO2'));
ALTER TABLE rule.result DROP CONSTRAINT IF EXISTS result_rule_code_check;
ALTER TABLE rule.result ADD CONSTRAINT result_rule_code_check
  CHECK (rule_code IN ('J3', 'J4', 'J5', 'SEO1', 'SEO2'));
ALTER TABLE rule.result DROP CONSTRAINT IF EXISTS result_subject_type_check;
ALTER TABLE rule.result ADD CONSTRAINT result_subject_type_check
  CHECK (subject_type IN ('model', 'company', 'page', 'site'));

-- Thresholds from the SEO team's 判断基準 (2026-09). Both provisional:
--   SEO1 sessions week-on-week ±3.9 %  (relative)
--   SEO2 CVR week-on-week ±0.7 %       unit NOT confirmed (points or relative) — stored as relative,
--        change the row (or add one with a later valid_from) when the SEO head answers.
INSERT INTO rule.condition (rule_code, valid_from, threshold, unit, week_definition, is_provisional) VALUES
  ('SEO1', '2026-08-01', 0.039, 'relative', 'mon_sun', true),
  ('SEO2', '2026-08-01', 0.007, 'relative', 'mon_sun', true)
ON CONFLICT (rule_code, valid_from) DO NOTHING;

-- One row per rule for the Monday–Sunday week starting p_week. Figures only; the screen writes the
-- Japanese comment from the code columns. "flat" (横ばい) = a change smaller than rule ①'s threshold
-- (provisional: the SEO team's table does not define it).
CREATE OR REPLACE FUNCTION mart.seo_rules(p_week date, p_area text DEFAULT '全体')
RETURNS TABLE (rule_code text, threshold numeric, unit text, is_provisional boolean,
               prev_value numeric, curr_value numeric, change_rel numeric, change_pts numeric,
               fired boolean, direction text, finding text,
               d_organic bigint, d_paid bigint, d_direct bigint, d_other bigint)
LANGUAGE sql STABLE AS $$
  WITH w AS (SELECT * FROM mart.v_a_weekly WHERE week_start = p_week AND area = p_area),
  al AS (SELECT * FROM w WHERE channel_class = 'ALL'),
  dl AS (SELECT
           sum(sessions - prev_sessions) FILTER (WHERE channel_class = 'Organic') AS d_org,
           sum(sessions - prev_sessions) FILTER (WHERE channel_class = 'Paid')    AS d_paid,
           sum(sessions - prev_sessions) FILTER (WHERE channel_class = 'Direct')  AS d_dir,
           sum(sessions - prev_sessions) FILTER (WHERE channel_class = 'Other')   AS d_oth
         FROM w),
  c1 AS (SELECT * FROM rule.condition WHERE rule_code = 'SEO1' AND valid_from <= p_week ORDER BY valid_from DESC LIMIT 1),
  c2 AS (SELECT * FROM rule.condition WHERE rule_code = 'SEO2' AND valid_from <= p_week ORDER BY valid_from DESC LIMIT 1),
  r1 AS (
    SELECT 'SEO1'::text AS rule_code, c1.threshold, c1.unit, c1.is_provisional,
           al.prev_sessions::numeric AS prev_value, al.sessions::numeric AS curr_value,
           al.sessions::numeric / NULLIF(al.prev_sessions, 0) - 1 AS change_rel, NULL::numeric AS change_pts,
           dl.d_org, dl.d_paid, dl.d_dir, dl.d_oth
    FROM al, dl, c1),
  r2 AS (
    SELECT 'SEO2'::text AS rule_code, c2.threshold, c2.unit, c2.is_provisional,
           al.prev_cv::numeric / NULLIF(al.prev_sessions, 0) AS prev_value,
           al.cv::numeric / NULLIF(al.sessions, 0) AS curr_value,
           (al.cv::numeric / NULLIF(al.sessions, 0)) / NULLIF(al.prev_cv::numeric / NULLIF(al.prev_sessions, 0), 0) - 1 AS change_rel,
           al.cv::numeric / NULLIF(al.sessions, 0) - al.prev_cv::numeric / NULLIF(al.prev_sessions, 0) AS change_pts,
           dl.d_org, dl.d_paid, dl.d_dir, dl.d_oth
    FROM al, dl, c2),
  s AS (SELECT al.sessions::numeric / NULLIF(al.prev_sessions, 0) - 1 AS s_chg,
               al.cv::numeric / NULLIF(al.prev_cv, 0) - 1 AS cv_chg, c1.threshold AS flat FROM al, c1)
  SELECT r1.rule_code, r1.threshold, r1.unit, r1.is_provisional, r1.prev_value, r1.curr_value,
         r1.change_rel, r1.change_pts,
         abs(r1.change_rel) >= r1.threshold,
         CASE WHEN r1.change_rel < 0 THEN 'down' ELSE 'up' END,
         CASE WHEN abs(r1.change_rel) < r1.threshold THEN 'none'
              WHEN r1.change_rel >= 0 THEN 'increase'
              WHEN r1.d_org < 0 AND r1.d_paid < 0 THEN
                   CASE WHEN r1.d_org <= r1.d_paid THEN 'both_down_organic_primary' ELSE 'both_down_paid_primary' END
              WHEN r1.d_org < 0 AND (r1.d_paid IS NULL OR r1.d_org <= r1.d_paid) THEN 'organic_down'
              WHEN r1.d_paid < 0 THEN 'paid_down'
              ELSE 'other_down' END,
         r1.d_org, r1.d_paid, r1.d_dir, r1.d_oth
  FROM r1
  UNION ALL
  SELECT r2.rule_code, r2.threshold, r2.unit, r2.is_provisional, r2.prev_value, r2.curr_value,
         r2.change_rel, r2.change_pts,
         CASE r2.unit WHEN 'points' THEN abs(r2.change_pts) * 100 >= r2.threshold * 100
                      ELSE abs(r2.change_rel) >= r2.threshold END,
         CASE WHEN r2.change_rel < 0 THEN 'down' ELSE 'up' END,
         CASE WHEN s.s_chg >= s.flat AND s.cv_chg < s.flat           THEN 'traffic_quality'   -- セッション増＋CV横ばい/減
              WHEN abs(s.s_chg) < s.flat AND r2.change_rel < 0        THEN 'product_page_side' -- セッション横ばい＋CVR減
              WHEN s.s_chg >= s.flat AND r2.change_rel > 0            THEN 'improvement'       -- CVR・セッションとも増
              ELSE 'other' END,
         r2.d_org, r2.d_paid, r2.d_dir, r2.d_oth
  FROM r2, s
$$;
