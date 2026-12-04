-- Requirements v0.1 (SEO_KPI_Automation_Requirements, 2026-11-27): the items that need no client
-- decision. Run after db/app.sql (setup.sh and restore_db.sh do).  Safe to run again.
--
--   FR-01c/10/16  AI traffic by brand            dim.ai_source_rule, app.a_ai, app.a_ai_daily
--   FR-02/NFR-01  provisional GA4 days           setting ga4_provisional_days, app.ga4_provisional_from
--   FR-08/25      run checks after each update   meta.run_check, meta.run_daily_checks, app.run_checks
--   FR-08/09      channel map, category rules    app.channel_map, app.area_rules, app.unmatched_pages
--   FR-15         weekday-pattern forecast       app.a_forecast_weekday
--   FR-17         what drove the change          app.a_drivers
--   FR-20         keyword → pages, drop type     app.c_keyword_pages, app.c_keyword_flags
--   NFR-05        time zones on screen           app.data_freshness (notes)

-- ───────────────────────── settings ─────────────────────────
INSERT INTO app.setting (key, value, allowed, note) VALUES
  ('ga4_provisional_days', '3', NULL,
   'GA4 の直近この日数は「暫定」と表示（GA4は2〜3日数値が動く。要件 FR-02 / NFR-01）'),
  ('drop_threshold_pos', '1.0', NULL,
   '順位の低下・上昇とみなす幅（掲載順位）。7日平均と28日平均を前の28日と比べる（FR-20、暫定）'),
  ('channel_sum_tolerance', '0.02', NULL,
   'チャネル別合計とGA4合計の差の許容（日次チェック）。通常 0.7% 程度（要件 §7）')
ON CONFLICT (key) DO NOTHING;

-- ───────────────────────── AI traffic (FR-01c, FR-10, FR-16) ─────────────────────────
-- Brand rules of AIソース別日次: the source/medium text contains the pattern (case-insensitive);
-- first match by sort_order; anything else is その他. Editable data, not code (NFR-09).
ALTER TABLE dim.ai_source_rule ADD COLUMN IF NOT EXISTS sort_order int NOT NULL DEFAULT 100;
INSERT INTO dim.ai_source_rule (pattern, brand, sort_order) VALUES
  ('chatgpt', 'ChatGPT', 10), ('gemini', 'Gemini', 20), ('copilot', 'Copilot', 30),
  ('claude', 'Claude', 40), ('perplexity', 'Perplexity', 50)
ON CONFLICT (pattern) DO NOTHING;

CREATE OR REPLACE FUNCTION mart.ai_brand(p_source_medium text) RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT coalesce((SELECT r.brand FROM dim.ai_source_rule r
                   WHERE strpos(lower(p_source_medium), lower(r.pattern)) > 0
                   ORDER BY r.sort_order, r.pattern LIMIT 1), 'その他')
$$;

