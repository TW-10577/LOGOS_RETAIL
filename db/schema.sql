-- =====================================================================================
-- 通販 (Retail) dashboard — rough database layout, draft v0.3 (2026-11-10, second check against the data)
-- PostgreSQL 15+.  Design notes: README.md in this folder.
--
-- Layers
--   meta  : one row per imported file (provenance for every stored figure)
--   dim   : reference data — calendar, models, channels, pages, keywords, companies
--   src   : data exactly as delivered, at its natural grain (no ratios, no totals)
--   mart  : figures calculated by a script and STORED (see README §4 for why each one)
--   rule  : SalesPage rule settings and stored OK / NG results
--
-- Rule of thumb: store counts and amounts; calculate ratios (CVR, rates, shares,
-- average price, vs-last-year, vs-target) in the backend when they are shown.
-- =====================================================================================

CREATE SCHEMA IF NOT EXISTS meta;
CREATE SCHEMA IF NOT EXISTS dim;
CREATE SCHEMA IF NOT EXISTS src;
CREATE SCHEMA IF NOT EXISTS mart;
CREATE SCHEMA IF NOT EXISTS rule;

-- -------------------------------------------------------------------------------------
-- meta
-- -------------------------------------------------------------------------------------
CREATE TABLE meta.import_batch (
    batch_id        bigserial PRIMARY KEY,
    source_system   text NOT NULL CHECK (source_system IN
                      ('ISM_T2','ISM_USA_NEO','PC_ORDER_STATUS','GA4','GSC','RANK_TOOL',
                       'CLARITY','MANUAL','WORKBOOK_HISTORY')),
    file_name       text NOT NULL,
    sheet_name      text,
    file_sha256     text NOT NULL,          -- same file twice = same hash = load once
    period_from     date,
    period_to       date,
    loaded_at       timestamptz NOT NULL DEFAULT now(),
    loaded_by       text,
    row_count       integer,
    note            text,
    -- NULLS NOT DISTINCT: a CSV has no sheet name, and plain UNIQUE treats every NULL as
    -- different, so the same CSV could have been loaded twice.
    UNIQUE NULLS NOT DISTINCT (file_sha256, sheet_name)
);

-- -------------------------------------------------------------------------------------
-- dim
-- -------------------------------------------------------------------------------------
-- Fiscal year starts in AUGUST: 44期 = 2026-08 .. 2027-07  (期 = year - 1982 from Aug).
CREATE TABLE dim.calendar (
    d               date PRIMARY KEY,
    fiscal_period   smallint NOT NULL,      -- 期
    fiscal_month    smallint NOT NULL CHECK (fiscal_month BETWEEN 1 AND 12),  -- Aug = 1
    weekday         smallint NOT NULL,      -- 1 = Monday .. 7 = Sunday
    week_mon_start  date NOT NULL,          -- Mon–Sun week (5カテゴリ, 本体分析TOOL, GA4 workbook)
    week_wed_start  date NOT NULL,          -- Wed–Tue week (SalesPage PoC rules)
    is_weekend      boolean NOT NULL,
    is_holiday      boolean NOT NULL DEFAULT false,
    holiday_name    text
);

CREATE TABLE dim.sales_channel (
    code            text PRIMARY KEY,       -- 00DP, 01AM, 02RA, 03YA
    name            text,
    is_own_shop     boolean NOT NULL        -- 00DP = Dospara web shop
);

-- One row per model number, holding the LATEST name and classification seen.
-- These change over time for the same model number (2026 data: name 893 models, cpu 1,030,
-- モデル区分 124, ゲームVGA 71, series 47, category 2 of 3,031), so every order line keeps its
-- own values and all breakdowns by category / GPU / CPU are built from the order lines,
-- never from this table. Use this table for labels and per-model views only.
CREATE TABLE dim.model (
    model_no        integer PRIMARY KEY,    -- モデルNo
    model_name      text NOT NULL,          -- 本体名 (latest)
    model_kubun     text,                   -- モデル区分   e.g. ガレリア G VGAあり
    game_vga        text,                   -- ゲームVGA    e.g. RTX 5070
    game_cpu        text,                   -- ゲームCPU    e.g. Ryzen7
    series          text,                   -- モデル分類   e.g. 新ガレリアX, コラボ
    vga_class       text,                   -- VGA分類      e.g. x70
    cpu             text,                   -- CPU
    category        text,                   -- 集計区分     e.g. ゲームデスク, TW（x3）
    first_sold      date,
    last_sold       date
);

