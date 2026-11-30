#!/usr/bin/env python3
"""
One-time (re-runnable) load of 注力KW集計 history for screen C.

    .venv/bin/python load_keywords.py --excel ../Salespage_data/注力KW集計20241015.xlsx

What it loads, and what it leaves to the API:
  PCチーム   GSC          → src.gsc_query_daily.position, ONLY for days the Search Console API no longer
                            holds (before the first API day); API rows are never overwritten.
             定点         → src.rank_check_daily, company ドスパラ   ('圏外' → out_of_range, '-'/'' → skipped)
             マウス 定点  → src.rank_check_daily, company マウス
  DIYチーム  nothing: its GSC columns start 2026-05-01, inside the API's 16 months; 定点 is empty.
  DIYピックアップ  目標順位 → dim.keyword.target_rank (15 DIY keywords).
Workbook values are reported at full precision, as Search Console gave them to the sheet.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import sys
from pathlib import Path

import openpyxl
import psycopg2
from psycopg2.extras import execute_values


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--excel", required=True)
    a = ap.parse_args()
    path = Path(a.excel)
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)

    conn = psycopg2.connect(os.environ["RETAIL_DB_DSN"])
    cur = conn.cursor()
    cur.execute("SELECT keyword, keyword_id FROM dim.keyword")
    kw_id = dict(cur.fetchall())
    for name, is_self in (("ドスパラ", True), ("マウス", False)):
        cur.execute("INSERT INTO dim.company (name, is_self) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING", (name, is_self))
    cur.execute("SELECT name, company_id FROM dim.company")
    co = dict(cur.fetchall())
    cur.execute("SELECT min(d) FROM src.gsc_query_daily q JOIN meta.import_batch b USING (batch_id) WHERE b.source_system = 'GSC'")
    api_start = cur.fetchone()[0] or dt.date.max

    # ── PCチーム ──
    rows = [list(r) + [None] * 40 for r in wb["PCチーム"].iter_rows(values_only=True)]
    h0, h1 = rows[0], rows[1]
    cols, kw = [], None
    for i in range(2, len(h1)):
        kw = h0[i] or kw
        if h1[i] in ("GSC", "定点", "マウス 定点") and kw in kw_id:
            cols.append((i, kw, h1[i]))
    gsc, rank, missing = [], [], sorted({h0[i] for i in range(2, len(h0)) if isinstance(h0[i], str)
                                         and not h0[i].startswith("http") and h0[i] not in kw_id})
    for r in rows[2:]:
        if not isinstance(r[1], dt.datetime):
            continue
        d = r[1].date()
        for i, k, kind in cols:
            v = r[i]
            if kind == "GSC":
                if isinstance(v, (int, float)) and d < api_start:
                    gsc.append((d, kw_id[k], float(v)))
            else:
                company = co["ドスパラ"] if kind == "定点" else co["マウス"]
                if isinstance(v, (int, float)):
                    rank.append((d, kw_id[k], company, float(v), False))
                elif isinstance(v, str) and v.strip() == "圏外":
                    rank.append((d, kw_id[k], company, None, True))

    # ── DIYピックアップ: target ranks ──
    targets = [(float(t), k) for k, t in wb["DIYピックアップ"].iter_rows(min_row=2, max_col=2, values_only=True)
               if k in kw_id and isinstance(t, (int, float))]

    def batch(sheet, kind, n, d_from, d_to, note):
        cur.execute("""INSERT INTO meta.import_batch
              (source_system, file_name, sheet_name, file_sha256, period_from, period_to, loaded_by, row_count, note)
            VALUES (%s, %s, %s, %s, %s, %s, 'load_keywords', %s, %s)
            ON CONFLICT (file_sha256, sheet_name) DO UPDATE SET loaded_at = now(), row_count = EXCLUDED.row_count
            RETURNING batch_id""", (kind, path.name, sheet, sha, d_from, d_to, n, note))
        return cur.fetchone()[0]

    all_days = [x[0] for x in gsc + rank]
    if all_days:
        from load_targets import ensure_calendar      # one calendar rule (期 from August) for every loader
        ensure_calendar(cur, min(all_days), max(all_days))
    if gsc:
        b = batch("PCチーム:GSC", "WORKBOOK_HISTORY", len(gsc), min(x[0] for x in gsc), max(x[0] for x in gsc),
                  "GSC average position before the API's 16 months; position only")
        execute_values(cur, """INSERT INTO src.gsc_query_daily (batch_id, d, keyword_id, position) VALUES %s
            ON CONFLICT (d, keyword_id) DO NOTHING""", [(b, *x) for x in gsc])
    if rank:
        b = batch("PCチーム:定点", "RANK_TOOL", len(rank), min(x[0] for x in rank), max(x[0] for x in rank),
                  "rank-tool fixed-point ranks typed into 注力KW集計 (ドスパラ, マウス)")
        execute_values(cur, """INSERT INTO src.rank_check_daily (batch_id, d, keyword_id, company_id, rank, out_of_range)
            VALUES %s ON CONFLICT (d, keyword_id, company_id) DO UPDATE
            SET batch_id = EXCLUDED.batch_id, rank = EXCLUDED.rank, out_of_range = EXCLUDED.out_of_range""",
                       [(b, *x) for x in rank])
    for t, k in targets:
        cur.execute("UPDATE dim.keyword SET target_rank = %s WHERE keyword = %s", (t, k))
    conn.commit()

    print(f"API data starts {api_start}; workbook GSC positions loaded before that: {len(gsc)}"
          + (f" ({min(x[0] for x in gsc)}..{max(x[0] for x in gsc)})" if gsc else ""))
    for name in ("ドスパラ", "マウス"):
        rs = [x for x in rank if x[2] == co[name]]
        if rs:
            print(f"定点 {name}: {len(rs)} rows ({min(x[0] for x in rs)}..{max(x[0] for x in rs)}), "
                  f"圏外 {sum(1 for x in rs if x[4])}")
    print(f"DIY target ranks: {len(targets)}")
    if missing:
        print("keywords in the sheet header that are not in dim.keyword (not loaded):", ", ".join(missing))
    return 0


if __name__ == "__main__":
    sys.exit(main())
