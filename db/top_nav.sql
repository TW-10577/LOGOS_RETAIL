-- Clicks from the top page (ga4_gsc_sync.py job "top_nav").
-- One row per day × channel × next page: page views whose previous page (GA4 pageReferrer) was the
-- top page ([ga4] top_page_urls, with or without a query string), and the sessions with such a view.
--   next_page   pagePath of the page viewed after the top page (path only, no query string).
--               '(other)' = pages with ≤2 views that day in that channel, folded so totals still add up.
--   page_title  the title GA4 saw most often for that page that day (so a reused URL such as
--               /event/pc-customize.html shows which campaign it was on each day).
-- Not stored anywhere else: landing pages are the FIRST page of a visit, these are the second.
-- Run after schema.sql. Safe to run again.

CREATE TABLE IF NOT EXISTS src.ga4_top_nav_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    channel_name    text NOT NULL,
    next_page       text NOT NULL,
    page_title      text,
    page_views      integer NOT NULL,
    sessions        integer NOT NULL,
    PRIMARY KEY (d, channel_name, next_page)
);
CREATE INDEX IF NOT EXISTS ga4_top_nav_daily_page ON src.ga4_top_nav_daily (next_page, d);