-- Category names as delivered -> the category shown. Needed because the source renames:
-- 'TW-G' (until 2026-02-06) is counted as 'TW（x3）' in the department's sheets, and
-- '一般' (46 units in 2026) is in no category column there, only in the total.
CREATE TABLE dim.category_map (
    category_raw    text PRIMARY KEY,       -- 集計区分 as delivered
    category        text NOT NULL,          -- category shown on the dashboard
    note            text
);

-- Two band schemes exist in the workbook: 価格帯別 = ¥100k steps on unit price (PC単価);
-- Day sheet = ¥50k steps up to 400k on line amount (受注金額). Keep both, named.
CREATE TABLE dim.price_band (
    scheme          text NOT NULL,          -- 'unit_price_100k' | 'line_amount_50k'
    band_id         smallint NOT NULL,
    lower_yen       integer NOT NULL,
    upper_yen       integer NOT NULL,       -- inclusive
    label           text NOT NULL,
    PRIMARY KEY (scheme, band_id)
);

CREATE TABLE dim.site_area (               -- 通販5カテゴリ
    area            text PRIMARY KEY        -- 全体, PC, DIY, 中古販売, 中古買取, サービス
);

CREATE TABLE dim.ga4_channel (             -- チャネル定義
    channel_name    text PRIMARY KEY,       -- GA4 default channel group, e.g. Paid Search
    channel_class   text CHECK (channel_class IN ('Organic','Direct','Paid')),  -- NULL = counted in ALL only
    is_reviewed     boolean NOT NULL DEFAULT true   -- false = added by the loader because GA4 sent a
                                                    -- channel missing from チャネル定義 (today:
                                                    -- 'Organic Social - GALLERIA', 'Organic Social - THIRDWAVE')
);

CREATE TABLE dim.ai_source_rule (          -- referrer -> AI brand (AIRAWデータ E column)
    pattern         text PRIMARY KEY,       -- e.g. chatgpt.com
    brand           text NOT NULL           -- ChatGPT, Gemini, Copilot, Claude, Perplexity, その他
);

-- One row per campaign run on a page. The same name is reused for different campaigns
-- (ポイント還元 ran in April and again in July), so the name alone is not unique.
-- CAUTION: in the campaign workbook the row-1 labels do not line up with the column blocks
-- on the left side of the latest sheet (blocks were inserted and reused), so page identity
-- must be taken from each week's own sheet and confirmed with the department.
CREATE TABLE dim.campaign_page (
    page_id         serial PRIMARY KEY,
    page_name       text NOT NULL,          -- e.g. 34周年カスタマイズ
    page_type       text NOT NULL CHECK (page_type IN ('TOP','SALE','HUB','CATEGORY','OTHER')),
    url             text,                   -- needed for GA4 API pulls (page URL list, X8)
    start_date      date NOT NULL,
    end_date        date,
    is_confirmed    boolean NOT NULL DEFAULT false,  -- name / dates confirmed by the department
    UNIQUE (page_name, start_date)
);

CREATE TABLE dim.keyword (                 -- 注力KW
    keyword_id      serial PRIMARY KEY,
    keyword         text NOT NULL UNIQUE,
    team            text NOT NULL CHECK (team IN ('PC','DIY')),
    is_active       boolean NOT NULL DEFAULT true,
    target_rank     numeric(5,2)            -- DIYピックアップ 目標順位
);

CREATE TABLE dim.company (                 -- Dospara and competitors
    company_id      serial PRIMARY KEY,
    name            text NOT NULL UNIQUE,   -- ドスパラ, マウス, パソコン工房, ...
    is_self         boolean NOT NULL DEFAULT false
);

-- -------------------------------------------------------------------------------------
-- src — as delivered
-- -------------------------------------------------------------------------------------

