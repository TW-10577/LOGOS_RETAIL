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
| GA4 `hourly` | — (new: time of day) `area` + `referral` by hour | `src.ga4_area_channel_hourly`, `src.ga4_area_total_hourly`, `src.ga4_referral_hourly` |
| GA4 `landing_hourly` | — (opt-in, ~1.1 GB/year) `landing` by hour | `src.ga4_landing_hourly` |
| GSC `site_hourly` | — (new: time of day) whole-site clicks by hour | `src.gsc_site_hourly` |
| GA4 `top_nav` | — (new: clicks from the top page) pages viewed right after the top page | `src.ga4_top_nav_daily` |

**Hourly tables** ([`db/hourly.sql`](db/hourly.sql)) hold the same figures split by `hour` (0–23, **JST**), for
"which part of the day" questions. Screen A tab **時間帯** shows the GA4 part (`app.a_hourly_grid`, `app.a_hourly_line`);
the Search Console hourly data is stored only, not shown yet.
They are filled by the same twice-daily run (not an hourly cron: GA4 lags ~3 h and keeps revising for ~48 h).
- GA4 hourly **sessions add up to ~7% more than the daily figure** (a session crossing an hour boundary counts
  in both hours); purchases add up exactly. Use hourly rows for shape, the daily tables for totals.
