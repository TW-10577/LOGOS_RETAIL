#!/usr/bin/env python3
"""
Check screen A's calculations against the workbook they replace (cached values of 通販5カテゴリ集計).

    .venv/bin/python verify_screen_a.py --excel ../Salespage_data/通販5カテゴリ集計.xlsx

Compares, for 全体 × ALL / Organic / Direct / Paid × sessions / CV:
  日次  value, 昨年対比 (same date, 365 days back), 目標対比
  週次  value, 昨年対比 (364 days back), 目標対比
  月次  value, 昨年対比 (same month a year earlier), 目標対比
  進捗確認 the live block (rows 21–25) at its own check date.
A difference is expected only where GA4 revised a day after the workbook was exported, so the
report separates "exact" from "within 0.5 %" and lists the rest.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import sys

import openpyxl
import psycopg2

# 全体 block of 日次 / 週次 / 月次: (column of the value, channel class, metric). Ratios follow at +1, +2.
COLS = [(1, "ALL", "sessions"), (4, "ALL", "cv"), (7, "Organic", "sessions"), (10, "Organic", "cv"),
        (13, "Direct", "sessions"), (16, "Direct", "cv"), (19, "Paid", "sessions"), (22, "Paid", "cv")]


def num(v):
    return v if isinstance(v, (int, float)) else None


class Tally:
    def __init__(self, name):
        self.name, self.n, self.exact, self.close, self.bad = name, 0, 0, 0, []

    def add(self, key, xl, db, rel_tol_exact=1e-9, close=0.005):
        if xl is None or db is None:
            return
        self.n += 1
        diff = abs(float(db) - float(xl)) / max(abs(float(xl)), 1e-12)
        if diff <= rel_tol_exact or abs(float(db) - float(xl)) < 1e-6:
            self.exact += 1
        elif diff <= close:
            self.close += 1
        else:
            self.bad.append((key, xl, db))

    def report(self):
        print(f"{self.name:10} compared {self.n:6}  exact {self.exact:6}  within 0.5% {self.close:4}  other {len(self.bad):4}")
        for k, x, d in self.bad[:8]:
            print(f"    {k}: workbook {x}  ours {d}")


def sheet_rows(wb, name):
    return list(wb[name].iter_rows(values_only=True))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--excel", required=True)
    a = ap.parse_args()
    wb = openpyxl.load_workbook(a.excel, read_only=True, data_only=True)
    conn = psycopg2.connect(os.environ["RETAIL_DB_DSN"])
    cur = conn.cursor()

    def fetch(sql, *p):
        cur.execute(sql, p)
        return cur.fetchall()

    daily = {(d, c): r for d, c, *r in fetch("""
        SELECT d, channel_class, sessions, cv, target_sessions, target_cv, ly_date_sessions, ly_date_cv
        FROM mart.v_a_daily WHERE area = '全体'""")}
    weekly = {(d, c): r for d, c, *r in fetch("""
        SELECT week_start, channel_class, sessions, cv, target_sessions, target_cv, ly_sessions, ly_cv
        FROM mart.v_a_weekly WHERE area = '全体'""")}
    monthly = {(d, c): r for d, c, *r in fetch("""
        SELECT month_start, channel_class, sessions, cv, target_sessions, target_cv, ly_sessions, ly_cv
        FROM mart.v_a_monthly WHERE area = '全体'""")}

    rc = 0
    for name, table, rows in (("日次", daily, sheet_rows(wb, "日次")),
                              ("週次", weekly, sheet_rows(wb, "週次")),
                              ("月次", monthly, sheet_rows(wb, "月次"))):
        t_val, t_ly, t_tg = Tally(name + " 値"), Tally(name + " 昨年"), Tally(name + " 目標")
        start = dt.date(2025, 9, 1)
        for i, r in enumerate(rows[3:]):
            if name == "日次":
                d = start + dt.timedelta(days=i)
            else:
                d = r[0].date() if isinstance(r[0], dt.datetime) else None
            if d is None:
                continue
            for c, ch, metric in COLS:
                if c >= len(r) or num(r[c]) is None:
                    continue
                db = table.get((d, ch))
                if not db:
                    continue
                val, tgt, ly = (db[0], db[2], db[4]) if metric == "sessions" else (db[1], db[3], db[5])
                key = f"{d} {ch} {metric}"
                t_val.add(key, r[c], val)
                if num(r[c + 1]) is not None and ly:
                    t_ly.add(key + " 昨年対比", r[c + 1], float(val) / float(ly))
                if num(r[c + 2]) is not None and tgt:
                    t_tg.add(key + " 目標対比", r[c + 2], float(val) / float(tgt))
        for t in (t_val, t_ly, t_tg):
            t.report()
            rc |= bool(t.bad)

    # 進捗確認, live block: B21 = check date; rows 23 オーガニック, 24 全体, 25 広告; columns B..I
    pr = sheet_rows(wb, "進捗確認")
    asof = pr[20][1].date()
    fc = {c: r for c, *r in fetch("""SELECT channel_class, month_target, target_to_date, actual_to_date,
                                            progress, landing, gap, days_left, per_day
                                     FROM mart.a_forecast(%s)""", asof)}
    t = Tally("進捗確認")
    for row, ch in ((22, "Organic"), (23, "ALL"), (24, "Paid")):
        x = pr[row]
        for j, label in enumerate(["月目標", "目標累計", "実績累計", "進捗", "着地見込み", "目標差", "残日数", "1日当たり"]):
            t.add(f"{asof} {ch} {label}", num(x[1 + j]), fc[ch][j])
    t.report()
    print(f"(進捗確認 check date in the workbook: {asof})")
    return 1 if rc else 0


if __name__ == "__main__":
    sys.exit(main())
