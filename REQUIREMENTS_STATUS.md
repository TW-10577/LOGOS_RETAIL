# SEO KPI Report Automation — requirement status

Checked against **SEO_KPI_Automation_Requirements_EN.docx** (Draft v0.1, 2026-11-27) on **2026-12-02**.
Each status was checked in the code, the database and the running dashboard, not taken from memory.

| Status | Count |
|---|---|
| ✅ Done | 16 |
| 🟡 Partly done | 14 |
| ❌ Not done | 6 |
| **Total (FR-01–26, NFR-01–10)** | **36** |

The **Why** column says who has to act: **client** = blocked on an answer or access from the client
(the Q numbers are the open questions in §7 of the requirements); **us** = we can build it now.

---

## 1. Summary

**Phase 1 can't be accepted yet. The main blocker is on the client side:**

1. **Categories (FR-04) — client.** The dashboard shows only 全体. The workbook's PC / DIY / 中古販売 /
   中古買取 / サービス come from GA4 segments, and the GA4 API can't apply segments. Rebuilding them from
   the 集計定義 URL rules missed the workbook by 9–75% per category. The 2-week parallel run is judged per
   category, so it can't start either.
2. **Accepting the targets screen — client.** Built on 2026-12-02 (FR-13, NFR-03, NFR-04). The acceptance
   step "小野様 enters one month's budget and vs target equals the workbook" now needs 小野様's account.

The rest of Phase 1 is done or close: daily fetch, 4-day re-fetch with 暫定 marking, the custom
channel group, AI traffic, daily/weekly/monthly views for 全体, progress for any check date, the
month-by-month achievement view, target input with roles and change history, data checks with a
dashboard banner, and CSV export.

---

## 2. Data acquisition (§5.1)

| ID | Requirement | Pri | Status | What exists / what is missing | Why |
|---|---|---|---|---|---|
| FR-01 | Daily GA4 fetch: (a) date × category × channel, (b) date totals, (c) AI source/medium | Must | 🟡 | Daily job (07:30 and 12:30 JST) fetches (a) and (b) for **全体** and (c) the AI sources. It uses the user's own Google login, not a service account. | client — categories wait on FR-04; service account on **Q8** |
| FR-02 | Re-fetch the last 4 days every run; flag days under 3 days old as provisional | Must | ✅ | `ga4_lookback_days = 4`; `ga4_provisional_days = 3`. Screens show a 暫定 badge, and a note under the daily chart. | — |
| FR-03 | Manual fallback: upload the GA4 CSV exports | Must | ❌ | Not built. | us |
| FR-04 | Reproduce the 6 categories outside Explorations | Must | ❌ | Option (a), landing-page filters from 集計定義, is coded but switched off: 全体 matched exactly, but the categories were 9–75% off. Options (b) content group and (c) BigQuery need work on the client's side. | client — **Q3** (segment definitions), **Q4** (特集記事), **Q8** (BigQuery) |
| FR-05 | Use the custom channel group 「チャネルグループ（AI流入あり）」 | Must | ✅ | `sessionCustomChannelGroup:12080132152`. Paid for 11/1–11/23 = 676,493, exactly as in the requirements. | — (client still to confirm it is the official group, **Q2**) |
| FR-06 | Load history from 2025-09-01 so YoY works from day one | Should | ✅ | GA4 history from the API back to **2024-07-01**, which is longer than asked. | — |
| FR-07 | Search Console query × page × date, kept permanently, 16-month backfill, Pacific dates | Must | ✅ | `src.gsc_query_all_daily` (archive), `src.gsc_query_daily`, `src.gsc_site_daily`. | — |

## 3. Master data (§5.2)

| ID | Requirement | Pri | Status | What exists / what is missing | Why |
|---|---|---|---|---|---|
| FR-08 | Channel mapping table; unknown channel → alert, counts only in ALL | Must | 🟡 | Table `dim.channel_class` with a review flag. Unknown channels raise a check warning and a banner, and count only in ALL. The 設定・データ確認 page shows the mapping. **Can't be edited in the tool** (database only). | us (edit screen); client for the 2 open channels (**Q2**) |
| FR-09 | Category rule master (pattern, regex, category, valid-from, owner, history); top unmatched pages | Should | 🟡 | Rules table, shown on 設定・データ確認 together with the top unmatched pages. **Missing:** valid-from, owner, change history, editing, and the 特集記事 decision. | us (fields, editing); client (**Q3**, **Q4**) |
| FR-10 | AI source rules, editable; malformed sources grouped, not dropped | Should | 🟡 | `dim.ai_source_rule` (chatgpt, gemini, copilot, claude, perplexity); everything else is grouped as その他. **Database only, not editable in the tool.** | us |

## 4. KPI views and targets (§5.3)

