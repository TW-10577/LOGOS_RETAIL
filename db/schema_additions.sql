-- Additions to Retail_Dashboard_DB/schema.sql for the API sync (ga4_gsc_sync.py).
-- Run once after schema.sql.  Both tables hold Search Console data that Google deletes after
-- 16 months, so they are kept even though the dashboard MVP does not show them yet.

CREATE TABLE IF NOT EXISTS src.gsc_site_daily (          -- whole-site totals (include anonymised queries)
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    clicks          integer NOT NULL,
    impressions     integer NOT NULL,
    ctr             numeric,
    position        numeric,
    PRIMARY KEY (d)
);

CREATE TABLE IF NOT EXISTS src.gsc_query_all_daily (     -- archive: every query x page, every day
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    query           text NOT NULL,
    page            text NOT NULL,          -- grouped with page: query-only is capped at 5,000 rows/day
    clicks          integer NOT NULL,
    impressions     integer NOT NULL,
    ctr             numeric,
    position        numeric,
    PRIMARY KEY (d, query, page)
);
CREATE INDEX IF NOT EXISTS gsc_query_all_daily_query ON src.gsc_query_all_daily (query, d);
CREATE INDEX IF NOT EXISTS gsc_query_all_daily_page ON src.gsc_query_all_daily (page, d);