-- ISM order lines via the T2 report (本体分析TOOL › ISM sheet). 2026-01-01 onward.
-- No natural key: one order can hold several PCs, and (order_no, model_no) repeats.
-- Loading rule: a new file REPLACES all lines in its date range (latest pull wins).
-- A later pull can hold fewer lines (cancellations) or more (late-registered orders):
-- on 3 of 181 days in 2026-H1 the current lines give 1–4 units more than the totals
-- pasted earlier.
-- 1,407 lines are identical to another line in every column (same order, model, amount,
-- hour). They are separate PCs in one order, not copies: the loader must NOT remove them.
-- 本体名 has leading / trailing spaces on 1,660 lines: trim on load.
CREATE TABLE src.order_line (
    line_id         bigserial PRIMARY KEY,
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    source_row      integer NOT NULL,
    order_no        bigint NOT NULL,        -- 受注番号
    model_no        integer NOT NULL REFERENCES dim.model,
    model_name      text NOT NULL,          -- 本体名 as sold
    model_kubun     text, game_vga text, game_cpu text, series text,
    vga_class       text, cpu text,         -- as delivered on this line (cpu empty on 20% of lines)
    category        text NOT NULL REFERENCES dim.category_map,   -- 集計区分 as delivered
    amount_yen      bigint NOT NULL,        -- 受注金額
    units           integer NOT NULL,       -- 台数
    sub_no          integer,                -- SUBNo (meaning to confirm)
    order_date      date NOT NULL REFERENCES dim.calendar,
    order_hour      smallint CHECK (order_hour BETWEEN 0 AND 23),
    unit_price_yen  numeric(14,2),          -- PC単価 = amount ÷ units; not whole yen on 21 lines
    sales_channel   text NOT NULL REFERENCES dim.sales_channel,
    ss_model        text                    -- 一般 / SS
);
CREATE INDEX ON src.order_line (order_date);
CREATE INDEX ON src.order_line (model_no, order_date);

-- Daily figures with no order lines behind them. In 本体分析TOOL › Day the rows from
-- 2024-07-29 to 2026-06-30 are pasted values (formulas start 2026-07-01); YoY / 金額YoY hold
-- last year's value per day (same calendar date one year earlier), also pasted.
-- Loaded as delivered. Rows up to 2025-12-31 feed mart.sales_daily_dim; the 2026-01..06
-- rows overlap the order lines and are kept only to reconcile against them.
-- The breakdowns do not add up to 合計 (category on 738 of 832 days, CPU / GPU on 62), so
-- 合計 is stored as its own 'total' row and never rebuilt by adding members.
-- 'TW（x3）' and 'Other' are members of two dimensions each; the dimension keeps them apart.
-- Amounts: Day has 金額 for the total only; per-category amounts come from 金額YoY (2025 on).
CREATE TABLE src.sales_history_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    dimension       text NOT NULL CHECK (dimension IN
                      ('total','category','form','cpu','gpu_tier','gpu_model','price_band_50k')),
                                            -- form = Day › 分類別 (デスクトップ / TW（x3） / Note)
                                            -- price_band_50k = Day › 価格帯別 (line amount, ¥50k steps)
    member          text NOT NULL,          -- e.g. ゲームデスク, Ryzen7, x70, RTX 5070
    units           integer,
    amount_yen      bigint,
    PRIMARY KEY (d, dimension, member)
);

-- PC受注状況 › 一覧: daily orders per company (Dospara column G incl. corporate). NOT RECEIVED YET — layout provisional.
CREATE TABLE src.company_orders_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    company_id      integer NOT NULL REFERENCES dim.company,
    orders          integer NOT NULL,
    PRIMARY KEY (d, company_id)
);

-- PC受注状況 › 注文履歴: competitors' order numbers by hour. NOT RECEIVED YET — layout provisional.
CREATE TABLE src.company_order_no_log (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    hour            smallint NOT NULL CHECK (hour BETWEEN 0 AND 23),
    company_id      integer NOT NULL REFERENCES dim.company,
    order_no_text   text NOT NULL,
    order_no_num    bigint,                 -- numeric part, used to derive daily orders
    PRIMARY KEY (d, hour, company_id)
);

-- PC商品詳細ページ_GA4 › GA4_日次 has ~120 count columns in ~25 blocks, not one funnel:
-- the main funnel (all / desktop / phone), parts pages, brand funnels (GALLERIA desk, TW-G,
-- Lightning-G, Magnate-G, gaming notebook), and many page-path studies (game top → category
-- → product page, feature pages, light / heavy gamer pages, DX-R5 …). Most blocks were
-- filled only for a period. So: one catalogue row per count column, one value per day.
-- Rate columns are not loaded (calculated when shown). The 受注 columns inside the brand
-- blocks are ISM order counts copied from the customisation sheet, not GA4: not loaded here.
CREATE TABLE dim.ga4_metric (
    metric_code     text PRIMARY KEY,       -- e.g. pc.all.page_users, pc.mobile.cart, brand.twg.purchase
    block           text NOT NULL,          -- e.g. PC funnel, Parts funnel, GALLERIA desk, Game top path
    device          text NOT NULL CHECK (device IN ('all','desktop','mobile')),
    label_ja        text NOT NULL,          -- column header as in the sheet
    source_column   text NOT NULL,          -- GA4_日次 column letter
    denominator     text REFERENCES dim.ga4_metric,   -- the count its rate is taken against
    first_date      date,
    last_date       date                    -- NULL = still filled
);

