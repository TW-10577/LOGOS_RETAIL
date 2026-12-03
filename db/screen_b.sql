-- Screen B (要因分析・自然検索): from "organic dropped" to pages and queries.  Safe to run again.
--
-- Search Console dates are US Pacific time (Google's reporting day); GA4 dates are JST.
-- Comparison periods: 'prev' = the week before, 'ly' = the same Monday–Sunday week 364 days earlier.
-- Average position over a period = Σ(position × impressions) ÷ Σ impressions, stored as pos_x_impr.

-- ───────────────────────── reference: brand words, area URL rules ─────────────────────────
CREATE TABLE IF NOT EXISTS dim.brand_term (
    pattern     text PRIMARY KEY,          -- case-insensitive regular expression on the query
    note        text
);
INSERT INTO dim.brand_term (pattern, note) VALUES
  ('ドスパラ', 'shop name'), ('どすぱら', 'shop name, hiragana'), ('dospara', 'shop name, latin'),
  ('ガレリア', 'PC brand'), ('がれりあ', 'PC brand, hiragana'), ('galleria', 'PC brand, latin'),
  ('gareria', 'PC brand, common misspelling'), ('サードウェーブ', 'company'), ('thirdwave', 'company, latin')
ON CONFLICT (pattern) DO NOTHING;

CREATE OR REPLACE FUNCTION mart.is_brand(q text) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM dim.brand_term b WHERE q ~* b.pattern)
$$;

-- 集計定義 sheet (const CATEGORY_RULES): loaded from area_rules.json by load_reference.py.
CREATE TABLE IF NOT EXISTS dim.area_url_rule (
    ord         integer PRIMARY KEY,       -- order in 集計定義
    area        text NOT NULL REFERENCES dim.site_area,
    pattern     text NOT NULL,
    is_regex    boolean NOT NULL           -- false = the path contains the text
);

-- Every area whose rule matches the page path (a page can match several, e.g. /used-buy).
CREATE OR REPLACE FUNCTION mart.page_areas(url text) RETURNS text
LANGUAGE sql STABLE AS $$
  SELECT string_agg(DISTINCT r.area, '・' ORDER BY r.area)
  FROM dim.area_url_rule r,
       LATERAL (SELECT regexp_replace(url, '^https?://[^/]+', '') AS path) p
  WHERE (r.is_regex AND p.path ~ r.pattern) OR (NOT r.is_regex AND strpos(p.path, r.pattern) > 0)
$$;

-- ───────────────────────── GA4 organic landing pages (F1) ─────────────────────────
CREATE TABLE IF NOT EXISTS src.ga4_landing_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    channel_name    text NOT NULL,          -- GA4 default channel group (pulled: Organic Search)
    landing_page    text NOT NULL,          -- GA4 landingPage: path, no query string
    sessions        integer NOT NULL,
    purchases       integer NOT NULL,
    PRIMARY KEY (d, channel_name, landing_page)
);
CREATE INDEX IF NOT EXISTS ga4_landing_daily_page ON src.ga4_landing_daily (landing_page, d);

-- ───────────────────────── weekly summaries of the 20M-row archive ─────────────────────────
CREATE TABLE IF NOT EXISTS mart.gsc_page_weekly (
    week_start   date NOT NULL,             -- Monday
    page         text NOT NULL,
    clicks       bigint NOT NULL,
    impressions  bigint NOT NULL,
    pos_x_impr   numeric NOT NULL,
    PRIMARY KEY (week_start, page)
);
CREATE TABLE IF NOT EXISTS mart.gsc_brand_daily (
    d            date NOT NULL,
    is_brand     boolean NOT NULL,
    clicks       bigint NOT NULL,
    impressions  bigint NOT NULL,
    pos_x_impr   numeric NOT NULL,
    PRIMARY KEY (d, is_brand)
);

-- Rebuild the summaries for the Monday–Sunday weeks touching [d_from, d_to]. Run after each sync.
CREATE OR REPLACE FUNCTION mart.refresh_gsc_summaries(d_from date, d_to date) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
  w0 date := d_from - (extract(isodow FROM d_from)::int - 1);
  w1 date := d_to - (extract(isodow FROM d_to)::int - 1) + 6;
  n integer;