- GA4 is pulled a week at a time: a month of hours folds rows into `(other)` (the job then retries per day).
  History is backfilled from 2024-07-01 (`backfill --source ga4 --jobs hourly`, ~10,000 tokens).
  On a few busy days (e.g. 2024-09-25, 2025-02-21) GA4 returns an `(other)` hour even for one day; that row
  (~3–4% of the day's sessions, 0 purchases) is left out and logged as a warning.
- Search Console keeps hourly data for only ~10 days and it is preliminary (`hourly_all`). It is stored from
  2026-11-24 on (the day the job started, minus 10) and **cannot be backfilled**. Its hours are Pacific time in
  the API, converted to JST, so a JST day of `gsc_site_hourly` does not equal a row of `gsc_site_daily`.

**Clicks from the top page** ([`db/top_nav.sql`](db/top_nav.sql), job `top_nav`, stored only, not shown yet):
page views per day × channel × next page whose previous page (GA4 `pageReferrer`) is the top page
(`[ga4] top_page_urls`, also with a query string — an exact match misses about a third). Every destination is
kept, so a new seasonal sale page appears without any setting; `page_title` is the page's most-viewed title
that day, so a reused URL (e.g. `/event/pc-customize.html`: 周年祭 in September, ブラックフライデー in November)
shows which campaign it was. Rows with fewer than 3 views are folded into `(other)`; totals equal GA4's.
One step only (top → next page): longer paths are GA4 Path exploration, which the API does not offer.
Busy weeks log "some rows were grouped into '(other)'": GA4 sets that flag for its internal pageReferrer table
even on a date-only query. Checked for 2025-12-15..21: weekly pull, day-by-day pull and GA4's own daily total
were identical (same 24,736 rows). The job still re-pulls a week day by day if a real `(other)` row comes back.
~800 rows and 2 tokens a day; backfilled from 2023-07-01.

Not covered (not in the APIs): 定点 / マウス 定点 (typed in by hand in 注力KW集計; stopped 2026-08-27 — kept
as history), Clarity, USERGRAM, orders (ISM/T2).

**Channel group.** GA4 jobs group by the custom channel group 「チャネルグループ（AI流入あり）」
(`sessionCustomChannelGroup:12080132152`), the one the workbooks use — set in `config.toml`
`[ga4] channel_dimension`. Organic Search and Direct equal the default group; Paid is split differently
(Display, Paid Other, Paid Video), which is why Paid now matches 進捗確認 exactly. The `referral` job reads the
group's **AI Traffic** channel by source/medium; `dim.ai_source_rule` maps sources to ChatGPT / Gemini / Copilot /
Claude / Perplexity.

## Setup (once)

```bash
cd LOGOS_Retail_Department
scripts/setup.sh      # .env (generated DB password), config.toml, .venv, PostgreSQL in Docker, schema, seed
```

If you rename or move this folder, Docker Compose names the project after the folder and would start a new,
empty database. Keep the old name by putting `COMPOSE_PROJECT_NAME=ga4_gsc_sync` in `.env` (Docker Compose reads `.env` itself).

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
scripts/run.sh backfill --source ga4 --jobs landing --from 2023-07-01 --to 2025-07-27  # extended 2026-12-04 (screen B last-year column)
scripts/run.sh backfill --source ga4 --jobs top_nav --from 2023-07-01                  # clicks from the top page (done 2026-12-04)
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
.venv/bin/python webapp/users.py role <email> <role> # viewer | analyst | target_owner | editor | admin
```

**Roles** (requirements §3 / NFR-03). Every new account — signup or `add` — starts as **viewer**, so open
signup gives read access only. The role is read on every request, so a change applies immediately.

| Role | 画面上の名前 | Can | For (per the requirements) |
|---|---|---|---|
| `viewer` | 閲覧 | view every screen | department members |
| `analyst` | 分析 | view (+ notes, not built yet) | SEO推進課 |
| `target_owner` | 目標担当 | + enter and revise monthly targets on 目標設定 | 小和口様 |
| `editor` | レポート編集 | + targets; definitions editing when it is built | 小野様 |
| `admin` | 管理者 | everything, and gives roles (設定・データ確認 › ユーザーと権限) | LOGOS team |

**First admin:** create your account, then `users.py role <your email> admin`. After that, roles can be given
on the dashboard. An admin cannot change their own role (so the last admin cannot lock everyone out by
accident). Role changes are logged in `auth.role_change`.

- Accounts are stored in PostgreSQL, schema `auth` (`db/auth.sql`): table `auth.app_user` (email, scrypt
  password hash, session version, signup/admin, created/changed), `auth.setting` (the cookie-signing secret)
  and `auth.revoked_session` (sessions ended by logging out).
  The website reaches them through its own login `dashboard_auth` (`AUTH_DB_DSN` in `.env`, created by
  `setup.sh`), which can use only those tables; `dashboard_reader` cannot see the `auth` schema.
  Accounts are included in database backups (hashes only); `restore_db.sh` re-applies the grants.
- A session lasts 12 hours (`SESSION_HOURS` in `.env` to change it). The cookie is signed, HttpOnly,
  SameSite=strict, and Secure whenever the browser came over https (the Dev Tunnel) — `COOKIE_SECURE=1`
  forces Secure everywhere.
- Logging out ends that session on the server too: the cookie's signature goes into `auth.revoked_session`
  (checked on every request, rows deleted once the cookie would have expired anyway), so a copied cookie
  stops working at once. Other devices stay logged in; changing the password ends them all.
- 5 wrong passwords for one email address from one address within 10 minutes lock it for the rest of those 10 minutes.
  Attempts for the same address and email run one at a time, so parallel guesses cannot get past the limit.
- Passwords are 8–256 characters (longer input is refused before the deliberately slow hash runs).

## Targets on the dashboard (目標設定 — FR-13, NFR-04)

The 目標設定 page shows the 7 typed items of 月次予算 per month (ALL sessions, ALL CV, Organic sessions,
Direct / Paid session ratio and CVR) for one 期 and one category, plus the derived columns and a year total.
`target_owner`, `editor` and `admin` can edit them. Saving needs a **reason**, then shows old → new for
confirmation. Each save:

- updates `src.target_monthly` and rebuilds the daily targets of the touched months in `mart.target_daily`
  with the 目標 sheet's rule (`mart.rebuild_target_daily`, the SQL twin of `load_targets.py` — checked to give
  the same 17,520 daily values);
- records who, when, role and reason in `meta.target_change_set` and every value old → new in
  `meta.target_change` (shown on the page under 変更履歴).

The only write path is `edit.set_targets()` (`db/targets.sql`), a SECURITY DEFINER function that checks the
user's role again, validates every value (ratios 0–100%, first of month, the 7 input items only) and refuses
an empty reason. The website calls it as **`dashboard_editor`** (`EDIT_DB_DSN` in `.env`, created by
`setup.sh`), which may execute that function and nothing else; `dashboard_reader` stays read-only.
Writes must be JSON (`Content-Type: application/json`) on top of the SameSite=strict cookie.

`load_targets.py` (re-importing 月次予算 from the workbook) stops if any month in the file was changed on
the dashboard, listing them; `--force` overwrites (the history is kept).
## AI chat ("Ask about the dashboard")

A round robot button at the bottom right of every dashboard page opens a floating chat panel (design taken from the
SalesPage "Ask about the results" chat). Questions are answered from the dashboard's own data:

1. The page sends the question plus what is on screen (screen, period, comparison, filters) — `VIEW_SCOPE` in `index.html`.
2. `webapp/chat.py` gives the model a list of read-only look-ups — the same `app.*` functions the screens use, wrapped
   in `api.py` (`CHAT_TOOLS`) with weeks snapped to Monday and rows / ranges capped — plus an exact `calculate` tool.
   The model fetches only what the question needs; nothing else in the database is reachable.
3. The model must use only looked-up numbers, state the period, and say when the data does not show something.
   Every number in the answer is checked against what was fetched; any it cannot find is shown under the answer
   as "Numbers not found in the data". The panel also lists which data was used.
   When the answer compares values or describes a trend, the model adds up to two charts (`show_chart`: line for a
   trend, bar for a comparison). Every chart value must be in the looked-up data (`chat.make_chart`); otherwise the
   chart is refused and the model has to correct it. Charts are saved with the answer (`meta.charts`) and come back with the history.
4. Conversations are saved per login in `chat.message` (`db/chat.sql`, written via `dashboard_auth`); each user sees
   only their own history (History, new chat, delete).

Settings in `.env` (restart the server after changing them):

```bash
AI_BASE_URL=https://api.openai.com/v1          # OpenAI (Responses API); AI_API=chat for other OpenAI-compatible endpoints
AI_MODEL=gpt-5.5
AI_API_KEY=                                      # empty = chat shows "The AI is not set up yet"
```

The key stays on the server (never sent to the page or logged). Not in the data, so the chat says so when asked:
user counts (only sessions), referral as its own channel (it is inside "Other"), revenue, site-wide query lists
(queries exist per page), keywords other than the target keywords.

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
| `app.a_ai(from, to)`, `app.a_ai_daily(from, to)` | A: AI traffic by service (ChatGPT…), CV, share, previous period, cpc sessions (`db/phase1.sql`) |
| `app.a_drivers(grain, start, compare)` | A: which GA4 channel drove the change (prev / ly) |
| `app.a_forecast_weekday(asof)` | A: month landing with the same-weekday average of the last 4 weeks |
| `app.a_hourly_grid(from, to [, channel])` | A 時間帯: weekday × hour average sessions, CV, CVR (GA4; `db/hourly.sql`) |
| `app.a_hourly_line(from, to [, channel])` | A 時間帯: per-hour daily average vs the 4 previous same weekdays (one day) or the previous period |
| `app.ga4_provisional_from()` | first GA4 date shown as 暫定 |
| `app.a_month_achievement()` | A: 月別の目標達成 — each month × KPI vs target, 〇△× (FR-12) |
| `app.target_bounds()` | first/last date with a target: the range of the 確認日 picker (FR-14) |
| `app.targets_monthly(area, fy)`, `app.target_history(area, fy, limit)`, `app.target_source()` | 目標設定: values of one 期, change history, where the starting values came from |
| `app.c_keyword_flags(asof)`, `app.c_keyword_pages(keyword_id, asof)` | C: 継続的な低下 / 一時的な低下 / 回復傾向 per keyword, and the pages shown for it |
| `app.run_checks()`, `app.channel_map()`, `app.area_rules()`, `app.unmatched_pages()` | 設定・データ確認 |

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

The SEO team needs the numbers before 09:00 (requirement NFR-01), but GA4 is not complete until about noon
the next day (GA4集計マニュアル). So the job runs twice: **07:30** (yesterday shown as 暫定) and **12:30**
(replaces it). Each run re-pulls GA4's last 4 days and GSC's last 7 days of final data; upsert overwrites
them. The hourly jobs ride on the same runs (GA4 last 4 days by hour; GSC the ~10 days of hourly data it keeps). The dashboard marks the last `ga4_provisional_days` (3) GA4 days as 暫定.

After each run, `meta.run_daily_checks()` records checks in `meta.run_check` (API errors, freshness, missing
days, channel sum vs GA4 total, unassigned channels, row counts, AI rows). Warnings show as a banner on every
screen and on 設定・データ確認. To also post them to chat, set a webhook (Slack/Teams/Google Chat incoming
webhook — body `{"text": ...}`) in `config.toml` `[alert] webhook_url` or the `ALERT_WEBHOOK_URL` env var.

WSL cron (only runs while the PC and WSL are on). cron never makes up a missed slot, so
`scripts/daily.sh --catchup` runs at WSL start and every 30 minutes (at :15 and :45, so it never starts in the same minute as the 07:30 / 12:30 run): if the latest slot (07:30 or 12:30) has
no successful run, it runs the update then. The check only reads `out/last_daily_ok`, which every successful
run of `scripts/daily.sh` writes. `flock` keeps it to one update at a time. A failed run does not update the
stamp, so the next check tries again. If the database isn't up yet after a reboot, it waits for the next check.

```cron
# <repo> = the absolute path of this folder
30 7 * * * "<repo>/scripts/daily.sh" >> "<repo>/cron.log" 2>&1
30 12 * * * "<repo>/scripts/daily.sh" >> "<repo>/cron.log" 2>&1
0 13 * * 4 "<repo>/scripts/run.sh" inspect-pages --all-weeks --limit 40 --skip-days 28 >> "<repo>/cron.log" 2>&1
0 9 * * 1 "<repo>/scripts/quota.sh" --days 7 >> "<repo>/cron.log" 2>&1
@reboot sleep 90 && "<repo>/scripts/daily.sh" --catchup >> "<repo>/cron.log" 2>&1
15,45 * * * * "<repo>/scripts/daily.sh" --catchup >> "<repo>/cron.log" 2>&1
```

For production, run the same command on an always-on server or Cloud Run job with a service account.

Exit codes: `0` ok, `1` a source failed (the other still ran), `2` GA4 quota reserve reached during
backfill (rerun the next day from the logged date — rows already loaded are kept).

## Safety

- `config.toml`, key files, `out/` and `sync.log` are in `.gitignore`. Never commit or share the key.
- Read-only scopes only: the script cannot change GA4 or Search Console.
- Re-running any range is safe (upsert on primary key; `meta.import_batch` records each pull).

## Hosting on a Dev Tunnel

The dashboard can be published from this PC with Microsoft Dev Tunnels (`scripts/tunnel.sh`).

- Tunnel `seo-dashboard` (persistent, anonymous access, 30-day expiry). Its URL stays the same: `scripts/tunnel.sh --url` prints it.
- To start it: run `webapp/run.sh` first, then `scripts/tunnel.sh`. Both must keep running. The site goes down when this PC sleeps or shuts down, or when WSL stops.
- The URL is public, so the dashboard's login is the only gate. `SIGNUP_OPEN=0` in `.env` turns off self-signup. Admins create accounts on 設定・データ確認 › ユーザーと権限 and hand on the temporary password, which is shown once. Users change it from the account menu (パスワード変更).
- The first visit shows Microsoft's "you are about to connect to a dev tunnel" page; click Continue.
- First-time setup on a new PC: `devtunnel.exe user login -d`.
