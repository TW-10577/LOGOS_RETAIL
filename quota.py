#!/usr/bin/env python3
"""
GA4 / Search Console quota and token usage.

  scripts/run.sh-style:  .venv/bin/python quota.py            live quota + our usage today
                         .venv/bin/python quota.py --days 7   our usage for the last 7 days
                         .venv/bin/python quota.py --no-live  read sync.log only (no API call)

LIVE  makes one tiny GA4 request (yesterday's sessions, 1 row, ~1 token) with returnPropertyQuota
      and prints every quota bucket Google reports. "Remaining" is for the whole property, so it
      also reflects use by other people and tools (Looker Studio, the Sheets add-on, 1課's script).
OURS  sums the tokens our own runs logged in sync.log ("GA4 ... tokens=N" lines), by day and hour,
      and the Search Console API calls ("GSC done: ... N API calls").

Search Console has no token quota (limits are calls per minute), so only call counts are shown.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Standard (non-360) GA4 property limits, as published by Google.
LIMITS = {"tokens_per_day": 200_000, "tokens_per_hour": 40_000, "tokens_per_project_per_hour": 14_000,
          "concurrent_requests": 10, "server_errors_per_project_per_hour": 10,
          "potentially_thresholded_requests_per_hour": 120}
LABELS = {"tokens_per_day": "Tokens / day (property)",
          "tokens_per_hour": "Tokens / hour (property)",
          "tokens_per_project_per_hour": "Tokens / hour (our project)",
          "concurrent_requests": "Concurrent requests",
          "server_errors_per_project_per_hour": "Server errors / hour",
          "potentially_thresholded_requests_per_hour": "Thresholded requests / hour"}

GA4_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}):\d{2}:\d{2},\d+ INFO\s+GA4 .*?tokens=(\d+)")
GSC_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2}) \d{2}:.*GSC done: .*?(\d+) API calls")


def live(config: str) -> int:
    sys.path.insert(0, str(HERE))
    import ga4_gsc_sync as g
    from google.analytics.data_v1beta.types import DateRange, Dimension, Metric, RunReportRequest

    cfg = g.Config.load(config)
    ga = g.GA4(cfg)
    y = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    resp = ga.client.run_report(RunReportRequest(
        property=ga.prop, dimensions=[Dimension(name="date")], metrics=[Metric(name="sessions")],
        date_ranges=[DateRange(start_date=y, end_date=y)], limit=1, return_property_quota=True))
    q = resp.property_quota
    print(f"LIVE  GA4 property {cfg.get('ga4.property_id')}  (this check cost "
          f"{q.tokens_per_hour.consumed} token)\n")
    print(f"{'bucket':32} {'limit':>9} {'remaining':>10} {'used':>9} {'used %':>7}  half-limit")
    worst = 0.0
    for key, limit in LIMITS.items():
        b = getattr(q, key)
        rem = b.remaining
        used = limit - rem
        pct = used / limit * 100 if limit else 0
        worst = max(worst, pct) if key.startswith("tokens") else worst
        flag = "OVER HALF" if pct > 50 else "ok"
        print(f"{LABELS[key]:32} {limit:>9,} {rem:>10,} {used:>9,} {pct:>6.1f}%  {flag}")
    print("\n'used' = limit - remaining, i.e. everyone's use of the property, not only ours.")
    return 1 if worst > 50 else 0


def ours(log_path: Path, days: int) -> None:
    if not log_path.exists():
        print(f"\nOURS  no {log_path.name} yet")
        return
    since = dt.date.today() - dt.timedelta(days=days - 1)
    per_day, per_hour, gsc_calls = defaultdict(int), defaultdict(int), defaultdict(int)
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if m := GA4_LINE.match(line):
            d = dt.date.fromisoformat(m[1])
            if d >= since:
                per_day[d] += int(m[3])
                per_hour[(d, m[2])] += int(m[3])
        elif m := GSC_LINE.match(line):
            d = dt.date.fromisoformat(m[1])
            if d >= since:
                gsc_calls[d] += int(m[2])
    print(f"\nOURS  from {log_path.name}, last {days} day(s)")
    print(f"{'date':10} {'GA4 tokens':>11} {'% of day':>9} {'peak hour':>10} {'peak tokens':>12} "
          f"{'% of proj-hr':>13} {'GSC calls':>10}")
    for d in sorted(set(per_day) | set(gsc_calls)):
        hours = {h: t for (dd, h), t in per_hour.items() if dd == d}
        ph, pt = max(hours.items(), key=lambda x: x[1]) if hours else ("-", 0)
        print(f"{d} {per_day[d]:>11,} {per_day[d] / LIMITS['tokens_per_day'] * 100:>8.2f}% "
              f"{ph + ':00' if hours else '-':>10} {pt:>12,} "
              f"{pt / LIMITS['tokens_per_project_per_hour'] * 100:>12.1f}% {gsc_calls[d]:>10,}")
    if not per_day and not gsc_calls:
        print("(no API use logged in this period)")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "config.toml"))
    ap.add_argument("--log", default=str(HERE / "sync.log"))
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--no-live", action="store_true", help="only read sync.log; make no API call")
    a = ap.parse_args()
    rc = 0 if a.no_live else live(a.config)
    ours(Path(a.log), a.days)
    return rc


if __name__ == "__main__":
    sys.exit(main())