BEGIN
  DELETE FROM mart.gsc_page_weekly WHERE week_start BETWEEN w0 AND w1;
  INSERT INTO mart.gsc_page_weekly
  SELECT d - (extract(isodow FROM d)::int - 1), page, sum(clicks), sum(impressions), sum(position * impressions)
  FROM src.gsc_query_all_daily WHERE d BETWEEN w0 AND w1
  GROUP BY 1, 2;
  GET DIAGNOSTICS n = ROW_COUNT;
  DELETE FROM mart.gsc_brand_daily WHERE d BETWEEN w0 AND w1;
  INSERT INTO mart.gsc_brand_daily                       -- one combined pattern: fast over millions of rows
  SELECT a.d, a.query ~* b.pat, sum(a.clicks), sum(a.impressions), sum(a.position * a.impressions)
  FROM src.gsc_query_all_daily a,
       (SELECT string_agg('(' || pattern || ')', '|') AS pat FROM dim.brand_term) b
  WHERE a.d BETWEEN w0 AND w1
  GROUP BY 1, 2;
  RETURN n;
END $$;

-- ───────────────────────── the blocks of screen B ─────────────────────────
-- 1. Search totals (site, incl. anonymised queries), this week vs the comparison week.
CREATE OR REPLACE FUNCTION mart.b_search_totals(p_week date, p_compare text DEFAULT 'ly')
RETURNS TABLE (period text, clicks bigint, impressions bigint, ctr numeric, avg_position numeric, days int)
LANGUAGE sql STABLE AS $$
  WITH p AS (SELECT p_week AS w1, p_week - CASE p_compare WHEN 'prev' THEN 7 ELSE 364 END AS w0)
  SELECT CASE WHEN s.d >= p.w1 THEN 'current' ELSE 'compare' END,
         sum(s.clicks), sum(s.impressions), sum(s.clicks)::numeric / NULLIF(sum(s.impressions), 0),
         sum(s.position * s.impressions) / NULLIF(sum(s.impressions), 0), count(*)::int
  FROM src.gsc_site_daily s, p
  WHERE s.d BETWEEN p.w1 AND p.w1 + 6 OR s.d BETWEEN p.w0 AND p.w0 + 6
  GROUP BY 1
$$;

-- 2. Brand vs non-brand.
CREATE OR REPLACE FUNCTION mart.b_brand(p_week date, p_compare text DEFAULT 'ly')
RETURNS TABLE (is_brand boolean, clicks_cur bigint, clicks_cmp bigint, impr_cur bigint, impr_cmp bigint,
               pos_cur numeric, pos_cmp numeric)
LANGUAGE sql STABLE AS $$
  WITH p AS (SELECT p_week AS w1, p_week - CASE p_compare WHEN 'prev' THEN 7 ELSE 364 END AS w0)
  SELECT b.is_brand,
         sum(b.clicks) FILTER (WHERE b.d >= p.w1), sum(b.clicks) FILTER (WHERE b.d < p.w1),
         sum(b.impressions) FILTER (WHERE b.d >= p.w1), sum(b.impressions) FILTER (WHERE b.d < p.w1),
         sum(b.pos_x_impr) FILTER (WHERE b.d >= p.w1) / NULLIF(sum(b.impressions) FILTER (WHERE b.d >= p.w1), 0),
         sum(b.pos_x_impr) FILTER (WHERE b.d < p.w1) / NULLIF(sum(b.impressions) FILTER (WHERE b.d < p.w1), 0)
  FROM mart.gsc_brand_daily b, p
  WHERE b.d BETWEEN p.w1 AND p.w1 + 6 OR b.d BETWEEN p.w0 AND p.w0 + 6
  GROUP BY b.is_brand
$$;

-- 3. Pages ranked by lost clicks, with GA4 organic sessions on the same path and the area tag.
DROP FUNCTION IF EXISTS mart.b_pages(date, text, int);
CREATE OR REPLACE FUNCTION mart.b_pages(p_week date, p_compare text DEFAULT 'ly', p_limit int DEFAULT 50)
RETURNS TABLE (page text, areas text, clicks_cmp bigint, clicks_cur bigint, click_change bigint,
               impr_cmp bigint, impr_cur bigint, pos_cmp numeric, pos_cur numeric,
               ga4_organic_cmp bigint, ga4_organic_cur bigint, possible_new_url text, new_url_clicks bigint)
