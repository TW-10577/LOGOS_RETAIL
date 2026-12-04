-- Hourly tables for time-of-day analysis (ga4_gsc_sync.py jobs "hourly", "landing_hourly", "site_hourly").
-- Same rows as the matching *_daily tables, split by hour. `hour` is 0–23 in JST:
--   GA4 returns dateHour in the property's time zone (Asia/Tokyo);
--   Search Console returns Pacific time, which the sync converts to JST before storing.
-- Run after schema.sql / schema_additions.sql. Safe to run again.

CREATE TABLE IF NOT EXISTS src.ga4_area_channel_hourly (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    hour            smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
    area            text NOT NULL REFERENCES dim.site_area,
    channel_name    text NOT NULL REFERENCES dim.ga4_channel,
    sessions        integer NOT NULL,
    purchases       integer NOT NULL,
    PRIMARY KEY (d, hour, area, channel_name)
);

-- GA4's own total per hour (not the sum of the channel rows, as for the daily table).
CREATE TABLE IF NOT EXISTS src.ga4_area_total_hourly (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    hour            smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
    area            text NOT NULL REFERENCES dim.site_area,
    sessions        integer NOT NULL,
    purchases       integer NOT NULL,
    PRIMARY KEY (d, hour, area)
);

-- AI Traffic by source / medium per hour.
CREATE TABLE IF NOT EXISTS src.ga4_referral_hourly (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    hour            smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
    source_medium   text NOT NULL,
    sessions        integer NOT NULL,
    purchases       integer NOT NULL,
    PRIMARY KEY (d, hour, source_medium)
);

-- Organic landing pages per hour. OPT-IN (job "landing_hourly"): ~14,000 rows a day, ~1.1 GB a year.
CREATE TABLE IF NOT EXISTS src.ga4_landing_hourly (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    hour            smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
    channel_name    text NOT NULL,
    landing_page    text NOT NULL,
    sessions        integer NOT NULL,
    purchases       integer NOT NULL,
    PRIMARY KEY (d, hour, channel_name, landing_page)
);

-- Search Console whole-site totals per hour. Google keeps hourly data for ~10 days only and it is
-- preliminary ("hourly_all"), so this table starts the day the job was switched on and each run
-- overwrites the last 10 days.
CREATE TABLE IF NOT EXISTS src.gsc_site_hourly (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,     -- JST
    hour            smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
    clicks          integer NOT NULL,
    impressions     integer NOT NULL,
    ctr             numeric,
    position        numeric,
    PRIMARY KEY (d, hour)
);

-- ───────────────────────── screen A, tab 時間帯 (GA4 only) ─────────────────────────
-- Hourly sessions / CV per channel class, like mart.v_channel_daily: ALL = GA4's own total,
-- the classes = sums of the channel rows ('Other' = channels with no class).
CREATE OR REPLACE VIEW mart.v_channel_hourly AS
SELECT t.d, t.hour, t.area, 'ALL'::text AS channel_class, t.sessions, t.purchases AS cv
FROM src.ga4_area_total_hourly t
UNION ALL
SELECT c.d, c.hour, c.area, COALESCE(g.channel_class, 'Other'), sum(c.sessions), sum(c.purchases)
FROM src.ga4_area_channel_hourly c LEFT JOIN dim.ga4_channel g USING (channel_name)
GROUP BY c.d, c.hour, c.area, COALESCE(g.channel_class, 'Other');

DROP FUNCTION IF EXISTS app.hour_profile(date, date, text);   -- replaced by app.a_hourly_grid

-- Weekday × hour: average sessions / CV per hour over the period. weekday 1 = Monday … 7 = Sunday.
CREATE OR REPLACE FUNCTION app.a_hourly_grid(p_from date, p_to date, p_channel text DEFAULT 'ALL',
                                             p_area text DEFAULT '全体')
RETURNS TABLE (weekday smallint, hour smallint, days integer, sessions numeric, cv numeric, cvr numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT extract(isodow FROM v.d)::smallint, v.hour, count(*)::int,
         round(avg(v.sessions), 1), round(avg(v.cv), 2),
         round(sum(v.cv)::numeric / nullif(sum(v.sessions), 0), 5)
    FROM mart.v_channel_hourly v
   WHERE v.area = p_area AND v.channel_class = p_channel AND v.d BETWEEN p_from AND p_to
   GROUP BY 1, 2 ORDER BY 1, 2
$$;

-- Hour of day: average per day over the period, and the same for a comparison:
--   one day   → the same weekday of the 4 weeks before;
--   a period  → the same number of days just before it.
CREATE OR REPLACE FUNCTION app.a_hourly_line(p_from date, p_to date, p_channel text DEFAULT 'ALL',
                                             p_area text DEFAULT '全体')
RETURNS TABLE (hour smallint, sessions numeric, cv numeric, cmp_sessions numeric, cmp_cv numeric,
               days integer, cmp_days integer)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  WITH cmp(d) AS (
    SELECT p_from - 7 * k FROM generate_series(1, 4) k WHERE p_from = p_to
    UNION ALL
    SELECT g::date FROM generate_series(p_from - (p_to - p_from + 1), p_from - 1, interval '1 day') g
     WHERE p_from < p_to),
  v AS (SELECT * FROM mart.v_channel_hourly WHERE area = p_area AND channel_class = p_channel),
  a AS (SELECT v.hour, avg(v.sessions) s, avg(v.cv) c, count(*) n FROM v
         WHERE v.d BETWEEN p_from AND p_to GROUP BY 1),
  b AS (SELECT v.hour, avg(v.sessions) s, avg(v.cv) c, count(*) n FROM v JOIN cmp USING (d) GROUP BY 1)
  SELECT h::smallint, round(a.s, 1), round(a.c, 2), round(b.s, 1), round(b.c, 2), a.n::int, b.n::int
    FROM generate_series(0, 23) h LEFT JOIN a ON a.hour = h LEFT JOIN b ON b.hour = h
   ORDER BY 1
$$;

REVOKE EXECUTE ON FUNCTION app.a_hourly_grid(date, date, text, text), app.a_hourly_line(date, date, text, text) FROM PUBLIC;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dashboard_reader') THEN
    EXECUTE 'GRANT EXECUTE ON FUNCTION app.a_hourly_grid(date, date, text, text), app.a_hourly_line(date, date, text, text) TO dashboard_reader';
  END IF;
END $$;
