#!/usr/bin/env python3
"""
GA4 + Search Console -> 通販 dashboard database (Retail_Dashboard_DB/schema.sql).

Commands
  check                       Test login and access; show quota, custom GA4 dimensions, GSC sites.
  backfill --source ga4|gsc   Load history for a date range, in monthly chunks, pacing the GA4 quota.
  daily                       Re-pull the last few days (late data is corrected by upsert). For cron.
                              Jobs "hourly" (GA4) and "site_hourly" (GSC) store the same data by hour (JST).
                              Job "top_nav" (GA4) stores the pages viewed right after the top page.
  reconcile-areas --excel F   Compare API totals per area with the 通販5カテゴリ集計 workbook.
  seed-keywords --excel F     Fill dim.keyword from 注力KW集計 (only needed before the Excel loaders exist).

Every command accepts --dry-run: results are written as CSV to ./out instead of the database,
so the API side can be tested before the database exists.

Rows are upserted on each table's primary key, so running the same day twice is safe.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import logging
import os
import re
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
log = logging.getLogger("sync")

GA4_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
AREAS = ["全体", "PC", "DIY", "中古販売", "中古買取", "サービス"]

# チャネル定義 sheet of 通販5カテゴリ集計. Used only for --dry-run; with a database,
# dim.ga4_channel is the source of truth.
DEFAULT_CHANNEL_CLASS = {
    "Cross-network": "Paid", "Direct": "Direct", "Display": "Paid", "Organic Search": "Organic",
    "Paid Other": "Paid", "Paid Search": "Paid", "Paid Shopping": "Paid", "Paid Social": "Paid",
    "Paid Video": "Paid",
}

# FR-05: the client's channel group 「チャネルグループ（AI流入あり）」, the same one as the workbook's
# GA4 exports (checked 2026-12-02: 11/19 total and 11/20 Organic/Direct/Paid shares match).
# Organic Search and Direct are identical to GA4's default group; Paid and "AI Traffic" are not.
DEFAULT_CHANNEL_DIM = "sessionCustomChannelGroup:12080132152"
AI_CHANNEL = "AI Traffic"


def channel_dim(cfg) -> str:
    return cfg.get("ga4.channel_dimension", DEFAULT_CHANNEL_DIM)


MAX_REGEX_LEN = 1000  # long alternations are split into several OR-ed filters


# ───────────────────────────── config ─────────────────────────────

@dataclass
class Config:
    raw: dict
    path: Path

    @classmethod
    def load(cls, path: str) -> "Config":
        p = Path(path)
        with p.open("rb") as f:
            return cls(tomllib.load(f), p)

    def get(self, dotted: str, default=None):
        cur = self.raw
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    @property
    def dsn(self) -> str | None:
        return os.environ.get("RETAIL_DB_DSN") or self.get("db.dsn")


# ───────────────────────────── credentials ─────────────────────────────

def credentials(cfg: Config, scopes: list[str]):
    """Service-account key file if configured, otherwise Application Default Credentials
    (e.g. `gcloud auth application-default login --scopes=...`)."""
    import google.auth
    from google.oauth2 import service_account

    key = cfg.get("google.credentials") or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if key:
        return service_account.Credentials.from_service_account_file(key, scopes=scopes)
    creds, _ = google.auth.default(scopes=scopes)
    return creds


# ───────────────────────────── dates ─────────────────────────────

def parse_date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def month_chunks(d_from: dt.date, d_to: dt.date):
    cur = d_from
    while cur <= d_to:
        nxt = (cur.replace(day=1) + dt.timedelta(days=32)).replace(day=1)
        end = min(nxt - dt.timedelta(days=1), d_to)
        yield cur, end
        cur = end + dt.timedelta(days=1)


def ga4_date(s: str) -> dt.date:  # GA4 returns YYYYMMDD in the property's time zone
    return dt.date(int(s[:4]), int(s[4:6]), int(s[6:]))


def ga4_date_hour(s: str) -> tuple[dt.date, int]:  # dateHour: YYYYMMDDHH, property time zone (JST)
    return ga4_date(s[:8]), int(s[8:10])


def day_chunks(d_from: dt.date, d_to: dt.date, days: int = 1):
    d = d_from
    while d <= d_to:
        end = min(d + dt.timedelta(days=days - 1), d_to)
        yield d, end
        d = end + dt.timedelta(days=1)


def url_path(u: str) -> str:
    return urlsplit(u).path or "/" if u.startswith("http") else u


# ───────────────────────────── GA4 ─────────────────────────────

class GA4:
    def __init__(self, cfg: Config):
        from google.analytics.data_v1beta import BetaAnalyticsDataClient

        self.cfg = cfg
        self.prop = f"properties/{cfg.get('ga4.property_id')}"
        self.client = BetaAnalyticsDataClient(credentials=credentials(cfg, [GA4_SCOPE]))
        self.tokens_used = 0
        self.reserve = int(cfg.get("ga4.hourly_token_reserve", 1000))
        self.pace = bool(cfg.get("ga4.pace_quota", True))

    # -- filter helpers --
    @staticmethod
    def f_string(dim, value, match="EXACT", case_sensitive=True):
        from google.analytics.data_v1beta.types import Filter, FilterExpression
        mt = getattr(Filter.StringFilter.MatchType, match)
        return FilterExpression(filter=Filter(field_name=dim, string_filter=Filter.StringFilter(
            match_type=mt, value=value, case_sensitive=case_sensitive)))

    @staticmethod
    def f_in(dim, values):
        from google.analytics.data_v1beta.types import Filter, FilterExpression
        return FilterExpression(filter=Filter(field_name=dim, in_list_filter=Filter.InListFilter(
            values=list(values), case_sensitive=True)))

    @staticmethod
    def f_or(exprs):
        from google.analytics.data_v1beta.types import FilterExpression, FilterExpressionList
        exprs = list(exprs)
        return exprs[0] if len(exprs) == 1 else FilterExpression(
            or_group=FilterExpressionList(expressions=exprs))

    @staticmethod
    def f_and(exprs):
        from google.analytics.data_v1beta.types import FilterExpression, FilterExpressionList
        exprs = [e for e in exprs if e is not None]
        return exprs[0] if len(exprs) == 1 else FilterExpression(
            and_group=FilterExpressionList(expressions=exprs))

    # -- request with paging, quota logging and pacing --
    def report(self, dims, metrics, d_from, d_to, dim_filter=None, label=""):
        from google.analytics.data_v1beta.types import (DateRange, Dimension, Metric,
                                                        RunReportRequest)
        out, offset, page = [], 0, 100_000
        while True:
            req = RunReportRequest(
                property=self.prop,
                dimensions=[Dimension(name=d) for d in dims],
                metrics=[Metric(name=m) for m in metrics],
                date_ranges=[DateRange(start_date=d_from.isoformat(), end_date=d_to.isoformat())],
                dimension_filter=dim_filter, limit=page, offset=offset,
                return_property_quota=True,
            )
            resp = self.client.run_report(req)
            self._check(resp, label, d_from, d_to)
            for r in resp.rows:
                out.append([v.value for v in r.dimension_values] + [v.value for v in r.metric_values])
            offset += len(resp.rows)
            if offset >= resp.row_count or not resp.rows:
                return out

    def _check(self, resp, label, d_from, d_to):
        q = resp.property_quota
        used = q.tokens_per_hour.consumed
        self.tokens_used += used
        log.info("GA4 %-28s %s..%s  tokens=%d  left: day=%d hour=%d project-hour=%d",
                 label, d_from, d_to, used, q.tokens_per_day.remaining,
                 q.tokens_per_hour.remaining, q.tokens_per_project_per_hour.remaining)
        md = resp.metadata
        if md.subject_to_thresholding:
            log.warning("GA4 %s: data is THRESHOLDED (rows may be hidden) for %s..%s", label, d_from, d_to)
        if md.data_loss_from_other_row:
            log.warning("GA4 %s: some rows were grouped into '(other)' for %s..%s — use a shorter range",
                        label, d_from, d_to)
        if md.sampling_metadatas:
            log.warning("GA4 %s: result is SAMPLED for %s..%s", label, d_from, d_to)
        if q.tokens_per_day.remaining < self.reserve:
            raise QuotaStop(f"GA4 daily quota nearly used up ({q.tokens_per_day.remaining} left). "
                            f"Resume tomorrow from {d_from}.")
        if self.pace and min(q.tokens_per_hour.remaining,
                             q.tokens_per_project_per_hour.remaining) < self.reserve:
            wait = 3600 - (time.time() % 3600) + 30
            log.warning("GA4 hourly quota low — sleeping %d min until the next hour", wait // 60)
            time.sleep(wait)

    def metadata(self):
        return self.client.get_metadata(name=f"{self.prop}/metadata")


class QuotaStop(RuntimeError):
    pass


# ── area rules (集計定義) → GA4 filter ──

def split_long_regex(p: str, max_len: int = MAX_REGEX_LEN) -> list[str]:
    """Split `prefix(a|b|c…)suffix` into several equivalent patterns, each ≤ max_len.
    Works for a pattern whose alternation sits in its first top-level group."""
    if len(p) <= max_len:
        return [p]
    start = p.find("(")
    if start < 0 or (start > 0 and p[start - 1] == "\\"):
        return [p]
    depth, end, alts, cur, i = 0, None, [], "", start
    while i < len(p):
        c = p[i]
        if c == "\\":                       # keep escapes verbatim
            cur += p[i:i + 2]
            i += 2
            continue
        if c == "(":
            depth += 1
            if depth > 1:
                cur += c
        elif c == ")":
            depth -= 1
            if depth == 0:
                alts.append(cur)
                end = i
                break
            cur += c
        elif c == "|" and depth == 1:
            alts.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    if end is None or len(alts) < 2:
        return [p]
    prefix, suffix = p[:start], p[end + 1:]
    room = max_len - len(prefix) - len(suffix) - 2
    chunks, chunk = [], []
    for a in alts:
        if chunk and len("|".join(chunk + [a])) > room:
            chunks.append(chunk)
            chunk = []
        chunk.append(a)
    chunks.append(chunk)
    return [f"{prefix}({'|'.join(c)}){suffix}" for c in chunks]


def area_filter(ga: GA4, rules: list[dict], area: str, dim: str):
    exprs = []
    for r in rules:
        if r["area"] != area:
            continue
        if r["is_regex"]:   # JavaScript RegExp.test() = partial match
            exprs += [ga.f_string(dim, p, "PARTIAL_REGEXP") for p in split_long_regex(r["pattern"])]
        else:               # plain text rule = "contains"
            exprs.append(ga.f_string(dim, r["pattern"], "CONTAINS"))
    if not exprs:
        raise ValueError(f"no rules for area {area}")
    return ga.f_or(exprs)


# ───────────────────────────── Search Console ─────────────────────────────

class GSC:
    ROW_LIMIT = 25_000

    def __init__(self, cfg: Config):
        from googleapiclient.discovery import build
        self.site = cfg.get("gsc.site_url")
        self.svc = build("searchconsole", "v1", credentials=credentials(cfg, [GSC_SCOPE]),
                         cache_discovery=False)
        self.calls = 0

    def query(self, d_from, d_to, dims, filters=None):
        rows, start = [], 0
        while True:
            body = {"startDate": d_from.isoformat(), "endDate": d_to.isoformat(),
                    "dimensions": dims, "rowLimit": self.ROW_LIMIT, "startRow": start,
                    "dataState": "final", "type": "web"}
            if filters:
                body["dimensionFilterGroups"] = [{"groupType": "and", "filters": filters}]
            resp = self.svc.searchanalytics().query(siteUrl=self.site, body=body).execute(num_retries=5)
            self.calls += 1
            batch = resp.get("rows", [])
            rows += batch
            if len(batch) < self.ROW_LIMIT:
                return rows
            start += self.ROW_LIMIT

    def sites(self):
        return self.svc.sites().list().execute().get("siteEntry", [])


# ───────────────────────────── sinks ─────────────────────────────

TABLE_KEYS = {
    "src.ga4_area_channel_daily": (["d", "area", "channel_name"], ["sessions", "purchases"]),
    "src.ga4_area_total_daily": (["d", "area"], ["sessions", "purchases"]),
    "src.ga4_referral_daily": (["d", "source_medium"], ["sessions", "purchases"]),
    "src.campaign_page_daily": (["d", "page_id"], ["sessions", "active_users", "cv", "organic_sessions",
                                                   "paid_sessions", "from_top", "product_detail"]),
    "src.ga4_metric_daily": (["d", "metric_code"], ["value"]),
    "src.gsc_query_daily": (["d", "keyword_id"], ["clicks", "impressions", "ctr", "position"]),
    "src.gsc_site_daily": (["d"], ["clicks", "impressions", "ctr", "position"]),
    "src.gsc_query_all_daily": (["d", "query", "page"], ["clicks", "impressions", "ctr", "position"]),
    "src.ga4_landing_daily": (["d", "channel_name", "landing_page"], ["sessions", "purchases"]),
    "src.ga4_top_nav_daily": (["d", "channel_name", "next_page"], ["page_title", "page_views", "sessions"]),
    # hourly (db/hourly.sql); hour is 0-23 JST
    "src.ga4_area_channel_hourly": (["d", "hour", "area", "channel_name"], ["sessions", "purchases"]),
    "src.ga4_area_total_hourly": (["d", "hour", "area"], ["sessions", "purchases"]),
    "src.ga4_referral_hourly": (["d", "hour", "source_medium"], ["sessions", "purchases"]),
    "src.ga4_landing_hourly": (["d", "hour", "channel_name", "landing_page"], ["sessions", "purchases"]),
    "src.gsc_site_hourly": (["d", "hour"], ["clicks", "impressions", "ctr", "position"]),
}


class CsvSink:
    """--dry-run: append rows to ./out/<table>.csv; lookups come from the config file."""

    def __init__(self, cfg: Config, out_dir: Path):
        self.cfg, self.out = cfg, out_dir
        out_dir.mkdir(parents=True, exist_ok=True)

    def write(self, table, rows, source, job, d_from, d_to):
        if not rows:
            return 0
        keys, vals = TABLE_KEYS[table]
        f = self.out / f"{table}.csv"
        new = not f.exists()
        with f.open("a", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(keys + vals)
            for r in rows:
                w.writerow([r.get(c) for c in keys + vals])
        return len(rows)

    def channel_class(self):
        return dict(DEFAULT_CHANNEL_CLASS)

    def keywords(self):
        return [(i + 1, k) for i, k in enumerate(self.cfg.get("gsc.keywords", []))]

    def campaign_pages(self, d_from, d_to):
        out = []
        for i, p in enumerate(self.cfg.get("sale_pages", [])):
            out.append({"page_id": i + 1, "url": p["url"], "page_type": p.get("page_type", "SALE"),
                        "start": parse_date(p["start_date"]),
                        "end": parse_date(p["end_date"]) if p.get("end_date") else None})
        return out

    def ensure_metric(self, *a):
        pass

    def close(self):
        log.info("dry run: CSV files are in %s", self.out)


class PgSink:
    def __init__(self, dsn: str):
        import psycopg2
        self.conn = psycopg2.connect(dsn)
        self.conn.autocommit = False

    # dimension tables the API rows reference
    def _ensure_calendar(self, cur, d_from, d_to):
        rows, d = [], d_from
        while d <= d_to:
            fy = d.year - 1982 if d.month >= 8 else d.year - 1983      # 期 starts in August (43期 = Aug 2025)
            rows.append((d, fy, (d.month - 8) % 12 + 1, d.isoweekday(),
                         d - dt.timedelta(days=d.weekday()),
                         d - dt.timedelta(days=(d.weekday() - 2) % 7),
                         d.isoweekday() >= 6))
            d += dt.timedelta(days=1)
        from psycopg2.extras import execute_values
        execute_values(cur, """INSERT INTO dim.calendar
            (d, fiscal_period, fiscal_month, weekday, week_mon_start, week_wed_start, is_weekend)
            VALUES %s ON CONFLICT (d) DO NOTHING""", rows)

    def _ensure_dims(self, cur, table, rows):
        from psycopg2.extras import execute_values
        if table.startswith("src.ga4_area"):
            execute_values(cur, "INSERT INTO dim.site_area (area) VALUES %s ON CONFLICT DO NOTHING",
                           [(a,) for a in AREAS])
        if table in ("src.ga4_area_channel_daily", "src.ga4_area_channel_hourly"):
            chans = sorted({r["channel_name"] for r in rows})
            cur.execute("SELECT channel_name FROM dim.ga4_channel WHERE channel_name = ANY(%s)", (chans,))
            known = {c for (c,) in cur.fetchall()}
            new = [c for c in chans if c not in known]
            if new:
                log.warning("New GA4 channel(s) added to dim.ga4_channel with no class, "
                            "is_reviewed=false — classify them: %s", new)
                execute_values(cur, """INSERT INTO dim.ga4_channel (channel_name, channel_class, is_reviewed)
                                       VALUES %s ON CONFLICT DO NOTHING""", [(c, None, False) for c in new])

    def write(self, table, rows, source, job, d_from, d_to):
        if not rows:
            return 0
        from psycopg2.extras import execute_values
        keys, vals = TABLE_KEYS[table]
        payload = json.dumps(rows, default=str, sort_keys=True).encode()
        sha = hashlib.sha256(payload).hexdigest()
        with self.conn, self.conn.cursor() as cur:
            self._ensure_calendar(cur, min(r["d"] for r in rows), max(r["d"] for r in rows))
            self._ensure_dims(cur, table, rows)
            cur.execute("""INSERT INTO meta.import_batch
                  (source_system, file_name, sheet_name, file_sha256, period_from, period_to,
                   loaded_by, row_count, note)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (file_sha256, sheet_name) DO UPDATE SET loaded_at = now()
                RETURNING batch_id""",
                        (source, f"api:{job}", table, sha, d_from, d_to, "ga4_gsc_sync",
                         len(rows), "API pull; identical payload reuses the batch"))
            batch_id = cur.fetchone()[0]
            cols = ["batch_id"] + keys + vals
            sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in ["batch_id"] + vals)
            execute_values(cur, f"""INSERT INTO {table} ({', '.join(cols)}) VALUES %s
                                    ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {sets}""",
                           [[batch_id] + [r.get(c) for c in keys + vals] for r in rows], page_size=5000)
        return len(rows)

    def channel_class(self):
        with self.conn, self.conn.cursor() as cur:
            cur.execute("SELECT channel_name, channel_class FROM dim.ga4_channel")
            got = dict(cur.fetchall())
        return got or dict(DEFAULT_CHANNEL_CLASS)

    def keywords(self):
        with self.conn, self.conn.cursor() as cur:
            cur.execute("SELECT keyword_id, keyword FROM dim.keyword WHERE is_active ORDER BY keyword_id")
            return cur.fetchall()

    def campaign_pages(self, d_from, d_to):
        with self.conn, self.conn.cursor() as cur:
            cur.execute("""SELECT page_id, url, page_type, start_date, end_date FROM dim.campaign_page
                           WHERE url IS NOT NULL AND start_date <= %s
                             AND (end_date IS NULL OR end_date >= %s)""", (d_to, d_from))
            return [dict(zip(["page_id", "url", "page_type", "start", "end"], r)) for r in cur.fetchall()]

    def ensure_metric(self, code, block, device, label):
        with self.conn, self.conn.cursor() as cur:
            cur.execute("""INSERT INTO dim.ga4_metric (metric_code, block, device, label_ja, source_column)
                           VALUES (%s, %s, %s, %s, 'API') ON CONFLICT DO NOTHING""",
                        (code, block, device, label))

    def close(self):
        self.conn.close()


# ───────────────────────────── GA4 jobs ─────────────────────────────

def ga4_area_channel(ga: GA4, sink, cfg: Config, d_from, d_to):
    """通販5カテゴリ集計: sessions and purchases per day × area × channel, plus the GA4 total per
    area (GA4's total is NOT the sum of its channel rows, so it is pulled separately)."""
    rules = json.loads((HERE / cfg.get("ga4.area_rules_file", "area_rules.json")).read_text("utf-8"))
    page_dim = cfg.get("ga4.area_page_dimension", "landingPagePlusQueryString")
    n = 0
    # Only 全体 by default: the workbook's PC/DIY/… figures come from GA4 segments the API cannot
    # reproduce (reconcile 2026-10: 全体 exact, areas -9%..-75% by landing page). Add areas in
    # config [ga4] areas = [...] once their definition is agreed with the SEO team.
    for area in cfg.get("ga4.areas", ["全体"]):
        flt = None if area == "全体" else area_filter(ga, rules, area, page_dim)
        rows = ga.report(["date", channel_dim(cfg)], ["sessions", "ecommercePurchases"],
                         d_from, d_to, flt, f"area/channel {area}")
        n += sink.write("src.ga4_area_channel_daily",
                        [{"d": ga4_date(r[0]), "area": area, "channel_name": r[1],
                          "sessions": int(r[2]), "purchases": int(r[3])} for r in rows],
                        "GA4", "ga4_area_channel", d_from, d_to)
        rows = ga.report(["date"], ["sessions", "ecommercePurchases"], d_from, d_to, flt, f"area total {area}")
        n += sink.write("src.ga4_area_total_daily",
                        [{"d": ga4_date(r[0]), "area": area, "sessions": int(r[1]),
                          "purchases": int(r[2])} for r in rows],
                        "GA4", "ga4_area_total", d_from, d_to)
    return n


def ga4_referral(ga: GA4, sink, cfg: Config, d_from, d_to):
    """AIRAWデータ (FR-01c): sessions and purchases of the channel "AI Traffic" of the client's channel
    group, per day × source / medium — the same rows as the workbook's export (11/1: all 10 rows,
    1,361 sessions / 28 purchases, incl. "chatgpt / cpc" and "perplexity / (not set)").
    Brands are assigned in the database (dim.ai_source_rule), not here."""
    flt = ga.f_string(channel_dim(cfg), cfg.get("ga4.ai_channel", AI_CHANNEL))
    rows = ga.report(["date", "sessionSourceMedium"], ["sessions", "ecommercePurchases"],
                     d_from, d_to, flt, "AI referrals")
    return sink.write("src.ga4_referral_daily",
                      [{"d": ga4_date(r[0]), "source_medium": r[1], "sessions": int(r[2]),
                        "purchases": int(r[3])} for r in rows],
                      "GA4", "ga4_referral", d_from, d_to)


def merge_rows(rows, keys, vals):
    """Add up rows that share a key. GA4 can return both an empty landingPage and a literal '(not set)'
    on the same day (seen in 2023 data); both are stored as '(not set)', which would make one upsert
    batch hit the same key twice."""
    acc: dict[tuple, dict] = {}
    for r in rows:
        k = tuple(r[c] for c in keys)
        if k in acc:
            for v in vals:
                acc[k][v] += r[v]
        else:
            acc[k] = dict(r)
    return list(acc.values())


def ga4_landing(ga: GA4, sink, cfg: Config, d_from, d_to):
    """Screen B (F1): organic-search sessions and purchases per day × landing page (path, no query
    string). Organic only, to keep the page list small enough to avoid GA4's '(other)' row."""
    flt = ga.f_string(channel_dim(cfg), "Organic Search")   # identical in the default group
    rows = ga.report(["date", "landingPage"], ["sessions", "ecommercePurchases"], d_from, d_to, flt,
                     "organic landing pages")
    return sink.write("src.ga4_landing_daily", merge_rows(
                      [{"d": ga4_date(r[0]), "channel_name": "Organic Search", "landing_page": r[1] or "(not set)",
                        "sessions": int(r[2]), "purchases": int(r[3])} for r in rows],
                      *TABLE_KEYS["src.ga4_landing_daily"]),
                      "GA4", "ga4_landing", d_from, d_to)


def ga4_sale_pages(ga: GA4, sink, cfg: Config, d_from, d_to):
    """セールページGA4自動取得 / campaign workbook: one row per day × campaign page.
      sessions, active_users  sessions / users that viewed the page (閲覧)
      cv, organic, paid       sessions that LANDED on the page (流入, 流入経路)
      from_top                sessions viewing the page with the TOP page as referrer
      product_detail          sessions viewing a product page with this page as referrer"""
    pages = sink.campaign_pages(d_from, d_to)
    if not pages:
        log.info("sale pages: no page with a URL in this period — skipped")
        return 0
    by_path = {}
    for p in pages:
        by_path.setdefault(url_path(p["url"]), []).append(p)
    paths = sorted(by_path)
    cls = sink.channel_class()
    acc: dict[tuple, dict] = {}

    def put(path, d, **kv):
        for p in by_path.get(path, []):
            if p["start"] <= d and (p["end"] is None or d <= p["end"]):
                row = acc.setdefault((d, p["page_id"]), {"d": d, "page_id": p["page_id"]})
                for k, v in kv.items():
                    row[k] = (row.get(k) or 0) + v

    for r in ga.report(["date", "pagePath"], ["sessions", "activeUsers"], d_from, d_to,
                       ga.f_in("pagePath", paths), "sale pages: viewed"):
        put(r[1], ga4_date(r[0]), sessions=int(r[2]), active_users=int(r[3]))

    for r in ga.report(["date", "landingPage", channel_dim(cfg)], ["sessions", "ecommercePurchases"],
                       d_from, d_to, ga.f_in("landingPage", paths), "sale pages: landing"):
        d, c, s, cv = ga4_date(r[0]), cls.get(r[2]), int(r[3]), int(r[4])
        put(r[1], d, cv=cv, organic_sessions=s if c == "Organic" else 0, paid_sessions=s if c == "Paid" else 0)

    top_urls = cfg.get("ga4.top_page_urls", ["https://www.dospara.co.jp/"])
    for r in ga.report(["date", "pagePath"], ["sessions"], d_from, d_to,
                       ga.f_and([ga.f_in("pagePath", paths), ga.f_in("pageReferrer", top_urls)]),
                       "sale pages: from TOP"):
        put(r[1], ga4_date(r[0]), from_top=int(r[2]))

    prod = cfg.get("ga4.product_page_regex")
    if prod:
        ref_re = "^https?://[^/]+(" + "|".join(re.escape(p) for p in paths) + r")(\?.*)?$"
        for r in ga.report(["date", "pageReferrer"], ["sessions"], d_from, d_to,
                           ga.f_and([ga.f_string("pagePathPlusQueryString", prod, "PARTIAL_REGEXP"),
                                     ga.f_string("pageReferrer", ref_re, "FULL_REGEXP")]),
                           "sale pages: to product"):
            put(url_path(r[1]), ga4_date(r[0]), product_detail=int(r[2]))

    return sink.write("src.campaign_page_daily", list(acc.values()), "GA4", "ga4_sale_pages", d_from, d_to)


def ga4_funnel(ga: GA4, sink, cfg: Config, d_from, d_to):
    """GA4_日次: users per funnel step per day and device. Steps come from [[ga4_funnel_steps]] in
    the config. These are page counts, not a sequential funnel exploration — reconcile against
    GA4_日次 before relying on them (see README)."""
    steps = cfg.get("ga4_funnel_steps", [])
    if not steps:
        log.info("funnel: no [[ga4_funnel_steps]] configured — skipped")
        return 0
    rows = []
    for s in steps:
        flt = ga.f_string(s["dimension"], s["value"], s.get("match", "PARTIAL_REGEXP"))
        # two requests per step: by device, and the all-device total (users are not additive)
        by_dev = ga.report(["date", "deviceCategory"], [s.get("metric", "activeUsers")], d_from, d_to, flt,
                           f"funnel {s['metric_code']} by device")
        total = ga.report(["date"], [s.get("metric", "activeUsers")], d_from, d_to, flt,
                          f"funnel {s['metric_code']} total")
        for dev in ("all", "desktop", "mobile"):
            code = s["metric_code"].format(device=dev)
            sink.ensure_metric(code, s.get("block", "PC funnel"), dev, s.get("label_ja", code))
        for r in total:
            rows.append({"d": ga4_date(r[0]), "metric_code": s["metric_code"].format(device="all"),
                         "value": int(r[1])})
        for r in by_dev:
            if r[1] in ("desktop", "mobile"):
                rows.append({"d": ga4_date(r[0]), "metric_code": s["metric_code"].format(device=r[1]),
                             "value": int(r[2])})
    return sink.write("src.ga4_metric_daily", rows, "GA4", "ga4_funnel", d_from, d_to)


def hourly_report(ga: GA4, dims, metrics, d_from, d_to, flt, label):
    """ga.report for a dateHour query. Over a long range GA4 folds the long tail into one '(other)'
    row (seen with a month of hours x channels); then the range is pulled again one day at a time."""
    rows = ga.report(dims, metrics, d_from, d_to, flt, label)
    if any(r[0] == "(other)" for r in rows):
        if d_from < d_to:
            log.info("GA4 %s: '(other)' row for %s..%s — pulling one day at a time", label, d_from, d_to)
            return [r for a, b in day_chunks(d_from, d_to)
                    for r in hourly_report(ga, dims, metrics, a, b, flt, label)]
        log.warning("GA4 %s: '(other)' row left out for %s", label, d_from)
        rows = [r for r in rows if r[0] != "(other)"]
    return rows


HOURLY_CHUNK_DAYS = 7    # a month per request produced '(other)' rows; a week did not


def ga4_hourly(ga: GA4, sink, cfg: Config, d_from, d_to):
    """Time of day: the rows of "area" and "referral" split by hour (dateHour, JST).
    About 400 rows a day, ~25 MB a year; history can be backfilled like the daily tables.
    NOTE: hourly sessions add up to ~7% more than the daily figure (a session crossing an hour
    boundary counts in both hours); purchases add up exactly."""
    return sum(_ga4_hourly(ga, sink, cfg, a, b) for a, b in day_chunks(d_from, d_to, HOURLY_CHUNK_DAYS))


def _ga4_hourly(ga: GA4, sink, cfg: Config, d_from, d_to):
    n = 0
    for area in cfg.get("ga4.areas", ["全体"]):
        rules = json.loads((HERE / cfg.get("ga4.area_rules_file", "area_rules.json")).read_text("utf-8")) \
            if area != "全体" else None
        flt = None if area == "全体" else area_filter(
            ga, rules, area, cfg.get("ga4.area_page_dimension", "landingPagePlusQueryString"))
        rows = hourly_report(ga, ["dateHour", channel_dim(cfg)], ["sessions", "ecommercePurchases"],
                              d_from, d_to, flt, f"hourly area/channel {area}")
        n += sink.write("src.ga4_area_channel_hourly",
                        [{"d": dh[0], "hour": dh[1], "area": area, "channel_name": r[1],
                          "sessions": int(r[2]), "purchases": int(r[3])}
                         for r in rows for dh in [ga4_date_hour(r[0])]],
                        "GA4", "ga4_hourly", d_from, d_to)
        rows = hourly_report(ga, ["dateHour"], ["sessions", "ecommercePurchases"], d_from, d_to, flt,
                              f"hourly area total {area}")
        n += sink.write("src.ga4_area_total_hourly",
                        [{"d": dh[0], "hour": dh[1], "area": area, "sessions": int(r[1]),
                          "purchases": int(r[2])} for r in rows for dh in [ga4_date_hour(r[0])]],
                        "GA4", "ga4_hourly", d_from, d_to)
    flt = ga.f_string(channel_dim(cfg), cfg.get("ga4.ai_channel", AI_CHANNEL))
    rows = hourly_report(ga, ["dateHour", "sessionSourceMedium"], ["sessions", "ecommercePurchases"],
                         d_from, d_to, flt, "hourly AI referrals")
    n += sink.write("src.ga4_referral_hourly",
                    [{"d": dh[0], "hour": dh[1], "source_medium": r[1], "sessions": int(r[2]),
                      "purchases": int(r[3])} for r in rows for dh in [ga4_date_hour(r[0])]],
                    "GA4", "ga4_hourly", d_from, d_to)
    return n


def ga4_landing_hourly(ga: GA4, sink, cfg: Config, d_from, d_to):
    """Organic landing pages per hour. OPT-IN: ~14,000 rows a day (~1.1 GB a year).
    Pulled one day at a time so GA4 does not fold the long tail into '(other)'."""
    flt = ga.f_string(channel_dim(cfg), "Organic Search")
    n = 0
    for a, b in day_chunks(d_from, d_to):
        rows = hourly_report(ga, ["dateHour", "landingPage"], ["sessions", "ecommercePurchases"], a, b, flt,
                         "hourly organic landing pages")
        n += sink.write("src.ga4_landing_hourly", merge_rows(
                        [{"d": dh[0], "hour": dh[1], "channel_name": "Organic Search",
                          "landing_page": r[1] or "(not set)", "sessions": int(r[2]), "purchases": int(r[3])}
                         for r in rows for dh in [ga4_date_hour(r[0])]],
                        *TABLE_KEYS["src.ga4_landing_hourly"]),
                        "GA4", "ga4_landing_hourly", a, b)
    return n


TOP_NAV_CHUNK_DAYS = 7
TOP_NAV_MIN_VIEWS = 3   # rows below this (per day × channel × page) are folded into '(other)'


def top_referrer_filter(ga: GA4, cfg: Config):
    """pageReferrer = one of [ga4] top_page_urls, also with a query string or fragment (?utm=…, ?srsltid=…:
    an exact match misses about a third of the clicks)."""
    urls = cfg.get("ga4.top_page_urls", ["https://www.dospara.co.jp/"])
    alt = "|".join(re.escape(u.rstrip("/")) + "/" for u in urls)
    return ga.f_string("pageReferrer", f"^({alt})([?#].*)?$", "FULL_REGEXP")


def ga4_top_nav(ga: GA4, sink, cfg: Config, d_from, d_to):
    """Clicks from the top page: page views per day × channel × next page whose previous page was the
    top page, plus the next page's most-viewed title that day. Every destination is kept (sale pages
    change each season), small ones folded into '(other)'. Pulled a week at a time, and a week that GA4
    still groups into its own '(other)' row (busy sale weeks) is pulled again day by day."""
    flt = top_referrer_filter(ga, cfg)

    def pull(a, b):
        t = ga.report(["date", "pagePath", "pageTitle"], ["screenPageViews"], a, b, flt, "top nav: titles")
        p = ga.report(["date", channel_dim(cfg), "pagePath"], ["screenPageViews", "sessions"], a, b, flt,
                      "top nav: pages")
        return t, p, any(r[1] == "(other)" for r in t) or any(r[2] == "(other)" for r in p)

    n = 0
    for a, b in day_chunks(d_from, d_to, TOP_NAV_CHUNK_DAYS):
        t, p, grouped = pull(a, b)
        if grouped and a < b:
            log.info("top nav: %s..%s grouped by GA4 — pulling day by day", a, b)
            t, p = [], []
            for d, _ in day_chunks(a, b, 1):
                t1, p1, g1 = pull(d, d)
                t += t1; p += p1
                if g1:
                    log.warning("top nav: %s still has a GA4 '(other)' row (kept as '(other)')", d)
        titles: dict[tuple, tuple] = {}
        for r in t:
            k, v = (ga4_date(r[0]), r[1] or "(not set)"), int(r[3])
            if v > titles.get(k, ("", -1))[1]:
                titles[k] = (r[2], v)
        rows = []
        for r in p:
            d, page, v = ga4_date(r[0]), r[2] or "(not set)", int(r[3])
            small = v < TOP_NAV_MIN_VIEWS
            rows.append({"d": d, "channel_name": r[1] or "(not set)", "next_page": "(other)" if small else page,
                         "page_title": None if small else titles.get((d, page), (None,))[0],
                         "page_views": v, "sessions": int(r[4])})
        n += sink.write("src.ga4_top_nav_daily", merge_rows(rows, TABLE_KEYS["src.ga4_top_nav_daily"][0],
                                                            ["page_views", "sessions"]),
                        "GA4", "ga4_top_nav", a, b)
    return n


GA4_JOBS = {"area": ga4_area_channel, "landing": ga4_landing, "referral": ga4_referral,
            "sale_pages": ga4_sale_pages, "funnel": ga4_funnel,
            "hourly": ga4_hourly, "landing_hourly": ga4_landing_hourly, "top_nav": ga4_top_nav}


# ───────────────────────────── GSC jobs ─────────────────────────────

def _gsc_vals(r):
    return {"clicks": int(r["clicks"]), "impressions": int(r["impressions"]),
            "ctr": r["ctr"], "position": r["position"]}


def gsc_keywords(gsc: GSC, sink, cfg, d_from, d_to):
    """注力KW集計: one row per day × tracked keyword (exact query match)."""
    kws = sink.keywords()
    if not kws:
        log.warning("GSC keywords: dim.keyword is empty — run seed-keywords or load 注力KW集計 first")
        return 0
    rows = []
    for kid, kw in kws:
        for r in gsc.query(d_from, d_to, ["date"],
                           [{"dimension": "query", "operator": "equals", "expression": kw}]):
            rows.append({"d": parse_date(r["keys"][0]), "keyword_id": kid, **_gsc_vals(r)})
    log.info("GSC keywords: %d keywords, %d rows, %d API calls so far", len(kws), len(rows), gsc.calls)
    return sink.write("src.gsc_query_daily", rows, "GSC", "gsc_keywords", d_from, d_to)


def gsc_site(gsc: GSC, sink, cfg, d_from, d_to):
    """Whole-site totals per day (includes anonymised queries, unlike the per-query table)."""
    rows = [{"d": parse_date(r["keys"][0]), **_gsc_vals(r)} for r in gsc.query(d_from, d_to, ["date"])]
    return sink.write("src.gsc_site_daily", rows, "GSC", "gsc_site", d_from, d_to)


def gsc_all_queries(gsc: GSC, sink, cfg, d_from, d_to):
    """Archive of every query x page per day. Search Console deletes data after 16 months, so this
    is the only way to keep it. Pulled one day at a time, paged until exhausted.
    Grouped by query AND page: grouped by query alone the API stops at 5,000 rows a day
    (measured 2026-11-27: query-only 5,000 rows / 24,922 clicks on 2026-11-18; query x page
    pages past 25,000 rows), so query-only would lose the long tail for good."""
    if not cfg.get("gsc.archive_all_queries", True):
        return 0
    n, d = 0, d_from
    while d <= d_to:
        rows = [{"d": d, "query": r["keys"][0], "page": r["keys"][1], **_gsc_vals(r)}
                for r in gsc.query(d, d, ["query", "page"])]
        n += sink.write("src.gsc_query_all_daily", rows, "GSC", "gsc_all_queries", d, d)
        d += dt.timedelta(days=1)
    log.info("GSC all queries x pages: %d rows", n)
    return n


GSC_HOURLY_DAYS = 10   # Search Console keeps hourly data for about 10 days


def gsc_site_hourly(gsc: GSC, sink, cfg, d_from, d_to):
    """Whole-site clicks / impressions per hour (dataState hourly_all: preliminary, ~10 days kept).
    Ignores the requested range: always re-pulls the hours Google still has, converted from Pacific
    time to JST. Runs only for a range that ends in the last 3 days (the daily run, or the last
    chunk of a backfill), so a backfill does not pull the same hours once per monthly chunk.
    Not additive with gsc_site_daily: hours are JST (daily rows are Pacific days) and preliminary."""
    from zoneinfo import ZoneInfo
    today = dt.date.today()
    if d_to < today - dt.timedelta(days=3):
        return 0
    body = {"startDate": (today - dt.timedelta(days=GSC_HOURLY_DAYS + 1)).isoformat(),
            "endDate": today.isoformat(), "dimensions": ["hour"], "rowLimit": GSC.ROW_LIMIT,
            "dataState": "hourly_all", "type": "web"}
    resp = gsc.svc.searchanalytics().query(siteUrl=gsc.site, body=body).execute(num_retries=5)
    gsc.calls += 1
    jst, rows = ZoneInfo("Asia/Tokyo"), []
    for r in resp.get("rows", []):
        t = dt.datetime.fromisoformat(r["keys"][0]).astimezone(jst)   # e.g. 2026-12-03T11:00:00-08:00
        rows.append({"d": t.date(), "hour": t.hour, **_gsc_vals(r)})
    if not rows:
        return 0
    return sink.write("src.gsc_site_hourly", rows, "GSC", "gsc_site_hourly",
                      min(r["d"] for r in rows), max(r["d"] for r in rows))


GSC_JOBS = {"keywords": gsc_keywords, "site": gsc_site, "all_queries": gsc_all_queries,
            "site_hourly": gsc_site_hourly}


# ───────────────────────────── commands ─────────────────────────────

def make_sink(cfg, args):
    if args.dry_run:
        return CsvSink(cfg, Path(args.out))
    if not cfg.dsn:
        sys.exit("No database: set [db].dsn in the config or RETAIL_DB_DSN, or use --dry-run")
    return PgSink(cfg.dsn)


def run_jobs(source, cfg, sink, jobs, d_from, d_to, chunked=True):
    total = 0
    if source == "ga4":
        ga = GA4(cfg)
        for name in jobs:
            for a, b in (month_chunks(d_from, d_to) if chunked else [(d_from, d_to)]):
                total += GA4_JOBS[name](ga, sink, cfg, a, b)
        log.info("GA4 done: %d rows written, %d tokens used", total, ga.tokens_used)
    else:
        gsc = GSC(cfg)
        for name in jobs:
            for a, b in (month_chunks(d_from, d_to) if chunked else [(d_from, d_to)]):
                total += GSC_JOBS[name](gsc, sink, cfg, a, b)
        log.info("GSC done: %d rows written, %d API calls", total, gsc.calls)
    return total


def cmd_check(cfg, args):
    ok = True
    try:
        ga = GA4(cfg)
        y = dt.date.today() - dt.timedelta(days=1)
        rows = ga.report(["date"], ["sessions"], y, y, label="check")
        log.info("GA4 OK — property %s, sessions yesterday: %s", cfg.get("ga4.property_id"),
                 rows[0][1] if rows else 0)
        md = ga.metadata()
        custom = [d.api_name for d in md.dimensions if d.custom_definition]
        log.info("GA4 custom dimensions (%d): %s", len(custom), ", ".join(custom) or "-")
        log.info("GA4 custom metrics: %s",
                 ", ".join(m.api_name for m in md.metrics if m.custom_definition) or "-")
    except Exception as e:  # noqa: BLE001
        ok = False
        log.error("GA4 FAILED: %s", e)
    try:
        gsc = GSC(cfg)
        sites = gsc.sites()
        for s in sites:
            log.info("GSC site: %-40s %s", s["siteUrl"], s["permissionLevel"])
        if cfg.get("gsc.site_url") not in {s["siteUrl"] for s in sites}:
            ok = False
            log.error("GSC: %s is not in the list above — add this account as a user in Search Console",
                      cfg.get("gsc.site_url"))
    except Exception as e:  # noqa: BLE001
        ok = False
        log.error("GSC FAILED: %s", e)
    return 0 if ok else 1


def cmd_backfill(cfg, args):
    sink = make_sink(cfg, args)
    today = dt.date.today()
    if args.source == "gsc":
        d_from = parse_date(args.date_from) if args.date_from else today - dt.timedelta(days=486)  # 16 months
        d_to = parse_date(args.date_to) if args.date_to else today - dt.timedelta(days=3)
        jobs = args.jobs.split(",") if args.jobs else list(GSC_JOBS)
    else:
        d_from = parse_date(args.date_from or cfg.get("ga4.backfill_from", "2024-07-01"))
        d_to = parse_date(args.date_to) if args.date_to else today - dt.timedelta(days=1)
        jobs = args.jobs.split(",") if args.jobs else cfg.get("ga4.jobs", ["area", "sale_pages"])
    log.info("backfill %s %s..%s jobs=%s", args.source, d_from, d_to, jobs)
    try:
        run_jobs(args.source, cfg, sink, jobs, d_from, d_to)
    except QuotaStop as e:
        log.error("%s", e)
        return 2
    finally:
        sink.close()
    return 0


def refresh_summaries(sink, d_from, d_to):
    """Rebuild screen B's weekly page and brand summaries for the weeks just pulled."""
    conn = getattr(sink, "conn", None)
    if conn is None:            # --dry-run
        return
    with conn, conn.cursor() as cur:
        cur.execute("SELECT mart.refresh_gsc_summaries(%s, %s)", (d_from, d_to))
        log.info("GSC weekly summaries refreshed %s..%s (%s page-weeks)", d_from, d_to, cur.fetchone()[0])


def cmd_inspect(cfg, args):
    """Screen B, page status: URL Inspection for the pages that lost the most clicks.

    Default: the last full week's top --limit pages (vs --compare).
    --all-weeks: every week in the archive, the top --limit pages against BOTH the previous week and
    the same week last year (where last year exists) — the same lists screen B shows.
    --skip-days N: do not re-inspect a URL inspected in the last N days.
    The result is the page's status TODAY (Google gives no history), which is what explains an old loss:
    the page has since moved, or was removed.
    Quota: 2,000 inspections a day per property; --max caps one run (default 1,500)."""
    import psycopg2
    gsc = GSC(cfg)
    conn = psycopg2.connect(cfg.dsn)
    with conn, conn.cursor() as cur:
        if args.all_weeks:
            cur.execute("""
                WITH b AS (SELECT min(week_start) lo, max(week_start) hi FROM mart.gsc_page_weekly),
                ws AS (SELECT w::date wk FROM b, generate_series(b.lo + 7, b.hi, '7 days') w),
                p AS (SELECT page, ws.wk FROM ws, LATERAL mart.b_pages(ws.wk, 'prev', %(lim)s)
                      UNION ALL
                      SELECT page, ws.wk FROM ws, b, LATERAL mart.b_pages(ws.wk, 'ly', %(lim)s)
                      WHERE ws.wk >= b.lo + 364)
                SELECT page FROM p GROUP BY page ORDER BY max(wk) DESC, page""", {"lim": args.limit})
            scope = "all weeks"
        else:
            week = args.week or (dt.date.today() - dt.timedelta(days=dt.date.today().weekday() + 7)).isoformat()
            cur.execute("SELECT page FROM mart.b_pages(%s, %s, %s)", (week, args.compare, args.limit))
            scope = f"week {week} vs {args.compare}"
        pages = [r[0] for r in cur.fetchall()]
        if args.skip_days:
            cur.execute("SELECT url FROM mart.v_url_inspection_latest WHERE inspected_at > now() - %s * interval '1 day'",
                        (args.skip_days,))
            recent = {r[0] for r in cur.fetchall()}
            skipped = sum(p in recent for p in pages)
            pages = [p for p in pages if p not in recent]
        else:
            skipped = 0
        if len(pages) > args.max:
            log.warning("%d pages to inspect; this run does the first %d (rerun tomorrow for the rest)", len(pages), args.max)
            pages = pages[:args.max]
        log.info("URL inspection (%s): %d to inspect, %d inspected recently and skipped", scope, len(pages), skipped)
        n = 0
        for k, url in enumerate(pages, 1):
            try:
                res = gsc.svc.urlInspection().index().inspect(
                    body={"inspectionUrl": url, "siteUrl": gsc.site, "languageCode": "ja"}).execute(num_retries=3)
            except Exception as e:  # noqa: BLE001
                log.error("URL inspection failed for %s: %s", url, e)
                continue
            r = res.get("inspectionResult", {}).get("indexStatusResult", {})
            cur.execute("""INSERT INTO src.gsc_url_inspection
                (url, verdict, coverage_state, indexing_state, page_fetch_state, robots_txt_state,
                 last_crawl_time, google_canonical, user_canonical)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                        (url, r.get("verdict"), r.get("coverageState"), r.get("indexingState"),
                         r.get("pageFetchState"), r.get("robotsTxtState"), r.get("lastCrawlTime"),
                         r.get("googleCanonical"), r.get("userCanonical")))
            conn.commit()
            n += 1
            if k % 50 == 0:
                log.info("  %d / %d", k, len(pages))
            time.sleep(0.12)        # stay under 600 inspections a minute
        log.info("URL inspection (%s): %d of %d pages inspected", scope, n, len(pages))
    return 0 if n == len(pages) else 1


def cmd_daily(cfg, args):
    """GA4: re-pull the last N days (late hits are corrected); GSC: last N days of FINAL data."""
    sink = make_sink(cfg, args)
    today = dt.date.today()
    rc = 0
    errors: list[str] = []
    try:
        if cfg.get("ga4.property_id"):
            n = int(cfg.get("schedule.ga4_lookback_days", 4))
            try:
                run_jobs("ga4", cfg, sink, cfg.get("ga4.jobs", ["area", "landing", "referral", "hourly", "top_nav"]),
                         today - dt.timedelta(days=n), today - dt.timedelta(days=1), chunked=False)
            except Exception as e:  # noqa: BLE001 — one source failing must not stop the other
                rc = 1
                errors.append(f"GA4: {e}")
                log.exception("GA4 daily failed: %s", e)
        if cfg.get("gsc.site_url"):
            n = int(cfg.get("schedule.gsc_lookback_days", 7))
            try:
                run_jobs("gsc", cfg, sink, cfg.get("gsc.jobs", list(GSC_JOBS)),
                         today - dt.timedelta(days=n + 2), today - dt.timedelta(days=3), chunked=False)
                refresh_summaries(sink, today - dt.timedelta(days=n + 2), today - dt.timedelta(days=3))
            except Exception as e:  # noqa: BLE001
                rc = 1
                errors.append(f"Search Console: {e}")
                log.exception("GSC daily failed: %s", e)
        if getattr(sink, "conn", None) is not None:
            try:
                bad = run_checks(cfg, sink, errors)
                rc = rc or (1 if bad else 0)
            except Exception as e:  # noqa: BLE001
                rc = 1
                log.exception("run checks failed: %s", e)
    finally:
        sink.close()
    return rc


def run_checks(cfg, sink, errors) -> list[dict]:
    """FR-25: checks after every daily run, stored in meta.run_check (shown on the dashboard);
    warnings and failures are also posted to [alert] webhook_url when one is configured."""
    with sink.conn, sink.conn.cursor() as cur:
        cur.execute("SELECT * FROM meta.run_daily_checks(%s)", (errors or None,))
        cols = [c.name for c in cur.description]
        results = [dict(zip(cols, r)) for r in cur.fetchall()]
    bad = [r for r in results if r["status"] != "ok"]
    for r in results:
        (log.info if r["status"] == "ok" else log.warning)("check %-18s %-5s %s", r["check_code"], r["status"], r["detail"])
    url = cfg.get("alert.webhook_url") or os.environ.get("ALERT_WEBHOOK_URL")
    if bad and url:
        import urllib.request
        text = "通販SEOダッシュボード: 日次更新のチェックで問題があります\n" + "\n".join(
            f"・[{r['status']}] {r['title_ja']}: {r['detail']}" for r in bad)
        try:
            req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(),
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=20)
            log.info("alert sent to the webhook (%d issue(s))", len(bad))
        except Exception as e:  # noqa: BLE001
            log.error("alert webhook failed: %s", e)
    return bad


def cmd_reconcile(cfg, args):
    """Compare the API's per-area totals with columns L–N (GA4総計) of the area sheets in 通販5カテゴリ集計."""
    import openpyxl
    wb = openpyxl.load_workbook(args.excel, read_only=True, data_only=True)
    d_from, d_to = parse_date(args.date_from), parse_date(args.date_to)
    excel = {}
    for area in AREAS:
        for r in wb[area].iter_rows(min_row=4, min_col=12, max_col=14, values_only=True):
            if r[0] is None:
                continue
            s = str(int(r[0])) if isinstance(r[0], (int, float)) else str(r[0]).replace("-", "")[:8]
            d = ga4_date(s)
            if d_from <= d <= d_to:
                excel[(d, area)] = (r[1], r[2])
    ga = GA4(cfg)
    rules = json.loads((HERE / cfg.get("ga4.area_rules_file", "area_rules.json")).read_text("utf-8"))
    page_dim = cfg.get("ga4.area_page_dimension", "landingPagePlusQueryString")
    print(f"page dimension: {page_dim}\n{'date':10} {'area':6} {'xl sess':>9} {'api sess':>9} {'diff':>7}"
          f" {'xl cv':>7} {'api cv':>7} {'diff':>7}")
    summary = []
    for area in AREAS:
        flt = None if area == "全体" else area_filter(ga, rules, area, page_dim)
        tot = [0, 0, 0, 0]
        for r in ga.report(["date"], ["sessions", "ecommercePurchases"], d_from, d_to, flt, f"reconcile {area}"):
            d = ga4_date(r[0])
            xs, xc = excel.get((d, area), (None, None))
            s, c = int(r[1]), int(r[2])
            pct = lambda a, b: f"{(b - a) / a:+.1%}" if a else "-"   # noqa: E731
            print(f"{d} {area:6} {xs or '-':>9} {s:>9} {pct(xs, s):>7} {xc or '-':>7} {c:>7} {pct(xc, c):>7}")
            if xs:
                tot[0] += int(xs); tot[1] += s; tot[2] += int(xc or 0); tot[3] += c
        summary.append((area, *tot))
    print("\nSUMMARY (days present in both)")
    for area, xs, s, xc, c in summary:
        print(f"{area:6} sessions xl {xs:>10,} api {s:>10,} {pct(xs, s):>7} | cv xl {xc:>7,} api {c:>7,} {pct(xc, c):>7}")
    return 0


def cmd_seed_keywords(cfg, args):
    """Read keyword headers from 注力KW集計 (PCチーム / DIYチーム, row 1) into dim.keyword."""
    import openpyxl
    wb = openpyxl.load_workbook(args.excel, read_only=True, data_only=True)
    kws = []
    for sheet, team in (("PCチーム", "PC"), ("DIYチーム", "DIY")):
        row1 = next(wb[sheet].iter_rows(max_row=1, values_only=True))
        for v in row1[2:]:
            if isinstance(v, str) and v.strip() and not v.startswith("http") and v.strip() != "日付":
                kws.append((v.strip(), team))
    if args.dry_run:
        for k in kws:
            print(*k, sep="\t")
        return 0
    import psycopg2
    with psycopg2.connect(cfg.dsn) as conn, conn.cursor() as cur:
        for k, team in kws:
            cur.execute("INSERT INTO dim.keyword (keyword, team) VALUES (%s, %s) ON CONFLICT (keyword) DO NOTHING",
                        (k, team))
    log.info("dim.keyword: %d keywords from %s", len(kws), args.excel)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "config.toml"))
    ap.add_argument("--dry-run", action="store_true", help="write CSV to --out instead of the database")
    ap.add_argument("--out", default=str(HERE / "out"))
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check")
    b = sub.add_parser("backfill")
    b.add_argument("--source", choices=["ga4", "gsc"], required=True)
    b.add_argument("--from", dest="date_from")
    b.add_argument("--to", dest="date_to")
    b.add_argument("--jobs", help=f"GA4: {','.join(GA4_JOBS)}  GSC: {','.join(GSC_JOBS)}")
    sub.add_parser("daily")
    r = sub.add_parser("reconcile-areas")
    r.add_argument("--excel", required=True)
    r.add_argument("--from", dest="date_from", required=True)
    r.add_argument("--to", dest="date_to", required=True)
    i = sub.add_parser("inspect-pages")
    i.add_argument("--week", help="Monday of the week (default: last full week)")
    i.add_argument("--compare", choices=["ly", "prev"], default="ly")
    i.add_argument("--limit", type=int, default=20, help="top N pages per week and comparison")
    i.add_argument("--all-weeks", action="store_true", help="every week in the archive, both comparisons")
    i.add_argument("--skip-days", type=int, default=0, help="skip URLs inspected in the last N days")
    i.add_argument("--max", type=int, default=1500, help="cap on inspections in one run (quota 2,000/day)")
    s = sub.add_parser("seed-keywords")
    s.add_argument("--excel", required=True)
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(HERE / "sync.log", encoding="utf-8")])
    cfg = Config.load(args.config)
    cmds = {"check": cmd_check, "backfill": cmd_backfill, "daily": cmd_daily,
            "reconcile-areas": cmd_reconcile, "seed-keywords": cmd_seed_keywords,
            "inspect-pages": cmd_inspect}
    return cmds[args.cmd](cfg, args)


if __name__ == "__main__":
    sys.exit(main())
