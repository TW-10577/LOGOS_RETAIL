#!/usr/bin/env python3
"""
Load reference rules into the database (re-runnable):
  area_rules.json (集計定義 › const CATEGORY_RULES) → dim.area_url_rule, in the sheet's order.
Brand words are seeded by db/screen_b.sql (dim.brand_term); edit that table to change them.

    .venv/bin/python load_reference.py
"""
import json
import os
import sys
from pathlib import Path

import psycopg2

HERE = Path(__file__).resolve().parent


def main() -> int:
    rules = json.loads((HERE / "area_rules.json").read_text("utf-8"))
    with psycopg2.connect(os.environ["RETAIL_DB_DSN"]) as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM dim.area_url_rule")
        bad = 0
        for i, r in enumerate(rules, 1):
            pattern = r["pattern"]
            if r["is_regex"]:
                try:   # JavaScript regex → PostgreSQL ARE; the rules use only syntax both accept
                    cur.execute("SAVEPOINT s; SELECT '' ~ %s; RELEASE SAVEPOINT s;", (pattern,))
                except psycopg2.Error as e:
                    cur.execute("ROLLBACK TO SAVEPOINT s")
                    print(f"rule {i} ({r['area']}) not valid in PostgreSQL, skipped: {e.pgerror.strip()[:120]}")
                    bad += 1
                    continue
            cur.execute("INSERT INTO dim.area_url_rule (ord, area, pattern, is_regex) VALUES (%s, %s, %s, %s)",
                        (i, r["area"], pattern, r["is_regex"]))
    print(f"area URL rules: {len(rules) - bad} loaded, {bad} skipped")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