LANGUAGE sql STABLE AS $$
  WITH p AS (SELECT p_week AS w1, p_week - CASE p_compare WHEN 'prev' THEN 7 ELSE 364 END AS w0),
  g AS (
    SELECT coalesce(c.page, o.page) AS page,
           coalesce(o.clicks, 0) AS c0, coalesce(c.clicks, 0) AS c1,
           coalesce(o.impressions, 0) AS i0, coalesce(c.impressions, 0) AS i1,
           o.pos_x_impr / NULLIF(o.impressions, 0) AS p0, c.pos_x_impr / NULLIF(c.impressions, 0) AS p1
    FROM (SELECT * FROM mart.gsc_page_weekly, p WHERE week_start = p.w1) c
    FULL JOIN (SELECT * FROM mart.gsc_page_weekly, p WHERE week_start = p.w0) o USING (page)),
  top AS (SELECT * FROM g ORDER BY c1 - c0, c0 DESC, page LIMIT p_limit),
  -- file name of every page shown this week, computed once (was one regex pass per row: ~400 ms)
  fn AS MATERIALIZED (SELECT w.page, w.clicks, regexp_replace(w.page, '^.*/', '') AS f
                      FROM mart.gsc_page_weekly w, p WHERE w.week_start = p.w1)
  SELECT t.page, mart.page_areas(t.page), t.c0, t.c1, t.c1 - t.c0, t.i0, t.i1, t.p0, t.p1,
         (SELECT sum(l.sessions) FROM src.ga4_landing_daily l, p
           WHERE l.channel_name = 'Organic Search' AND l.d BETWEEN p.w0 AND p.w0 + 6
             AND l.landing_page = regexp_replace(t.page, '^https?://[^/]+', '')),
         (SELECT sum(l.sessions) FROM src.ga4_landing_daily l, p
           WHERE l.channel_name = 'Organic Search' AND l.d BETWEEN p.w1 AND p.w1 + 6
             AND l.landing_page = regexp_replace(t.page, '^https?://[^/]+', '')),
         -- a page with the same file name that has clicks this week (the page may have moved)
         n.page, n.clicks
  FROM top t
  LEFT JOIN LATERAL (
    SELECT fn.page, fn.clicks FROM fn
    WHERE fn.f = regexp_replace(t.page, '^.*/', '') AND fn.page <> t.page
      AND regexp_replace(t.page, '^.*/', '') <> ''
    ORDER BY fn.clicks DESC, fn.page LIMIT 1) n ON true
  ORDER BY t.c1 - t.c0, t.c0 DESC, t.page
$$;

-- When each page was shown in Google (first / last week with impressions), for B's page timeline.
CREATE INDEX IF NOT EXISTS gsc_page_weekly_page_idx ON mart.gsc_page_weekly (page, week_start) WHERE impressions > 0;

-- 4. Queries for one page.
CREATE OR REPLACE FUNCTION mart.b_page_queries(p_page text, p_week date, p_compare text DEFAULT 'ly', p_limit int DEFAULT 30)
RETURNS TABLE (query text, is_brand boolean, clicks_cmp bigint, clicks_cur bigint, pos_cmp numeric, pos_cur numeric)
LANGUAGE sql STABLE AS $$
  WITH p AS (SELECT p_week AS w1, p_week - CASE p_compare WHEN 'prev' THEN 7 ELSE 364 END AS w0),
  q AS (
    SELECT a.query,
           sum(a.clicks) FILTER (WHERE a.d < p.w1) AS c0, sum(a.clicks) FILTER (WHERE a.d >= p.w1) AS c1,
           sum(a.position * a.impressions) FILTER (WHERE a.d < p.w1) / NULLIF(sum(a.impressions) FILTER (WHERE a.d < p.w1), 0) AS p0,
           sum(a.position * a.impressions) FILTER (WHERE a.d >= p.w1) / NULLIF(sum(a.impressions) FILTER (WHERE a.d >= p.w1), 0) AS p1
    FROM src.gsc_query_all_daily a, p
    WHERE a.page = p_page AND (a.d BETWEEN p.w1 AND p.w1 + 6 OR a.d BETWEEN p.w0 AND p.w0 + 6)
    GROUP BY a.query)
  SELECT q.query, mart.is_brand(q.query), coalesce(q.c0, 0), coalesce(q.c1, 0), q.p0, q.p1
  FROM q ORDER BY coalesce(q.c1, 0) - coalesce(q.c0, 0), coalesce(q.c0, 0) DESC, q.query LIMIT p_limit   -- ties broken: same order every time
$$;

-- 5. Page status from the URL Inspection API (inspect_pages in ga4_gsc_sync.py).
CREATE TABLE IF NOT EXISTS src.gsc_url_inspection (
    inspected_at     timestamptz NOT NULL DEFAULT now(),
    url              text NOT NULL,
    verdict          text,                   -- PASS / NEUTRAL / FAIL
    coverage_state   text,                   -- e.g. "Submitted and indexed", "Page with redirect"
    indexing_state   text,
    page_fetch_state text,
    robots_txt_state text,
    last_crawl_time  timestamptz,
    google_canonical text,
    user_canonical   text,
    PRIMARY KEY (url, inspected_at)
);
CREATE OR REPLACE VIEW mart.v_url_inspection_latest AS
SELECT DISTINCT ON (url) * FROM src.gsc_url_inspection ORDER BY url, inspected_at DESC;