-- Daily sessions / purchases per brand. paid_sessions = medium "cpc" (e.g. "chatgpt / cpc"): the
-- workbook counts them as AI traffic; open question Q9 asks whether they belong in Paid.
CREATE OR REPLACE FUNCTION app.a_ai_daily(p_from date, p_to date)
RETURNS TABLE (d date, brand text, sessions bigint, cv bigint, paid_sessions bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT r.d, mart.ai_brand(r.source_medium), sum(r.sessions), sum(r.purchases),
         sum(r.sessions) FILTER (WHERE r.source_medium ~* '/\s*cpc\s*$')
  FROM src.ga4_referral_daily r
  WHERE r.d BETWEEN p_from AND p_to
  GROUP BY 1, 2 ORDER BY 1, 2
$$;

-- One period by brand, against the previous period of the same length.
CREATE OR REPLACE FUNCTION app.a_ai(p_from date, p_to date)
RETURNS TABLE (brand text, sessions bigint, cv bigint, cvr numeric, share numeric,
               prev_sessions bigint, prev_cv bigint, change numeric, paid_sessions bigint,
               site_sessions bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH p AS (SELECT p_from AS f, p_to AS t, (p_to - p_from + 1) AS n),
  cur AS (SELECT mart.ai_brand(r.source_medium) AS brand, sum(r.sessions) AS s, sum(r.purchases) AS c,
                 sum(r.sessions) FILTER (WHERE r.source_medium ~* '/\s*cpc\s*$') AS ps
          FROM src.ga4_referral_daily r, p WHERE r.d BETWEEN p.f AND p.t GROUP BY 1),
  prv AS (SELECT mart.ai_brand(r.source_medium) AS brand, sum(r.sessions) AS s, sum(r.purchases) AS c
          FROM src.ga4_referral_daily r, p WHERE r.d BETWEEN p.f - p.n AND p.f - 1 GROUP BY 1),
  site AS (SELECT sum(t.sessions) AS s FROM src.ga4_area_total_daily t, p
           WHERE t.area = '全体' AND t.d BETWEEN p.f AND p.t),
  b AS (SELECT coalesce(cur.brand, prv.brand) AS brand, coalesce(cur.s, 0) AS s, coalesce(cur.c, 0) AS c,
               coalesce(prv.s, 0) AS s0, coalesce(prv.c, 0) AS c0, coalesce(cur.ps, 0) AS ps
        FROM cur FULL JOIN prv USING (brand)),
  allrow AS (SELECT '合計'::text AS brand, sum(s) AS s, sum(c) AS c, sum(s0) AS s0, sum(c0) AS c0, sum(ps) AS ps FROM b)
  SELECT x.brand, x.s::bigint, x.c::bigint, x.c / NULLIF(x.s, 0), x.s / NULLIF((SELECT sum(s) FROM b), 0),
         x.s0::bigint, x.c0::bigint, x.s / NULLIF(x.s0, 0) - 1, x.ps::bigint, (SELECT s FROM site)::bigint
  FROM (SELECT * FROM b UNION ALL SELECT * FROM allrow) x
  ORDER BY x.brand = '合計' DESC,
           array_position(ARRAY['ChatGPT', 'Gemini', 'Copilot', 'Claude', 'Perplexity', 'その他'], x.brand)
$$;

-- ───────────────────────── provisional GA4 days (FR-02, NFR-01) ─────────────────────────
CREATE OR REPLACE FUNCTION app.ga4_provisional_from() RETURNS date
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT (SELECT max(d) FROM src.ga4_area_total_daily) - (app.get('ga4_provisional_days')::int - 1)
$$;

-- Freshness, with the time zone of each source (NFR-05) and the manual rank checks named as such.
CREATE OR REPLACE FUNCTION app.data_freshness()
RETURNS TABLE (source text, label_ja text, last_date date, loaded_at timestamptz, note text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT 'ga4', 'GA4', (SELECT max(d) FROM src.ga4_area_total_daily),
         (SELECT max(loaded_at) FROM meta.import_batch WHERE source_system = 'GA4'),
         '日付は日本時間。直近' || app.get('ga4_provisional_days') || '日は暫定（毎日4日分を取り直し）'
  UNION ALL
  SELECT 'gsc', 'Search Console', (SELECT max(d) FROM src.gsc_site_daily),
         (SELECT max(loaded_at) FROM meta.import_batch WHERE source_system = 'GSC'), '日付は米国太平洋時間。2〜3日遅れ'
  UNION ALL
  SELECT 'rank', '定点（手動チェック）', (SELECT max(d) FROM src.rank_check_daily),
         (SELECT max(loaded_at) FROM meta.import_batch WHERE source_system = 'RANK_TOOL'),
         '注力KW集計から読込。手動チェックは 2026/8/27 で停止'
  UNION ALL
  SELECT 'target', '目標（月次予算）', (SELECT max(d) FROM mart.target_daily),
         (SELECT max(loaded_at) FROM meta.import_batch WHERE sheet_name = '月次予算'), '通販5カテゴリ集計 › 月次予算'
  UNION ALL
  SELECT 'inspection', 'URL検査', (SELECT max(inspected_at)::date FROM src.gsc_url_inspection),
         (SELECT max(inspected_at) FROM src.gsc_url_inspection), '毎週・全週のクリック減上位ページ'
$$;

-- ───────────────────────── run checks (FR-08, FR-25) ─────────────────────────
CREATE TABLE IF NOT EXISTS meta.run_check (
    run_at      timestamptz NOT NULL,
    check_code  text NOT NULL,
    title_ja    text NOT NULL,
    status      text NOT NULL CHECK (status IN ('ok', 'warn', 'fail')),
    detail      text,
    PRIMARY KEY (run_at, check_code)
);
COMMENT ON TABLE meta.run_check IS 'Result of each check after a daily update (ga4_gsc_sync.py daily). FR-25.';

-- Runs every check, stores the results under one run time and returns them.
-- p_errors = API errors caught by the Python job (NULL = none).
CREATE OR REPLACE FUNCTION meta.run_daily_checks(p_errors text[] DEFAULT NULL)
RETURNS TABLE (check_code text, title_ja text, status text, detail text)
LANGUAGE plpgsql AS $$
#variable_conflict use_column
DECLARE
  t     timestamptz := clock_timestamp();
  tol   numeric := coalesce(app.get('channel_sum_tolerance'), '0.02')::numeric;
  ga4_last date := (SELECT max(d) FROM src.ga4_area_total_daily);
  gsc_last date := (SELECT max(d) FROM src.gsc_site_daily);
  v text;
BEGIN
  CREATE TEMP TABLE IF NOT EXISTS _chk (check_code text, title_ja text, status text, detail text) ON COMMIT DROP;
  TRUNCATE _chk;

  INSERT INTO _chk VALUES ('api_errors', 'APIエラー',
    CASE WHEN p_errors IS NULL OR cardinality(p_errors) = 0 THEN 'ok' ELSE 'fail' END,
    CASE WHEN p_errors IS NULL OR cardinality(p_errors) = 0 THEN 'なし' ELSE array_to_string(p_errors, ' / ') END);

  INSERT INTO _chk VALUES ('ga4_fresh', 'GA4の最新日',
    CASE WHEN ga4_last >= current_date - 1 THEN 'ok' WHEN ga4_last >= current_date - 3 THEN 'warn' ELSE 'fail' END,
    coalesce(to_char(ga4_last, 'YYYY/MM/DD'), 'データなし'));
  INSERT INTO _chk VALUES ('gsc_fresh', 'Search Consoleの最新日',
    CASE WHEN gsc_last >= current_date - 4 THEN 'ok' WHEN gsc_last >= current_date - 6 THEN 'warn' ELSE 'fail' END,
    coalesce(to_char(gsc_last, 'YYYY/MM/DD'), 'データなし') || '（通常2〜3日遅れ）');

  SELECT string_agg(to_char(c.d, 'MM/DD'), ', ' ORDER BY c.d) INTO v
  FROM generate_series(ga4_last - 34, ga4_last, interval '1 day') c(d)
  WHERE NOT EXISTS (SELECT 1 FROM src.ga4_area_total_daily t WHERE t.area = '全体' AND t.d = c.d::date);
  INSERT INTO _chk VALUES ('ga4_missing', 'GA4の欠損日（直近35日）', CASE WHEN v IS NULL THEN 'ok' ELSE 'fail' END, coalesce(v, 'なし'));

  SELECT string_agg(to_char(c.d, 'MM/DD'), ', ' ORDER BY c.d) INTO v
  FROM generate_series(gsc_last - 34, gsc_last, interval '1 day') c(d)
  WHERE NOT EXISTS (SELECT 1 FROM src.gsc_site_daily s WHERE s.d = c.d::date);
  INSERT INTO _chk VALUES ('gsc_missing', 'Search Consoleの欠損日（直近35日）', CASE WHEN v IS NULL THEN 'ok' ELSE 'fail' END, coalesce(v, 'なし'));

  -- FR-08: channels that appeared but are not classified yet (they count only in ALL).
  SELECT string_agg(DISTINCT g.channel_name, ', ') INTO v
  FROM dim.ga4_channel g
  WHERE NOT g.is_reviewed
    AND EXISTS (SELECT 1 FROM src.ga4_area_channel_daily c WHERE c.channel_name = g.channel_name AND c.d >= ga4_last - 34);
  INSERT INTO _chk VALUES ('unknown_channel', '未分類のチャネル（ALLにのみ計上）', CASE WHEN v IS NULL THEN 'ok' ELSE 'warn' END,
    coalesce(v, 'なし'));

  -- Channel rows vs GA4 total, over the last 7 finalized days (GA4 session counts are estimates:
  -- single days differ by up to ~3%, a week by well under 1%; provisional days are still moving).
  SELECT CASE WHEN abs(x.chan::numeric / NULLIF(x.tot, 0) - 1) > tol THEN
              to_char(x.f, 'MM/DD') || '〜' || to_char(x.t, 'MM/DD') || ' 差 ' ||
              to_char((x.chan::numeric / x.tot - 1) * 100, 'FM990.0') || '%' END INTO v
  FROM (SELECT min(t.d) AS f, max(t.d) AS t, sum(t.sessions) AS tot,
               (SELECT sum(c.sessions) FROM src.ga4_area_channel_daily c
                WHERE c.area = '全体' AND c.d BETWEEN min(t.d) AND max(t.d)) AS chan
        FROM src.ga4_area_total_daily t
        WHERE t.area = '全体' AND t.d BETWEEN app.ga4_provisional_from() - 7 AND app.ga4_provisional_from() - 1) x;
  INSERT INTO _chk VALUES ('channel_vs_total', 'チャネル合計とGA4合計の差（確定した直近7日）', CASE WHEN v IS NULL THEN 'ok' ELSE 'warn' END,
    coalesce(v, '許容 ' || to_char(tol * 100, 'FM990.0') || '% 以内'));

  -- Row counts: the last Search Console day against the median of the 28 days before it.
  SELECT CASE WHEN m.med IS NULL OR m.med = 0 THEN NULL
              WHEN l.n < m.med * 0.5 THEN to_char(gsc_last, 'MM/DD') || ' ' || l.n || '行（通常 ' || round(m.med) || '行）' END INTO v
  FROM (SELECT count(*) AS n FROM src.gsc_query_all_daily WHERE d = gsc_last) l,
       (SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY n) AS med
        FROM (SELECT count(*) AS n FROM src.gsc_query_all_daily WHERE d BETWEEN gsc_last - 28 AND gsc_last - 1 GROUP BY d) q) m;
  INSERT INTO _chk VALUES ('gsc_rows', 'Search Consoleの行数（検索語×ページ）', CASE WHEN v IS NULL THEN 'ok' ELSE 'warn' END,
    coalesce(v, '通常どおり'));

  SELECT CASE WHEN count(*) = 0 THEN '直近3日にAI流入の行がありません' END INTO v
  FROM src.ga4_referral_daily WHERE d BETWEEN ga4_last - 2 AND ga4_last;
  INSERT INTO _chk VALUES ('ai_rows', 'AI流入データ', CASE WHEN v IS NULL THEN 'ok' ELSE 'warn' END, coalesce(v, 'あり'));

  INSERT INTO meta.run_check (run_at, check_code, title_ja, status, detail) SELECT t, * FROM _chk;
  RETURN QUERY SELECT * FROM _chk;
END $$;

CREATE OR REPLACE FUNCTION app.run_checks()
RETURNS TABLE (run_at timestamptz, check_code text, title_ja text, status text, detail text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT r.run_at, r.check_code, r.title_ja, r.status, r.detail FROM meta.run_check r
  WHERE r.run_at = (SELECT max(run_at) FROM meta.run_check)
  ORDER BY array_position(ARRAY['fail', 'warn', 'ok'], r.status), r.check_code
$$;

-- ───────────────────────── definitions as data (FR-08, FR-09) ─────────────────────────
CREATE OR REPLACE FUNCTION app.channel_map()
RETURNS TABLE (channel_name text, channel_class text, is_reviewed boolean, sessions_28d bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT g.channel_name, g.channel_class, g.is_reviewed,
         (SELECT sum(c.sessions) FROM src.ga4_area_channel_daily c
          WHERE c.channel_name = g.channel_name AND c.area = '全体'
            AND c.d > (SELECT max(d) FROM src.ga4_area_total_daily) - 28)
  FROM dim.ga4_channel g
  ORDER BY array_position(ARRAY['Organic', 'Direct', 'Paid'], g.channel_class) NULLS LAST, 4 DESC NULLS LAST, 1
$$;

-- ord = the rule's number, used by the edit calls in db/definitions.sql (2026-12-03: added; DROP because the
-- return type changed, grants are re-applied at the end of this file).
DROP FUNCTION IF EXISTS app.area_rules();
CREATE FUNCTION app.area_rules()
RETURNS TABLE (ord integer, area text, pattern text, is_regex boolean)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT r.ord, r.area, r.pattern, r.is_regex FROM dim.area_url_rule r
  ORDER BY array_position(ARRAY['PC', 'DIY', '中古販売', '中古買取', 'サービス'], r.area) NULLS LAST, r.area, r.ord
$$;

-- Pages with search clicks in the last 4 weeks that no 集計定義 rule assigns to an area.
CREATE OR REPLACE FUNCTION app.unmatched_pages(p_limit int DEFAULT 30)
RETURNS TABLE (path text, clicks bigint, impressions bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH w AS (SELECT page, sum(clicks) AS c, sum(impressions) AS i FROM mart.gsc_page_weekly
             WHERE week_start > (SELECT max(week_start) FROM mart.gsc_page_weekly) - 28
             GROUP BY page ORDER BY 2 DESC LIMIT 2000)
  SELECT regexp_replace(w.page, '^https?://[^/]+', ''), w.c, w.i FROM w
  WHERE mart.page_areas(w.page) IS NULL
  ORDER BY w.c DESC LIMIT p_limit
$$;

-- ───────────────────────── FR-15: weekday-pattern forecast ─────────────────────────
-- Equal split (今の進捗確認) assumes every remaining day is average. This one expects each remaining
-- day to look like the same weekday in the last 4 full weeks before the check date.
CREATE OR REPLACE FUNCTION app.a_forecast_weekday(p_asof date, p_area text DEFAULT '全体')
RETURNS TABLE (channel_class text, actual_to_date numeric, expected_rest numeric, landing numeric,
               month_target numeric, landing_vs_target numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH m AS (SELECT date_trunc('month', p_asof)::date AS f,
                    (date_trunc('month', p_asof) + interval '1 month - 1 day')::date AS t),
  hist AS (SELECT v.channel_class, extract(isodow FROM v.d) AS dow, avg(v.sessions) AS avg_s
           FROM mart.v_channel_daily v
           WHERE v.area = p_area AND v.d BETWEEN p_asof - 27 AND p_asof
             AND v.channel_class IN ('ALL', 'Organic', 'Direct', 'Paid')
           GROUP BY 1, 2),
  rest AS (SELECT h.channel_class, sum(h.avg_s) AS exp_s
           FROM m, generate_series(p_asof + 1, m.t, interval '1 day') g(d)
           JOIN hist h ON h.dow = extract(isodow FROM g.d)
           GROUP BY 1),
  act AS (SELECT v.channel_class, sum(v.sessions) AS s FROM mart.v_channel_daily v, m
          WHERE v.area = p_area AND v.d BETWEEN m.f AND p_asof GROUP BY 1),
  tgt AS (SELECT t.channel_class, sum(t.value) AS v FROM mart.target_daily t, m
          WHERE t.area = p_area AND t.metric = 'sessions' AND t.d BETWEEN m.f AND m.t GROUP BY 1)
  SELECT a.channel_class, a.s, coalesce(r.exp_s, 0), a.s + coalesce(r.exp_s, 0), tg.v,
         (a.s + coalesce(r.exp_s, 0)) / NULLIF(tg.v, 0)
  FROM act a LEFT JOIN rest r USING (channel_class) LEFT JOIN tgt tg USING (channel_class)
  WHERE a.channel_class IN ('ALL', 'Organic', 'Direct', 'Paid')
  ORDER BY array_position(ARRAY['Organic', 'ALL', 'Paid', 'Direct'], a.channel_class)
$$;

-- ───────────────────────── FR-17: which channel drove the change ─────────────────────────
-- p_grain day | week | month; p_compare prev | ly. ly = same date (day, 日次), 364 days (week, 週次),
-- same month last year (month, 月次) — the workbook's rules.
CREATE OR REPLACE FUNCTION app.a_drivers(p_grain text, p_start date, p_compare text DEFAULT 'prev', p_area text DEFAULT '全体')
RETURNS TABLE (channel_name text, channel_class text, sessions bigint, cmp_sessions bigint, diff bigint,
               share_of_change numeric, cv bigint, cmp_cv bigint, total_diff bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH p AS (
    SELECT p_start AS f,
           CASE p_grain WHEN 'day' THEN p_start WHEN 'week' THEN p_start + 6
                        ELSE (date_trunc('month', p_start) + interval '1 month - 1 day')::date END AS t),
  q AS (
    SELECT p.f, p.t,
           CASE WHEN p_compare = 'ly' THEN
                  CASE p_grain WHEN 'day' THEN (p.f - interval '1 year')::date WHEN 'week' THEN p.f - 364
                               ELSE (p.f - interval '1 year')::date END
                ELSE CASE p_grain WHEN 'day' THEN p.f - 1 WHEN 'week' THEN p.f - 7
                                  ELSE (p.f - interval '1 month')::date END END AS f0
    FROM p),
  r AS (SELECT q.*, CASE WHEN p_grain = 'month' THEN (date_trunc('month', q.f0) + interval '1 month - 1 day')::date
                         ELSE q.f0 + (q.t - q.f) END AS t0 FROM q),
  c AS (SELECT c.channel_name,
               sum(c.sessions) FILTER (WHERE c.d BETWEEN r.f AND r.t) AS s1,
               sum(c.sessions) FILTER (WHERE c.d BETWEEN r.f0 AND r.t0) AS s0,
               sum(c.purchases) FILTER (WHERE c.d BETWEEN r.f AND r.t) AS c1,
               sum(c.purchases) FILTER (WHERE c.d BETWEEN r.f0 AND r.t0) AS c0
        FROM src.ga4_area_channel_daily c, r
        WHERE c.area = p_area AND (c.d BETWEEN r.f AND r.t OR c.d BETWEEN r.f0 AND r.t0)
        GROUP BY 1),
  tot AS (SELECT sum(t.sessions) FILTER (WHERE t.d BETWEEN r.f AND r.t)
               - sum(t.sessions) FILTER (WHERE t.d BETWEEN r.f0 AND r.t0) AS dt
          FROM src.ga4_area_total_daily t, r WHERE t.area = p_area)
  SELECT c.channel_name, g.channel_class, coalesce(c.s1, 0)::bigint, coalesce(c.s0, 0)::bigint,
         (coalesce(c.s1, 0) - coalesce(c.s0, 0))::bigint,
         (coalesce(c.s1, 0) - coalesce(c.s0, 0)) / NULLIF((SELECT sum(abs(coalesce(s1, 0) - coalesce(s0, 0))) FROM c), 0),
         coalesce(c.c1, 0)::bigint, coalesce(c.c0, 0)::bigint, (SELECT dt FROM tot)::bigint
  FROM c LEFT JOIN dim.ga4_channel g USING (channel_name)
  ORDER BY abs(coalesce(c.s1, 0) - coalesce(c.s0, 0)) DESC
$$;

-- ───────────────────────── FR-20: keyword → pages, temporary vs sustained ─────────────────────────
-- Drop type from impression-weighted position (higher number = worse):
--   last 7 days and last 28 days vs the 28 days before those 28.
--   継続的な低下  both 7-day and 28-day averages worse by ≥ threshold
--   一時的な低下  only the 7-day average is worse (recent dip, not yet a trend)
--   回復傾向      the 28-day average is worse but the last 7 days are back
--   上昇          both better by ≥ threshold;  安定  otherwise
CREATE OR REPLACE FUNCTION mart.drop_type(p7 numeric, p28 numeric, pbase numeric, thr numeric) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
    WHEN p7 IS NULL OR pbase IS NULL THEN 'データ不足'
    WHEN p7 - pbase >= thr AND coalesce(p28, p7) - pbase >= thr THEN '継続的な低下'
    WHEN p7 - pbase >= thr THEN '一時的な低下'
    WHEN coalesce(p28, p7) - pbase >= thr THEN '回復傾向'
    WHEN pbase - p7 >= thr AND pbase - coalesce(p28, p7) >= thr THEN '上昇'
    ELSE '安定' END
$$;

CREATE OR REPLACE FUNCTION app.c_keyword_flags(p_asof date DEFAULT NULL)
RETURNS TABLE (keyword_id int, keyword text, pos_7d numeric, pos_28d numeric, pos_base numeric,
               clicks_7d bigint, clicks_28d bigint, drop_type text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH a AS (SELECT coalesce(p_asof, (SELECT max(d) FROM src.gsc_query_daily)) AS t),
  x AS (SELECT q.keyword_id,
               sum(q.position * q.impressions) FILTER (WHERE q.d > a.t - 7)  / NULLIF(sum(q.impressions) FILTER (WHERE q.d > a.t - 7), 0) AS p7,
               sum(q.position * q.impressions) FILTER (WHERE q.d > a.t - 28) / NULLIF(sum(q.impressions) FILTER (WHERE q.d > a.t - 28), 0) AS p28,
               sum(q.position * q.impressions) FILTER (WHERE q.d <= a.t - 28) / NULLIF(sum(q.impressions) FILTER (WHERE q.d <= a.t - 28), 0) AS pb,
               sum(q.clicks) FILTER (WHERE q.d > a.t - 7) AS c7, sum(q.clicks) FILTER (WHERE q.d > a.t - 28) AS c28
        FROM src.gsc_query_daily q, a WHERE q.d BETWEEN a.t - 55 AND a.t GROUP BY q.keyword_id)
  SELECT k.keyword_id, k.keyword, x.p7, x.p28, x.pb, x.c7::bigint, x.c28::bigint,
         mart.drop_type(x.p7, x.p28, x.pb, app.get('drop_threshold_pos')::numeric)
  FROM dim.keyword k LEFT JOIN x USING (keyword_id)
  WHERE k.is_active ORDER BY k.keyword_id
$$;

-- Pages Google showed for one keyword (exact query), with the same drop type per page.
CREATE OR REPLACE FUNCTION app.c_keyword_pages(p_keyword_id int, p_asof date DEFAULT NULL, p_limit int DEFAULT 20)
RETURNS TABLE (page text, path text, clicks_28d bigint, impressions_28d bigint, ctr_28d numeric,
               pos_7d numeric, pos_28d numeric, pos_base numeric, clicks_base bigint, drop_type text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH a AS (SELECT coalesce(p_asof, (SELECT max(d) FROM src.gsc_site_daily)) AS t,
                    (SELECT keyword FROM dim.keyword WHERE keyword_id = p_keyword_id) AS kw),
  x AS (SELECT g.page,
               sum(g.clicks) FILTER (WHERE g.d > a.t - 28) AS c28, sum(g.impressions) FILTER (WHERE g.d > a.t - 28) AS i28,
               sum(g.position * g.impressions) FILTER (WHERE g.d > a.t - 7)  / NULLIF(sum(g.impressions) FILTER (WHERE g.d > a.t - 7), 0) AS p7,
               sum(g.position * g.impressions) FILTER (WHERE g.d > a.t - 28) / NULLIF(sum(g.impressions) FILTER (WHERE g.d > a.t - 28), 0) AS p28,
               sum(g.position * g.impressions) FILTER (WHERE g.d <= a.t - 28) / NULLIF(sum(g.impressions) FILTER (WHERE g.d <= a.t - 28), 0) AS pb,
               sum(g.clicks) FILTER (WHERE g.d <= a.t - 28) AS cb
        FROM src.gsc_query_all_daily g, a
        WHERE g.query = a.kw AND g.d BETWEEN a.t - 55 AND a.t
        GROUP BY g.page)
  SELECT x.page, regexp_replace(x.page, '^https?://[^/]+', ''), coalesce(x.c28, 0)::bigint, coalesce(x.i28, 0)::bigint,
         x.c28::numeric / NULLIF(x.i28, 0), x.p7, x.p28, x.pb, coalesce(x.cb, 0)::bigint,
         mart.drop_type(x.p7, x.p28, x.pb, app.get('drop_threshold_pos')::numeric)
  FROM x ORDER BY coalesce(x.i28, 0) DESC, x.page LIMIT p_limit
$$;

-- ───────────────────────── FR-12: month-by-month achievement ─────────────────────────
-- One row per month × channel class, from the first month that has a target to the latest loaded month
-- (the workbook's 月次 sheet). An unfinished month is compared with the target for the days loaded so far.
CREATE OR REPLACE FUNCTION app.a_month_achievement(p_area text DEFAULT '全体')
RETURNS TABLE (month_start date, channel_class text, days int, days_in_month int,
               sessions bigint, target_sessions numeric, ach_sessions numeric, mark_sessions text,
               cv bigint, target_cv numeric, ach_cv numeric, mark_cv text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT m.month_start, m.channel_class, m.days::int,
         extract(day FROM m.month_start + interval '1 month - 1 day')::int,
         m.sessions::bigint, m.target_sessions, m.sessions / NULLIF(m.target_sessions, 0),
         app.mark(m.sessions / NULLIF(m.target_sessions, 0), m.channel_class = 'Paid' AND app.get('paid_target_on_hold') = 'true'),
         m.cv::bigint, m.target_cv, m.cv / NULLIF(m.target_cv, 0),
         app.mark(m.cv / NULLIF(m.target_cv, 0), m.channel_class = 'Paid' AND app.get('paid_target_on_hold') = 'true')
  FROM mart.v_a_monthly m
  WHERE m.area = p_area AND m.channel_class IN ('ALL', 'Organic', 'Direct', 'Paid')
    AND m.month_start >= (SELECT date_trunc('month', min(t.d))::date FROM mart.target_daily t WHERE t.area = p_area)
  ORDER BY m.month_start, array_position(ARRAY['ALL', 'Organic', 'Direct', 'Paid'], m.channel_class)
$$;

-- FR-14: the dates a progress check can be made for (targets exist and GA4 is loaded).
CREATE OR REPLACE FUNCTION app.target_bounds()
RETURNS TABLE (first_date date, last_date date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT min(d), max(d) FROM mart.target_daily WHERE metric = 'sessions'
$$;

-- ───────────────────────── grants ─────────────────────────
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA app FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA app TO dashboard_reader';
    EXECUTE 'REVOKE EXECUTE ON FUNCTION app.set_setting(text, text) FROM dashboard_reader';
  END IF;
END $$;