| ID | Requirement | Pri | Status | What exists / what is missing | Why |
|---|---|---|---|---|---|
| FR-11 | Day / week / month for 6 categories × ALL / Organic / Direct / Paid × sessions, CV, CVR, with YoY and vs target | Must | 🟡 | Complete for **全体** (also custom date ranges). The other 5 categories are missing. | client — depends on FR-04 |
| FR-12 | Month-by-month achievement (met / missed per KPI) | Must | ✅ | **New 2026-12-02.** 集客サマリー › 月別の目標達成: each month of 44期 × 8 KPIs with 〇△× and a "months met" count; the unfinished month is labelled 途中. It matches the requirements' example: Organic sessions met in October, missed in August and September. | — |
| FR-13 | Target input screen (Aug–Jul), mid-year revision with reason and history, edit right for 小和口様 and 小野様 only | Must | ✅ | **New 2026-12-02.** 目標設定 page: the 7 月次予算 items per month for one 期 × category, with derived columns and a year total. Saving needs a reason and shows old → new for confirmation. The daily split is equal, as today; the SQL rebuild was checked to reproduce all 17,520 existing daily targets. Only the 目標担当 / レポート編集 / 管理者 roles can edit. `load_targets.py` no longer overwrites on-screen changes without `--force`. | — (client: give 小和口様 and 小野様 their accounts and roles) |
| FR-14 | Progress and landing forecast for **any check date** | Must | ✅ | **New 2026-12-02.** A 確認日 picker on 集客サマリー. It shows month target, target to date, actual to date, progress, forecast, shortfall, remaining days and extra per day. Checked against the requirements for 11/23: Organic 1,063,858 / 86% / 1,387,641 / gap 225,987 / +32,284 a day; total 97% / gap 102,326 — all equal. | — |
| FR-15 | Better forecast (weekday pattern, payday ~25th, stronger late month), beside the equal split | Could | 🟡 | Weekday pattern done (曜日別の見込み column). Payday and late-month weighting not done. | us; client should answer **Q10** (keep the equal daily split?) |
| FR-16 | AI traffic by brand: daily sessions, purchases, CVR | Must | ✅ | 集客サマリー › AI流入: table by brand plus a daily chart, CVR, share, previous period, and cpc sessions shown separately. | — (**Q9** decides where ChatGPT cpc belongs) |
| FR-17 | Which bucket and channel drove a rise or fall | Should | ✅ | セッション増減の要因: each GA4 channel and its group, vs the previous period or last year. | — |
| FR-18 | Ad CV simulation (広告CV試算2) | Could | ❌ | Not built (Phase 2). GA4 has no ad cost. | us; client **Q11** (is ad cost needed?) |

## 5. Search Console and site changes (§5.4, Phase 2)

| ID | Requirement | Pri | Status | What exists / what is missing | Why |
|---|---|---|---|---|---|
| FR-19 | Keyword watchlist (~30, PC / DIY, target rank); daily position, clicks, impressions, CTR; weekly and monthly averages | Must | 🟡 | キーワード: PC 9 and DIY 30 keywords with target ranks; weekly and monthly views. Data is stored daily, but **there's no daily view in the screen** and the list can't be edited in the tool. | us |
| FR-20 | Keyword → pages and page → keywords; temporary vs sustained drop flag | Should | ✅ | Page → keywords on 要因分析 (step 4). Keyword → pages and the flag (継続的な低下 / 一時的な低下 / 回復傾向 / 上昇) on キーワード, using 7-day and 28-day averages vs the previous 28 days. | — (the ±1.0 position threshold is provisional) |
| FR-21 | Compare any date range without going back to Search Console | Must | 🟡 | All data is stored permanently, but 要因分析 works only by week and キーワード only by week or month. | us |
| FR-22 | Site-change log with markers on KPI and rank charts | Should | 🟡 | Table `src.event_log` and the chart markers exist. The log is **empty** and there is **no entry screen**. | us (screen); client for the change records (Backlog) |
| FR-23 | Import changes from Backlog / SFCC | Could | ❌ | Not built. | client — API access needed |
| FR-24 | Manual 定点 / competitor rank entry; "who ranks #1" | Could | ❌ | Not built. The old 定点 history (stopped 2026-08-27) is shown as read-only history. | client — **Q7**, plus a search-results data source and a terms check |

## 6. Operations and output (§5.5)

| ID | Requirement | Pri | Status | What exists / what is missing | Why |
|---|---|---|---|---|---|
| FR-25 | Checks on every run; alert by mail or chat; show on the dashboard | Must | 🟡 | 9 checks after every run: API errors, freshness ×2, missing days ×2, unknown channels, channel sum vs GA4 total, row count, AI rows. They show on 設定・データ確認 and as a banner on every screen, and can post to a chat webhook. **No recipient is set yet, and mail isn't built.** | client — **Q12** (who receives alerts) |
| FR-26 | Export any view to CSV / Excel | Should | ✅ | CSV button on every table; the file has a BOM so Excel opens the Japanese text correctly. | — |

## 7. Non-functional requirements (§6)

