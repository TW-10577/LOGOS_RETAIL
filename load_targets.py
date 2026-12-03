#!/usr/bin/env python3
"""
Load the 月次予算 sheet of 通販5カテゴリ集計 into src.target_monthly, then derive the daily
targets in mart.target_daily with the same formulas as the workbook's 目標 sheet.

    .venv/bin/python load_targets.py --excel ../Salespage_data/通販5カテゴリ集計.xlsx
    .venv/bin/python load_targets.py --excel … --check     # also compare with the 目標 sheet

Targets can also be changed on the dashboard (目標設定, db/targets.sql). If any month in the workbook was
changed there, this script stops instead of overwriting it; --force overwrites (the on-screen history stays).

月次予算 layout (rows 4–15 = the 12 months of one 期, row 3 = headers):
  B..S   6 areas × (ALL セッション, ALL CV, Organic セッション)          typed numbers
  T..AQ  6 areas × (Direct セッション比率, Direct CVR, Paid セッション比率, Paid CVR)

目標 sheet formulas reproduced here (per day d of month m, n = days in m):
  ALL sessions / ALL cv / Organic sessions = monthly value ÷ n
  Organic cv       = Organic sessions × (ALL cv ÷ ALL sessions)
  Direct sessions  = ALL sessions × Direct セッション比率        Direct cv = Direct sessions × Direct CVR
  Paid sessions    = ALL sessions × Paid セッション比率          Paid cv   = Paid sessions × Paid CVR
Months not in 月次予算 have no target (the workbook shows "-").
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import hashlib
import os
import sys
from pathlib import Path

import openpyxl
import psycopg2
from psycopg2.extras import execute_values

AREAS = ["全体", "PC", "DIY", "中古販売", "中古買取", "サービス"]
RULE_VERSION = "目標sheet-2026-11"     # bump when the derivation changes


def col(letter: str) -> int:
    """1-based column number → 0-based index."""
    n = 0
    for ch in letter:
        n = n * 26 + ord(ch) - 64
    return n - 1


def read_monthly(path: Path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb["月次予算"]
    rows = list(ws.iter_rows(min_row=1, max_row=15, values_only=True))
    hdr_area, hdr_ch, hdr_metric = rows[0], rows[1], rows[2]
    out = []
    for r in rows[3:15]:
        m = r[0]
        if not isinstance(m, dt.datetime):
            continue
        m = m.date().replace(day=1)
        for i in range(1, len(r)):
            v = r[i]
            if not isinstance(v, (int, float)):
                continue
            area, ch, metric = hdr_area[i], hdr_ch[i], hdr_metric[i]
            metric = {"セッション": "sessions", "CV": "cv", "セッション比率": "session_share", "CVR": "cvr"}[metric]
            out.append((m, area, ch, metric, float(v)))
    return out


def derive_daily(monthly):
    """Daily targets per the 目標 sheet. Returns rows (d, area, class, metric, value)."""
    by = {(m, a, c, k): v for m, a, c, k, v in monthly}
    months = sorted({m for m, *_ in monthly})
    out = []
    for m in months:
        n = calendar.monthrange(m.year, m.month)[1]
        for a in AREAS:
            s_all = by.get((m, a, "ALL", "sessions"))
            cv_all = by.get((m, a, "ALL", "cv"))
            s_org = by.get((m, a, "Organic", "sessions"))
            if s_all is None:
                continue
            ds, dcv, dorg = s_all / n, (cv_all or 0) / n, (s_org or 0) / n
            day_vals = {("ALL", "sessions"): ds, ("ALL", "cv"): dcv, ("Organic", "sessions"): dorg,
                        ("Organic", "cv"): dorg * dcv / ds if ds else 0}
            for ch in ("Direct", "Paid"):
                share, cvr = by.get((m, a, ch, "session_share")), by.get((m, a, ch, "cvr"))
                if share is not None:
                    day_vals[(ch, "sessions")] = ds * share
                    day_vals[(ch, "cv")] = ds * share * (cvr or 0)
            for day in range(1, n + 1):
                d = m.replace(day=day)
                out += [(d, a, c, k, v) for (c, k), v in day_vals.items()]
    return out


def ensure_calendar(cur, d_from, d_to):
    rows, d = [], d_from
    while d <= d_to:
        fy = d.year - 1982 if d.month >= 8 else d.year - 1983      # 期 starts in August
        rows.append((d, fy, (d.month - 8) % 12 + 1, d.isoweekday(),
                     d - dt.timedelta(days=d.weekday()), d - dt.timedelta(days=(d.weekday() - 2) % 7),
                     d.isoweekday() >= 6))
        d += dt.timedelta(days=1)
    execute_values(cur, """INSERT INTO dim.calendar
        (d, fiscal_period, fiscal_month, weekday, week_mon_start, week_wed_start, is_weekend)
        VALUES %s ON CONFLICT (d) DO NOTHING""", rows)


def check_against_sheet(path: Path, daily) -> int:
    """Compare our daily targets with the cached values of the 目標 sheet (全体)."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    rows = list(wb["目標"].iter_rows(values_only=True))
    hdr_area, hdr_ch, hdr_metric = rows[0], rows[1], rows[2]
    ours = {(d, a, c, k): v for d, a, c, k, v in daily}
    start = rows[3][0].date() if isinstance(rows[3][0], dt.datetime) else dt.date(2025, 9, 1)
    n = bad = 0
    area = ch = None
    cols = []
    for i in range(1, len(hdr_metric)):
        area = hdr_area[i] or area
        ch = hdr_ch[i] or ch
        k = {"セッション": "sessions", "CV": "cv"}.get(hdr_metric[i])
        if k and area in AREAS:
            cols.append((i, area, ch, k))
    for ri, r in enumerate(rows[3:]):
        d = start + dt.timedelta(days=ri)
        for i, a, c, k in cols:
            v = r[i] if i < len(r) else None
            if not isinstance(v, (int, float)) or v == 0:
                continue
            mine = ours.get((d, a, c, k))
            n += 1
            if mine is None or abs(mine - v) > 1e-6 * max(1, abs(v)):
                bad += 1
                if bad <= 10:
                    print(f"  MISMATCH {d} {a} {c} {k}: sheet {v} ours {mine}")
    print(f"目標 sheet check: {n} values compared, {bad} mismatches")
    return 1 if bad else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--excel", required=True)
    ap.add_argument("--check", action="store_true", help="compare with the 目標 sheet after loading")
    ap.add_argument("--force", action="store_true", help="overwrite months that were changed on the dashboard")
    a = ap.parse_args()
    path = Path(a.excel)
    monthly = read_monthly(path)
    daily = derive_daily(monthly)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    months = sorted({m for m, *_ in monthly})
    d_from = months[0]
    d_to = months[-1].replace(day=calendar.monthrange(months[-1].year, months[-1].month)[1])

    with psycopg2.connect(os.environ["RETAIL_DB_DSN"]) as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass('meta.target_change') IS NOT NULL")
        if cur.fetchone()[0]:
            cur.execute("""SELECT c.area, c.month_start, count(*), max(s.changed_at), string_agg(DISTINCT s.changed_by, ', ')
                FROM meta.target_change c JOIN meta.target_change_set s USING (set_id)
                WHERE c.month_start BETWEEN %s AND %s GROUP BY 1, 2 ORDER BY 1, 2""", (d_from, d_to))
            edited = cur.fetchall()
            if edited and not a.force:
                print("These months were changed on the dashboard (目標設定) and would be overwritten:")
                for area, m, n, last, who in edited:
                    print(f"  {area} {m:%Y-%m}: {n} change(s), last {last:%Y-%m-%d %H:%M} by {who}")
                print("Nothing loaded. Re-run with --force to overwrite them with the workbook.")
                return 3
        cur.execute("""INSERT INTO meta.import_batch
              (source_system, file_name, sheet_name, file_sha256, period_from, period_to, loaded_by, row_count, note)
            VALUES ('MANUAL', %s, '月次予算', %s, %s, %s, 'load_targets', %s, 'typed monthly targets')
            ON CONFLICT (file_sha256, sheet_name) DO UPDATE SET loaded_at = now()
            RETURNING batch_id""", (path.name, sha, d_from, d_to, len(monthly)))
        batch = cur.fetchone()[0]
        cur.execute("DELETE FROM src.target_monthly WHERE month_start BETWEEN %s AND %s", (d_from, d_to))
        execute_values(cur, """INSERT INTO src.target_monthly
            (batch_id, month_start, area, channel_class, metric, value) VALUES %s""",
                       [(batch, *r) for r in monthly])
        ensure_calendar(cur, d_from, d_to)
        cur.execute("DELETE FROM mart.target_daily WHERE d BETWEEN %s AND %s", (d_from, d_to))
        execute_values(cur, """INSERT INTO mart.target_daily (d, area, channel_class, metric, value, rule_version)
            VALUES %s""", [(*r, RULE_VERSION) for r in daily], page_size=5000)
    print(f"月次予算: {len(monthly)} monthly values ({d_from:%Y-%m}..{d_to:%Y-%m}) → {len(daily)} daily targets")
    return check_against_sheet(path, daily) if a.check else 0


if __name__ == "__main__":
    sys.exit(main())
