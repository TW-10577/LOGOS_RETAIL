# GA4 + Search Console → 通販 dashboard DB

`ga4_gsc_sync.py` pulls GA4 and Search Console data through their APIs and upserts it into the tables
of [`db/schema.sql`](db/schema.sql) (plus two archive tables in [`db/schema_additions.sql`](db/schema_additions.sql)).
Background, limits and the storage decision are in the report (`GA4_GSC_API_report`).

| Job | Replaces (today, by hand) | Table |
|---|---|---|
| GA4 `area` | 通販5カテゴリ集計 › 全体 / PC / DIY / 中古販売 / 中古買取 / サービス | `src.ga4_area_channel_daily`, `src.ga4_area_total_daily` |
| GA4 `sale_pages` | セールページGA4自動取得, GA4 part of キャンペーンページデータ集計 | `src.campaign_page_daily` |
| GA4 `referral` | 通販5カテゴリ集計 › AIRAWデータ | `src.ga4_referral_daily` |
| GA4 `funnel` | PC商品詳細ページ › GA4_日次 (disabled until step URLs are confirmed) | `src.ga4_metric_daily` |
| GSC `keywords` | 注力KW集計 › GSC columns | `src.gsc_query_daily` |
| GSC `site` | — (new: whole-site totals) | `src.gsc_site_daily` |
| GSC `all_queries` | — (new: archive, GSC deletes after 16 months) | `src.gsc_query_all_daily` |

Not covered (not in the APIs): rank-tool columns 定点 / マウス 定点, Clarity, USERGRAM, orders (ISM/T2).

## Setup (once)

```bash
cd LOGOS_Retail_Department
scripts/setup.sh      # .env (generated DB password), config.toml, .venv, PostgreSQL in Docker, schema, seed
```

`setup.sh` is safe to re-run. The database is the `ga4-gsc-postgres` container on `127.0.0.1:15435`,
database `retail_dashboard`, user `retail`; the password and `RETAIL_DB_DSN` are in `.env` (gitignored).
`scripts/run.sh <command>` runs the sync with `.env` loaded — use it instead of calling Python directly.

**Login.** Cloud project `plucky-paratext-515807-u0`, service account
`logos-dashboard@plucky-paratext-515807-u0.iam.gserviceaccount.com`. Service-account **key
creation is blocked by company policy**, so the script runs *as* the service account through
impersonation — no key file exists anywhere. Leave `[google] credentials` commented out in `config.toml`.

1. In the Cloud project, enable *Google Analytics Data API*, *Google Search Console API* and
   *IAM Service Account Credentials API*.
2. On the service account › Principals with access, grant your own Google account
   **Service Account Token Creator**.
3. The client adds the service-account email as **Viewer** on GA4 property 289742651 and
   **Restricted** on the Search Console property.
4. Log in (writes `~/.config/gcloud/application_default_credentials.json` — a secret, never share it):

```bash
gcloud auth application-default login --impersonate-service-account=logos-dashboard@plucky-paratext-515807-u0.iam.gserviceaccount.com
```

Fallback while the client has not added the service account, if your own account has access:

```bash
gcloud auth application-default login --scopes=https://www.googleapis.com/auth/analytics.readonly,https://www.googleapis.com/auth/webmasters.readonly,https://www.googleapis.com/auth/cloud-platform
gcloud auth application-default set-quota-project plucky-paratext-515807-u0
```

The service-account email is an identifier, not a secret.

**Database**: created by `setup.sh` (schema + `db/seed.sql`: GA4 channel classes from チャネル定義, site areas).

## Order of first use