| ID | Area | Status | What exists / what is missing | Why |
|---|---|---|---|---|
| NFR-01 | Ready by 09:00 JST; last 3 days provisional | 🟡 | Runs at 07:30, then again at 12:30 once GA4 has finished yesterday. Provisional days are marked. **Runs only while the developer's PC and WSL are on.** | us — needs an always-on server or Cloud Run for production |
| NFR-02 | Read-only service account; keys in a secret store; aggregated data only | 🟡 | Only aggregated data is stored, and secrets live in `.env` and `config.toml` (not in git). The fetch uses a personal login, not the service account. | client — **Q8** (add `logos-dashboard@plucky-paratext-515807-u0.iam.gserviceaccount.com`) |
| NFR-03 | Roles: view, annotate, edit targets, edit definitions, admin | ✅ | **New 2026-12-02.** 5 roles: 閲覧, 分析, 目標担当, レポート編集, 管理者. New accounts (including open signup) start as 閲覧. Admins give roles on 設定・データ確認 or with `users.py role`, and role changes are logged. The database re-checks the role on every target save. "Annotate" and "edit definitions" exist as permissions but have no screens yet. | — |
| NFR-04 | Audit of changes (who, when, old, new, reason) | 🟡 | **New 2026-12-02.** Targets: every save records who, when, role and reason, plus each value old → new (`meta.target_change_set` / `meta.target_change`), shown under 変更履歴. Role changes are logged too. Channel mapping, category rules and the keyword list can't be edited in the tool yet, so they have no audit yet. | us — comes with the FR-08/09/19 edit screens |
| NFR-05 | GA4 in JST, Search Console in Pacific time, labelled on screen | ✅ | Date chips show (日本時間) and (米国太平洋時間). | — |
| NFR-06 | Stay within quotas; batch; retry with back-off | 🟡 | GA4 token check with a reserve and a pause when the hourly quota is low; weekly `quota.sh`; Search Console retries (`num_retries`). **GA4 calls have no back-off retry.** | us (small) |
| NFR-07 | Keep aggregated data indefinitely | ✅ | Nothing is deleted. Search Console is archived beyond its 16 months. | — |
| NFR-08 | Views open in under 3 seconds for a 13-month range | ✅ | Every API call is under 0.3 s; a 13-month range takes under 0.04 s. The slowest (要因分析's page list) went from 1.3 s to 0.29 s on 2026-12-02. | — |
| NFR-09 | Definitions as data, not formulas | ✅ | Channels, category rules, AI rules, keywords, targets and settings are all tables. | — |
| NFR-10 | Target path GA4 / GSC → BigQuery → TEBIS → LOGOS | ❌ | The PoC calls the APIs directly, which the requirements allow. | client — **Q8** (BigQuery export) |

---

## 8. Acceptance criteria (§8)

| Criterion | Status | Note |
|---|---|---|
| 2-week parallel run, every finalized day within ±0.5% per category × bucket | ❌ not started | 全体 already matches: the requirements' figures for 11/19, 11/20 and 11/23 reproduce exactly. The run needs the categories (FR-04). |
| Daily job succeeds 13 of 14 days; failures alert the same morning | 🟡 | The job and its checks run; there is no alert recipient yet (**Q12**), and it runs on a PC, not a server. |
| 小野様 enters one month's budget in the tool and vs target equals the workbook | 🟡 ready to try | The screen exists, and the daily split equals the workbook's 目標 sheet. Needs 小野様's account with the レポート編集 role. |
| Sign-off by 小野様 and 小和口様 | ❌ | After the items above. |

## 9. Open questions to the client (§7) — what each one unblocks

| Q | Topic | Blocks |
|---|---|---|
| Q1 | Which channels make up Paid in the budget | Paid shows as 判定保留 (on hold) |
| Q2 | Is 「チャネルグループ（AI流入あり）」 official; mapping for Organic Social – GALLERIA / THIRDWAVE | FR-05 confirmation, FR-08 (the banner shows until mapped) |
| Q3 | Exact category segment definitions | **FR-04, FR-11, the parallel run** |
| Q4 | Do 特集記事 count in a category | FR-04, FR-09 |
| Q5 | Week definition (KPI Mon–Sun; KW workbook starts Saturday) | Today all weeks are Mon–Sun |
| Q7 | Are 定点 / マウス 定点 still needed | FR-24 |
| Q8 | Service account approval, BigQuery export | NFR-02, NFR-10, FR-04 option (c) |
| Q9 | ChatGPT cpc: AI or Paid | FR-16 (shown separately for now) |
| Q10 | Equal or weighted daily target split | FR-15 |
| Q11 | Ad cost needed? | FR-18 |
| Q12 | Who receives alerts and runs the job | FR-25, acceptance |

## 10. Proposed next steps (ours)

1. ~~FR-13 + NFR-03 + NFR-04: roles, target input with reason and change history~~ — done 2026-12-02.
2. **FR-08 / FR-09 / FR-10:** edit screens for the channel mapping, category rules and AI rules (for the
   レポート編集 role, with the same kind of change history as targets).
3. **FR-03:** CSV upload fallback.
4. **FR-21 / FR-19:** any date range on 要因分析 and キーワード; a daily rank view.
5. **FR-22:** site-change entry screen.
6. **NFR-01 / NFR-06:** move the job to an always-on server; add GA4 retry with back-off.
