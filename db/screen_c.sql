-- Screen C (キーワード): target keywords per day / week / month.  Safe to run again.
--
-- Average position over several days is weighted by impressions (how Search Console itself
-- averages). Rows loaded from 注力KW集計 before the API period have no impressions; for a period
-- made only of such rows the simple average is used (what 週次推移 / 月次推移 do), flagged by
-- position_method. Weeks are Monday–Sunday (週次推移 uses Saturday–Friday: decision pending).

CREATE OR REPLACE VIEW mart.v_keyword_daily AS
SELECT q.d, k.keyword_id, k.keyword, k.team, k.target_rank,
       q.position, q.clicks, q.impressions,
       b.source_system AS gsc_source,                       -- 'GSC' (API) or 'WORKBOOK_HISTORY'
       rs.rank AS rank_self, rs.out_of_range AS self_out_of_range,
       rm.rank AS rank_mouse, rm.out_of_range AS mouse_out_of_range
FROM dim.keyword k
JOIN src.gsc_query_daily q USING (keyword_id)
JOIN meta.import_batch b ON b.batch_id = q.batch_id
LEFT JOIN dim.company cs ON cs.name = 'ドスパラ'
LEFT JOIN dim.company cm ON cm.name = 'マウス'
LEFT JOIN src.rank_check_daily rs ON rs.d = q.d AND rs.keyword_id = k.keyword_id AND rs.company_id = cs.company_id
LEFT JOIN src.rank_check_daily rm ON rm.d = q.d AND rm.keyword_id = k.keyword_id AND rm.company_id = cm.company_id;

-- Aggregate over any grain: period_start is given by the caller's grouping key.
CREATE OR REPLACE VIEW mart.v_keyword_weekly AS
WITH w AS (
  SELECT c.week_mon_start AS period_start, v.keyword_id, v.keyword, v.team, v.target_rank,
         sum(v.clicks) AS clicks, sum(v.impressions) AS impressions,
         CASE WHEN sum(v.impressions) > 0
              THEN sum(v.position * v.impressions) FILTER (WHERE v.impressions > 0) / sum(v.impressions) FILTER (WHERE v.impressions > 0)
              ELSE avg(v.position) END AS position,
         CASE WHEN sum(v.impressions) > 0 THEN 'weighted' ELSE 'simple' END AS position_method,
         avg(v.rank_self) AS rank_self, avg(v.rank_mouse) AS rank_mouse,
         count(v.rank_self) AS rank_days
  FROM mart.v_keyword_daily v JOIN dim.calendar c USING (d)
  GROUP BY 1, 2, 3, 4, 5)
SELECT w.*,
       w.clicks::numeric / NULLIF(w.impressions, 0) AS ctr,
       p.position AS prev_position,
       round(p.position - w.position, 1) AS change,          -- + = moved up (better)
       CASE WHEN w.target_rank IS NULL THEN NULL WHEN w.position <= w.target_rank THEN 'achieved' ELSE 'missed' END AS target_status
FROM w LEFT JOIN w p ON p.keyword_id = w.keyword_id AND p.period_start = w.period_start - 7;

CREATE OR REPLACE VIEW mart.v_keyword_monthly AS
WITH m AS (
  SELECT date_trunc('month', v.d)::date AS period_start, v.keyword_id, v.keyword, v.team, v.target_rank,
         sum(v.clicks) AS clicks, sum(v.impressions) AS impressions,
         CASE WHEN sum(v.impressions) > 0
              THEN sum(v.position * v.impressions) FILTER (WHERE v.impressions > 0) / sum(v.impressions) FILTER (WHERE v.impressions > 0)
              ELSE avg(v.position) END AS position,
         CASE WHEN sum(v.impressions) > 0 THEN 'weighted' ELSE 'simple' END AS position_method,
         avg(v.rank_self) AS rank_self, avg(v.rank_mouse) AS rank_mouse,
         count(v.rank_self) AS rank_days
  FROM mart.v_keyword_daily v
  GROUP BY 1, 2, 3, 4, 5)
SELECT m.*,
       m.clicks::numeric / NULLIF(m.impressions, 0) AS ctr,
       p.position AS prev_position,
       round(p.position - m.position, 1) AS change,
       CASE WHEN m.target_rank IS NULL THEN NULL WHEN m.position <= m.target_rank THEN 'achieved' ELSE 'missed' END AS target_status
FROM m LEFT JOIN m p ON p.keyword_id = m.keyword_id AND p.period_start = (m.period_start - interval '1 month')::date;

-- Top-page box: keywords up / down / flat vs the previous week (±0.3 position = flat, provisional).
CREATE OR REPLACE FUNCTION mart.keyword_movers(p_week date, p_team text DEFAULT NULL, p_flat numeric DEFAULT 0.3)
RETURNS TABLE (team text, up bigint, down bigint, flat bigint)
LANGUAGE sql STABLE AS $$
  SELECT team,
         count(*) FILTER (WHERE change >= p_flat),
         count(*) FILTER (WHERE change <= -p_flat),
         count(*) FILTER (WHERE change > -p_flat AND change < p_flat)
  FROM mart.v_keyword_weekly
  WHERE period_start = p_week AND (p_team IS NULL OR team = p_team) AND change IS NOT NULL
  GROUP BY team
$$;