```bash
scripts/run.sh check                          # login, access, quota, custom GA4 dimensions, GSC sites
scripts/run.sh reconcile-areas --excel "../Salespage_data/通販5カテゴリ集計.xlsx" --from 2026-10-01 --to 2026-10-31
scripts/run.sh --dry-run backfill --source ga4 --from 2026-10-01 --to 2026-10-07   # CSV in ./out
scripts/run.sh seed-keywords --excel "../Salespage_data/注力KW集計20241015.xlsx"   # done 2026-11-26: 39 keywords
scripts/run.sh backfill --source gsc            # all 16 months GSC still holds — do this FIRST
scripts/run.sh backfill --source ga4            # from backfill_from (2024-07-01) to yesterday
scripts/run.sh daily
```

`reconcile-areas` decides `area_page_dimension`: if the landing-page numbers do not match the
workbook closely enough, the area definition has to be agreed with the SEO team (see the report).

## Screen A (集客サマリー) — targets and calculations

```bash
set -a; source .env; set +a
.venv/bin/python load_targets.py --excel ../Salespage_data/通販5カテゴリ集計.xlsx --check   # 月次予算 → daily targets
.venv/bin/python verify_screen_a.py --excel ../Salespage_data/通販5カテゴリ集計.xlsx        # compare with 日次/週次/月次/進捗確認
```

`db/screen_a.sql` (applied by `setup.sh`) holds the calculations of 日次 / 週次 / 月次 / 進捗確認 and rules ①②:

| Object | Workbook equivalent |
|---|---|
| `mart.v_channel_daily` | 日次 values per channel class (ALL = GA4 total, not the sum of channels) |
| `mart.v_a_daily` | 日次 with 目標, last year by same date (365 d) **and** same weekday (364 d) — rule pending |
| `mart.v_a_weekly` / `mart.v_a_monthly` | 週次 (Mon–Sun, 364 d back) / 月次 (same month last year), plus shares and previous week |
| `mart.a_forecast(asof)` | 進捗確認 (着地見込み, 目標差, 残日数, 1日当たり追加必要) |
| `mart.a_fy_progress(asof)` | 月次予算 上期合計 / 下期合計 / 合計 against year-to-date |
| `mart.seo_rules(week_start)` | SEO team rules ① and ② (thresholds in `rule.condition`, provisional) |

Verified 2026-11-27: daily targets 17,520/17,520 equal to the 目標 sheet; channel grouping reproduces 日次
from the workbook's own pasted rows 2,586/2,586; 進捗確認 24/24 (19 exact, 5 within 0.5 %). Remaining
differences are GA4 re-attributing old traffic between channels after the workbook was exported
(e.g. 2025-09-01 Display 9,321 → 8,231, Unassigned 4,490 → 5,979) and the workbook's partial November.

## Screens B and C — Search Console drill-down and keywords

```bash
set -a; source .env; set +a
.venv/bin/python load_keywords.py --excel ../Salespage_data/注力KW集計20241015.xlsx   # once: history before the API + 定点 + DIY targets
.venv/bin/python load_reference.py                                                    # 集計定義 URL rules → dim.area_url_rule
scripts/run.sh backfill --source ga4 --jobs landing --from 2025-07-28                 # organic landing pages (done 2026-11-27: 149 tokens)
scripts/run.sh inspect-pages --week 2026-11-16 --limit 20                             # URL Inspection for the pages that lost most clicks
```

| Object | Screen | What |
|---|---|---|
| `mart.b_search_totals(week, 'ly'\|'prev')` | B-1 | site clicks, impressions, CTR, weighted position vs comparison week |
| `mart.b_brand(week, …)` | B-2 | brand (`dim.brand_term`) vs other queries |
| `mart.b_pages(week, …, limit)` | B-3 | pages by lost clicks, area tag (集計定義), GA4 organic sessions, possible new URL |
| `mart.b_page_queries(page, week, …)` | B-4 | queries of one page |
| `mart.v_url_inspection_latest` | B-5 | index state, redirect / canonical, last crawl (`inspect-pages`) |
| `mart.gsc_page_weekly`, `mart.gsc_brand_daily` | B | weekly summaries of the 20M-row archive; `daily` refreshes them |
| `mart.v_keyword_weekly` / `_monthly`, `mart.keyword_movers(week)` | C | weighted position, change, CTR, 定点 / マウス 定点, target status |