CREATE TABLE src.ga4_metric_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    metric_code     text NOT NULL REFERENCES dim.ga4_metric,
    value           numeric NOT NULL,       -- counts; numeric because 2023-12-28..31 are estimates with decimals.
                                            -- One stray cell: カートイン (column HE) on 2024-12-28 reads 0.07 — load as NULL / ask.
    is_estimated    boolean NOT NULL DEFAULT false,
    PRIMARY KEY (d, metric_code)
);

-- PC商品詳細ページ_GA4 › カスタマイズ元データ, long format. Already daily totals from NEO.
-- 2023-01-01 onward. Values can be negative (カスタマイズ金額（B） on 14 days). One cell shows
-- '#######' (金額（GN）): load as missing.
-- Not loaded from this workbook: セッション (2024-02-01 → 04-14), サービス (SS / 延長保証 /
-- 安心ワイド保証 attach figures, 2024-02-01 → 07-17) and USERGRAM_日次 (2 days filled). All three
-- stopped in 2024; add tables only if the department wants them back.
CREATE TABLE src.customisation_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    category        text NOT NULL,          -- ALL, GD, GN, CD, CN, ID, IN, B  (no TW group here; B = 法人)
    measure         text NOT NULL,          -- ALL: orders, order_amount, custom_count, custom_amount,
                                            --      peripheral_count, peripheral_amount, and 30 option counts
                                            -- per category: units, amount, units_with_custom,
                                            --      amount_with_custom, custom_amount, custom_count
    value           numeric NOT NULL,
    PRIMARY KEY (d, category, measure)
);

-- PC受注状況 column G as pasted into the GA4 workbook (column S / C). Kept separate:
-- it counts differently from ISM (includes corporate).
CREATE TABLE src.pc_order_status_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date PRIMARY KEY REFERENCES dim.calendar,
    orders          integer NOT NULL
);

-- 通販5カテゴリ集計 › 全体 / PC / DIY / 中古販売 / 中古買取 / サービス, columns A–D.
CREATE TABLE src.ga4_area_channel_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    area            text NOT NULL REFERENCES dim.site_area,
    channel_name    text NOT NULL REFERENCES dim.ga4_channel,
    sessions        integer NOT NULL,
    purchases       integer NOT NULL,
    PRIMARY KEY (d, area, channel_name)
);

-- Same sheets, columns L–N: GA4's own daily total. Stored separately because GA4 totals
-- do not always equal the sum of channel rows.
CREATE TABLE src.ga4_area_total_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    area            text NOT NULL REFERENCES dim.site_area,
    sessions        integer NOT NULL,
    purchases       integer NOT NULL,
    PRIMARY KEY (d, area)
);

-- 通販5カテゴリ集計 › AIRAWデータ. The date column mixes real dates and text ('2026-07-01'):
-- parse both. (The area sheets hold dates as numbers, 20250901.)
CREATE TABLE src.ga4_referral_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    source_medium   text NOT NULL,          -- e.g. chatgpt.com / (none)
    sessions        integer NOT NULL,
    purchases       integer NOT NULL,
    PRIMARY KEY (d, source_medium)
);

-- 通販5カテゴリ集計 › 月次予算 (44期). The source of all targets.
CREATE TABLE src.target_monthly (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    month_start     date NOT NULL,
    area            text NOT NULL REFERENCES dim.site_area,
    channel_class   text NOT NULL CHECK (channel_class IN ('ALL','Organic','Direct','Paid')),
    metric          text NOT NULL CHECK (metric IN ('sessions','cv','session_share','cvr')),
    value           numeric NOT NULL,
    PRIMARY KEY (month_start, area, channel_class, metric)
);