Weekly job (Search Console's last week is complete by Thursday):

```cron
# every week's top 40 pages; a page is re-inspected after 28 days (Google: 2,000 inspections/day)
0 13 * * 4 "<repo>/scripts/run.sh" inspect-pages --all-weeks --limit 40 --skip-days 28 >> "<repo>/cron.log" 2>&1
```

## Dashboard login and signup

`webapp/run.sh` serves the dashboard on http://127.0.0.1:8091. Every page and API call (including
`/api/docs`) needs a login; without one, pages go to `/login` and API calls return 401.

- **Sign up** at `/signup` (or the 新規登録 / Sign up tab): any valid email address + a password of at least
  8 characters; after signing up you are taken back to the Log in tab and log in with the new account (open signup, decided 2026-12-01).
  Emails are not verified (no mail server), so anyone who can reach the site can create an account.
  At most 10 signups per address per hour.
- **Log in** at `/login` with email + password (email not case-sensitive). There is no "forgot password";
  an admin resets it with `users.py passwd`.

Admin commands (work while the server runs, no restart; they read `AUTH_DB_DSN` from `.env`):

```bash
.venv/bin/python webapp/users.py list                # all accounts, and whether made by signup or admin
.venv/bin/python webapp/users.py add <email>         # asks for the password (min. 8 characters)
.venv/bin/python webapp/users.py passwd <email>      # new password; ends that user's open sessions
.venv/bin/python webapp/users.py remove <email>      # deletes the login; ends its sessions
.venv/bin/python webapp/users.py logout-all          # everyone has to log in again
```

- Accounts are stored in PostgreSQL, schema `auth` (`db/auth.sql`): table `auth.app_user` (email, scrypt
  password hash, session version, signup/admin, created/changed) and `auth.setting` (the cookie-signing secret).
  The website reaches them through its own login `dashboard_auth` (`AUTH_DB_DSN` in `.env`, created by
  `setup.sh`), which can use only those two tables; `dashboard_reader` cannot see the `auth` schema.
  Accounts are included in database backups (hashes only); `restore_db.sh` re-applies the grants.
- A session lasts 12 hours (`SESSION_HOURS` in `.env` to change it). The cookie is signed, HttpOnly,
  SameSite=strict; set `COOKIE_SECURE=1` when serving over https.
- 5 wrong passwords for one email address from one address within 10 minutes lock it for the rest of those 10 minutes.

## The read layer for the dashboard (`app` schema)

The frontend / API reads **only** `app.*` functions, logging in as `dashboard_reader`
(`APP_DB_DSN` in `.env`, created by `setup.sh`). That user can call `app.*` and nothing else: it cannot
read `src`, `mart`, `dim`, `meta`, `rule`, and cannot change settings. Built by `db/app.sql`.

| Function | Screen block |
|---|---|
| `app.data_freshness()` | "as of" labels on every screen |
| `app.settings()` | current settings and rule thresholds |
| `app.a_channels(grain, start)` — grain `day`/`week`/`month` | A: KPI cards + channel table (target, 〇△×, last year, previous period, shares) |
| `app.a_trend(from, to, channel)` | A: daily chart (actual, target, last year) |
| `app.a_forecast(asof)` | A: month-end forecast (進捗確認) |
| `app.a_fy_progress(asof)` | A: 44期 progress (year to date, half, year) |
| `app.a_rules(week)` | A: rules ① ② with the comment in the SEO team's wording |
| `app.b_search_totals(week [, 'ly'\|'prev'])` | B-1 search totals |
| `app.b_brand(week [, …])` | B-2 brand / non-brand (+ anonymised clicks) |
| `app.b_pages(week [, …, limit])` | B-3 pages: lost clicks, area, GA4 organic, possible new URL, URL-inspection state |
| `app.b_page_queries(page, week [, …])` | B-4 queries of a page |
| `app.events(from, to)` | event markers on charts |
| `app.c_keywords(grain, start [, team])` | C-1 rank list (up / down / flat, target status, 定点) |
| `app.c_keyword_trend(keyword_id, grain, from, to)` | C-2 trend |
| `app.c_movers(week)` | top-page keyword box |

**Settings** — change as the owner (`retail`), never from the API:

```sql
SELECT * FROM app.settings();
SELECT app.set_setting('yoy_rule_daily', 'same_weekday');   -- or same_date (default, = 日次 sheet)
SELECT app.set_setting('seo2_unit', 'points');              -- CVR threshold unit (rule ②), or relative
SELECT app.set_setting('paid_target_on_hold', 'false');     -- once the Paid target is confirmed
SELECT app.set_setting('compare_default', 'prev');          -- screen B default comparison
SELECT app.set_setting('keyword_flat_range', '0.5');        -- keyword "flat" range
```

## Full backup and restore

```bash
scripts/backup_db.sh                     # → backups/retail_dashboard_<YYYYMMDD_HHMM>.dump  + .sha256 + .manifest.tsv
scripts/restore_db.sh backups/<file>.dump                 # replaces retail_dashboard (asks first)
scripts/restore_db.sh backups/<file>.dump some_other_db   # restore beside it, e.g. to test
```

- **Everything** is in the one `.dump` file: all tables incl. the 20M-row Search Console archive (history Google
  deletes after 16 months). Tested 2026-11-30: 8.1 GB database → **200 MB** file in ~25 s (zstd; indexes are rebuilt
  on restore). Restore ~4 min.
- `restore_db.sh` checks the SHA-256, restores with 4 parallel jobs, re-grants `dashboard_reader` from `db/app.sql`
  and compares **every table's row count** with the manifest. Tested: 47/47 tables equal, and the screen functions
  return identical results on the restored copy.
- **Not in the file:** login passwords, `.env`, `config.toml`, the Google login. On a new machine run
  `scripts/setup.sh` first, then `restore_db.sh`.
- **Company-confidential** (Dospara GA4 / Search Console data, real search queries): keep the files on
  company-controlled storage with restricted access; `backups/` and `*.dump` are gitignored.

## Token usage

```bash
scripts/quota.sh              # live GA4 quota left (costs ~1 token) + tokens our runs used today
scripts/quota.sh --days 7     # our usage per day for a week (peak hour vs the 14,000/hour project limit)
scripts/quota.sh --no-live    # read sync.log only, no API call
```

Flags any bucket above **50%** of its limit and exits 1, so it can gate a backfill. "Remaining" is for the
whole property: it includes Looker Studio, the Sheets add-on and other people's use, not only ours.
Search Console has no tokens; the script shows its API calls instead.

## Daily schedule

GA4 is not complete until about noon the next day (GA4集計マニュアル), so run after 12:30 JST.
Each run re-pulls GA4 D-1..D-3 and GSC's last 7 days of final data; upsert overwrites them.

WSL cron (only runs while the PC and WSL are on):

```cron
# <repo> = the absolute path of this folder
30 12 * * * "<repo>/scripts/run.sh" daily >> "<repo>/cron.log" 2>&1
0 9 * * 1 "<repo>/scripts/quota.sh" --days 7 >> "<repo>/cron.log" 2>&1
```

For production, run the same command on an always-on server or Cloud Run job with a service account.

Exit codes: `0` ok, `1` a source failed (the other still ran), `2` GA4 quota reserve reached during
backfill (rerun the next day from the logged date — rows already loaded are kept).

## Safety

- `config.toml`, key files, `out/` and `sync.log` are in `.gitignore`. Never commit or share the key.
- Read-only scopes only: the script cannot change GA4 or Search Console.
- Re-running any range is safe (upsert on primary key; `meta.import_batch` records each pull).