-- Search Console, per day per query (the GSC sheets the keyword tracker reads).
CREATE TABLE src.gsc_query_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    keyword_id      integer NOT NULL REFERENCES dim.keyword,
    clicks          integer,
    impressions     integer,
    ctr             numeric,                -- as reported by GSC (no fixed scale: a fixed scale rounds silently)
    position        numeric,                -- average position as reported by GSC, kept at full precision
                                            -- (the sheets hold more than 4 decimals); NULL when the sheet shows '-'
                                            -- PC keywords have position only; clicks / impressions exist for DIY
    PRIMARY KEY (d, keyword_id)
);

-- 注力KW集計: rank-tracking tool readings (定点) for Dospara and Mouse.
CREATE TABLE src.rank_check_daily (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    d               date NOT NULL REFERENCES dim.calendar,
    keyword_id      integer NOT NULL REFERENCES dim.keyword,
    company_id      integer NOT NULL REFERENCES dim.company,
    rank            numeric(6,2),           -- NULL when not ranked
    out_of_range    boolean NOT NULL DEFAULT false,   -- the sheet shows 圏外
    PRIMARY KEY (d, keyword_id, company_id)
);

-- キャンペーンページデータ集計: daily figures per page. Today only sale days: 58 Sat/Sun and 14
-- weekdays in long-weekend / holiday periods (72 days, 2026-04-04 → 11-01); full weeks once pulled from the GA4 API. Not every block has
-- every column (paid_sessions only in April; AU and DAU/WAU from late May).
-- Not loaded: the one-off blocks for 5/23–5/31 (two product pages, model-to-model moves,
-- シナリオ経由遷移) — they are not page figures.
CREATE TABLE src.campaign_page_daily (
    batch_id          bigint NOT NULL REFERENCES meta.import_batch,
    d                 date NOT NULL REFERENCES dim.calendar,
    page_id           integer NOT NULL REFERENCES dim.campaign_page,
    sessions          integer,
    active_users      integer,
    cv                integer,
    organic_sessions  integer,
    paid_sessions     integer,
    from_top          integer,              -- TOPからの遷移数
    product_detail    integer,              -- 商品詳細 clicks
    dau_wau           numeric(6,4),         -- delivered as a ratio by GA4
    PRIMARY KEY (d, page_id)
);

-- Weekend sales as reported in the campaign workbook (point-in-time pulls). Kept for
-- reconciliation only; the dashboard calculates weekend sales from src.order_line.
CREATE TABLE src.campaign_weekend_reported (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    date_from       date NOT NULL,
    date_to         date NOT NULL,
    units           integer,
    amount_yen      bigint,
    note            text,                   -- e.g. 2万値上げ
    PRIMARY KEY (date_from, date_to)
);

-- Which models were listed on which sale page (掲載モデル別販売台数 sheets; partial history).
CREATE TABLE src.campaign_listing (
    batch_id        bigint NOT NULL REFERENCES meta.import_batch,
    page_id         integer NOT NULL REFERENCES dim.campaign_page,
    model_no        integer NOT NULL REFERENCES dim.model,
    listed_from     date NOT NULL,
    listed_to       date,
    role            text CHECK (role IN ('main','comparison','new','limited')),
    PRIMARY KEY (page_id, model_no, listed_from)
);

-- Price changes, banner moves, campaign switches: what the weekly notes record as causes.
CREATE TABLE src.event_log (
    event_id        bigserial PRIMARY KEY,
    d               date NOT NULL,
    event_type      text NOT NULL CHECK (event_type IN
                      ('price_up','price_down','campaign_start','campaign_end','banner_change',
                       'listing_change','layout_change','ad_change','other')),
    scope           text,                   -- e.g. GALLERIAデスク, model 25585, 34周年カスタマイズ
    description     text NOT NULL,
    source          text                    -- e.g. キャンペーンページデータ集計 › セッション比較1026
);

-- Written weekly analysis (optional; plain text).
CREATE TABLE src.weekly_note (
    note_id         bigserial PRIMARY KEY,
    week_label      text NOT NULL,          -- e.g. 2026-10-24/25
    page_id         integer REFERENCES dim.campaign_page,
    body            text NOT NULL,
    source          text
);

-- -------------------------------------------------------------------------------------
-- mart — calculated by script and stored
-- -------------------------------------------------------------------------------------

-- Daily units / revenue per model and channel, rebuilt from src.order_line after each load.
-- For per-model views and the J3 rule. Not for category / GPU / CPU breakdowns (see dim.model).
CREATE TABLE mart.sales_daily_model (
    d               date NOT NULL REFERENCES dim.calendar,
    model_no        integer NOT NULL REFERENCES dim.model,
    sales_channel   text NOT NULL REFERENCES dim.sales_channel,
    units           integer NOT NULL,
    amount_yen      bigint NOT NULL,
    order_lines     integer NOT NULL,
    PRIMARY KEY (d, model_no, sales_channel)
);

-- One long-term series per dimension: pasted history (to 2025-12-31) + order lines (2026 on),
-- so trend and year-on-year charts read one table. `source` says which. Built from each
-- line's own category / GPU / CPU, with category passed through dim.category_map.
-- Members follow the Day sheet (e.g. cpu 'Core i7_N' and gpu '[N]x60' for notebooks).
CREATE TABLE mart.sales_daily_dim (
    d               date NOT NULL REFERENCES dim.calendar,
    dimension       text NOT NULL CHECK (dimension IN
                      ('total','category','form','cpu','gpu_tier','gpu_model',
                       'price_band_50k','price_band_100k')),
                                            -- the two band schemes are separate dimensions: a member
                                            -- such as 200000 exists in both and means different things.
                                            -- price_band_100k has no pasted history (order lines only).
    member          text NOT NULL,
    units           integer NOT NULL,
    amount_yen      bigint,
    source          text NOT NULL CHECK (source IN ('order_lines','pasted_history')),
    PRIMARY KEY (d, dimension, member)
);

-- Daily targets spread from the monthly budget (the rule in 通販5カテゴリ集計 › 目標):
--   ALL / Organic sessions and ALL cv:  monthly value ÷ days in month
--   Direct, Paid sessions:              daily ALL sessions × monthly session_share
--   Direct, Paid cv:                    daily sessions of that class × monthly cvr
--   Organic cv:                         daily Organic sessions × (daily ALL cv ÷ daily ALL sessions)
CREATE TABLE mart.target_daily (
    d               date NOT NULL REFERENCES dim.calendar,
    area            text NOT NULL REFERENCES dim.site_area,
    channel_class   text NOT NULL CHECK (channel_class IN ('ALL','Organic','Direct','Paid')),
    metric          text NOT NULL CHECK (metric IN ('sessions','cv')),
    value           numeric NOT NULL,
    rule_version    text NOT NULL,
    PRIMARY KEY (d, area, channel_class, metric)
);

-- Competitor daily orders derived from the order-number log (end-of-day number minus the
-- previous day's). Only if PC受注状況 › 一覧 does not already hold these counts.
CREATE TABLE mart.company_orders_derived (
    d               date NOT NULL REFERENCES dim.calendar,
    company_id      integer NOT NULL REFERENCES dim.company,
    orders          integer NOT NULL,
    method          text NOT NULL,
    PRIMARY KEY (d, company_id)
);

-- -------------------------------------------------------------------------------------
-- rule — SalesPage J3 / J4 / J5
-- -------------------------------------------------------------------------------------
CREATE TABLE rule.condition (
    rule_code       text NOT NULL CHECK (rule_code IN ('J3','J4','J5')),
    valid_from      date NOT NULL,
    threshold       numeric NOT NULL,       -- J3 0.10, J4 2 (points), J5 0.05
    unit            text NOT NULL CHECK (unit IN ('relative','points')),
    week_definition text NOT NULL CHECK (week_definition IN ('wed_tue','mon_sun','weekend')),
    is_provisional  boolean NOT NULL DEFAULT true,
    PRIMARY KEY (rule_code, valid_from)
);

CREATE TABLE rule.run (
    run_id          bigserial PRIMARY KEY,
    started_at      timestamptz NOT NULL DEFAULT now(),
    batch_ids       bigint[] NOT NULL,      -- the imports the run read
    code_version    text NOT NULL
);

CREATE TABLE rule.result (
    run_id          bigint NOT NULL REFERENCES rule.run,
    rule_code       text NOT NULL CHECK (rule_code IN ('J3','J4','J5')),
    week_start      date NOT NULL,
    subject_type    text NOT NULL CHECK (subject_type IN ('model','company','page')),
    subject_key     text NOT NULL,          -- model_no, company name or page_id
    prev_value      numeric,
    curr_value      numeric,
    change          numeric,
    verdict         text NOT NULL CHECK (verdict IN ('OK','NG','NOT_CHECKED')),
    reason          text,
    PRIMARY KEY (run_id, rule_code, week_start, subject_type, subject_key)
);
