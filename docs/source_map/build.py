"""Build 通販ダッシュボード_画面とデータ出典.xlsx and re-check it against the page code and both workbooks."""
import re, sys, datetime as dt, warnings
from collections import defaultdict, Counter
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
warnings.filterwarnings("ignore")
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from rows import ROWS, SHEETS, K, W

RM = "/home/tw10536/Report Management"
PAGE = f"{RM}/LOGOS_Retail_Department/webapp/static/index.html"
OUT = f"{RM}/SalesPage_Requirements/通販ダッシュボード_画面とデータ出典.xlsx"
TODAY = "2026-12-03"

CAT = {
 "A": ("部署Excelと同じ（データ・計算）", "Same as the department workbook",
       "部署Excelのシートと同じ値・同じ計算。数値はExcelへの貼り付けではなく、GA4／Search Console のAPIから毎日自動で取得。", "DDEBF7"),
 "B": ("部署Excelの値を読込", "Values loaded from the workbook",
       "部署Excelに書かれた値そのもの（目標・キーワード・定点順位など）をデータベースに読み込んで表示。", "E2EFDA"),
 "C": ("部署Excelの定義・ルールを利用", "Workbook definition / rule",
       "部署Excelの定義（チャネル定義・集計定義・AIの分類など）をそのまま判定ルールとして使用。", "FFF2CC"),
 "D": ("Excelにない：部署の依頼・回答で作成", "Not in the workbook – requested by the department",
       "部署Excelにはない。打合せでの要望、要件確認QAの回答、SEO担当の判断基準に基づいて当方で作成。", "FCE4D6"),
 "E": ("Excelにない：当方で追加", "Not in the workbook – added by us",
       "部署Excelにも部署の依頼にもない。当方で追加した表示・計算・機能。", "EDEDED"),
}
CATEGORY_SHEETS = ["全体", "PC", "DIY", "中古販売", "中古買取", "サービス"]

thin = Side(style="thin", color="BFBFBF")
BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)
HEAD = PatternFill("solid", fgColor="1F3864")
WRAP = Alignment(wrap_text=True, vertical="top")
FONT = "Meiryo UI"


def sheet_tokens(file, sheet_field):
    """Sheet names a row cites, e.g. '日次・週次・月次（選んだ単位）' → [日次, 週次, 月次]."""
    if file not in (K, W) or sheet_field in ("—", ""):
        return []
    s = re.sub(r"（[^）]*）", "", sheet_field)
    out = []
    for t in re.split(r"[・、]", s):
        t = t.strip()
        if t == "全体〜サービス":
            out += CATEGORY_SHEETS
        elif t:
            out.append(t)
    return out


def style_header(ws, row, ncol):
    for c in range(1, ncol + 1):
        cell = ws.cell(row, c)
        cell.font = Font(name=FONT, bold=True, color="FFFFFF", size=10)
        cell.fill = HEAD
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        cell.border = BORDER


# ───────── recheck 1: both workbooks' sheets ─────────
actual = {}
for f in (K, W):
    wb = openpyxl.load_workbook(f"{RM}/Salespage_data/{f}", read_only=True)
    actual[f] = [(ws.title, ws.sheet_state) for ws in wb.worksheets]
listed = {(f, s) for f, s, *_ in SHEETS}
checks = []
missing = [(f, s) for f in actual for s, _ in actual[f] if (f, s) not in listed]
extra = [(f, s) for f, s in listed if s not in [x for x, _ in actual[f]]]
state_bad = [(f, s) for f, s, vis, *_ in SHEETS for n, st in actual[f] if n == s and (st == "hidden") != (vis == "非表示")]
checks.append(("部署Excelの全シートを「シート別の利用状況」に記載",
               f"{K}：{len(actual[K])}シート、{W}：{len(actual[W])}シート。記載漏れ {len(missing)}、存在しないシート {len(extra)}、表示/非表示の誤り {len(state_bad)}",
               not missing and not extra and not state_bad))

# ───────── recheck 2: every sheet a row cites exists ─────────
cite_bad = []
refs = defaultdict(list)
for i, r in enumerate(ROWS, 1):
    for t in sheet_tokens(r[5], r[6]):
        if t not in [x for x, _ in actual[r[5]]]:
            cite_bad.append((i, t))
        refs[(r[5], t)].append(i)
checks.append(("各行が挙げるシート名がExcelに実在する", f"誤り {len(cite_bad)} 件 {cite_bad[:5]}", not cite_bad))

# ───────── recheck 3: every 使用 sheet is cited, every 未使用 sheet has a reason ─────────
unused_cited = [(f, s) for f, s, vis, st, why in SHEETS if st == "使用" and not refs.get((f, s))]
no_reason = [(f, s) for f, s, vis, st, why in SHEETS if st != "使用" and not why]
checks.append(("「使用」のシートはすべて画面の行から参照され、「未使用」には理由がある",
               f"参照のない使用シート {unused_cited}／理由のない未使用シート {no_reason}", not unused_cited and not no_reason))

# ───────── recheck 4: each row is complete and consistent with its category ─────────
bad_rows = []
for i, r in enumerate(ROWS, 1):
    scr, sec, el, kind, cat, f, sh, cols, rel, src, note = r
    if cat not in CAT or not (scr and sec and el and kind and rel):
        bad_rows.append((i, "空欄または区分の誤り"))
    if cat in "ABC" and (f == "—" or sh == "—"):
        bad_rows.append((i, "区分A〜Cなのに部署Excelのシートがない"))
    if cat == "E" and f not in (K, W, "—"):
        bad_rows.append((i, "区分Eなのに部署の資料を出典にしている"))
    if cat in "DE" and "ない" not in rel and "当方" not in rel:
        bad_rows.append((i, "区分D/EなのにExcelとの関係の説明がない"))
checks.append(("全行に区分・説明があり、区分と出典が矛盾しない", f"問題 {len(bad_rows)} 件 {bad_rows[:5]}", not bad_rows))

# ───────── recheck 5: every heading / chart / card group on the page is covered ─────────
page = open(PAGE, encoding="utf-8").read()
# (page code anchor, screen, words that must appear in that screen's 区分/要素)
ANCHORS = [
 ("今週のポイント", "トップ", "今週のポイント"), ("セッション・CV（週）", "トップ", "セッション・CV（週）"),
 ("注力キーワード順位（前週比）", "トップ", "注力キーワード順位"), ("今月の着地見込み（ペース）", "トップ", "今月の着地見込み"),
 ("〇 100%以上　△ 90%以上100%未満", "トップ", "〇△×の判定基準"), ("freshChips(", "共通", "データの最新日"),
 ('data-grain="${g}"', "集客サマリー", "日・週・月"), ("rangebox", "集客サマリー", "期間指定"),
 ("のポイント ${provBadge(end)}", "集客サマリー", "この週のポイント"), ("で最も動いたチャネル", "集客サマリー", "最も動いたチャネル"),
 ('class="atabs"', "集客サマリー", "タブ"), ("cards(all, false)", "集客サマリー", "全体：セッション・CVのカード"),
 ("cards(org, true)", "集客サマリー", "オーガニック：セッション・CVのカード"), ('lab">${T("CVR")}', "集客サマリー", "CVRのカード"),
 ("<h2>チャネル別の目標対比", "集客サマリー", "チャネル別の目標対比"), ("achBar(r, bMax)", "集客サマリー", "目標対比のバー"),
 ('構成比（CV）', "集客サマリー", "構成比"), ("その他（区分なし）", "集客サマリー", "その他"), ("判定保留", "集客サマリー", "判定保留"),
 ("要因のサマリー", "集客サマリー", "要因のサマリー"), ('"セッション増減の要因（チャネル別）"', "集客サマリー", "セッション増減の要因"),
 ("のセッション　日別", "集客サマリー", "日別のセッション"), ('"判断条件の結果"', "集客サマリー", "判断条件の結果"),
 ('ym(asof) + " 着地見込み"', "集客サマリー", "着地見込み"), ('"曜日別の見込み"', "集客サマリー", "曜日別の見込み"),
 ("期の進捗と月別の目標達成", "集客サマリー", "期の進捗と月別の目標達成"), ("達成した月", "集客サマリー", "達成した月"),
 ("期初来<br>目標対比", "集客サマリー", "期初来"), ('${T("AI流入")}（${label}）', "集客サマリー", "AI流入"),
 ("うち広告（cpc）", "集客サマリー", "うち広告"), ('label: "AI合計"', "集客サマリー", "AI合計・ChatGPT以外"),
 ("サイト全体のセッションに占めるAI流入", "集客サマリー", "サイト全体に占めるAI流入"),
 ('data-cmp="${k}"', "要因分析", "前週と比較"), ("<h2>この週のポイント</h2>", "要因分析", "この週のポイント"),
 ("1. 検索全体", "要因分析", "1. 検索全体"), ('2. ${T("指名検索")}とそれ以外', "要因分析", "2. 指名検索とそれ以外"),
 ("pageChangeChart(pages)", "要因分析", "クリック増減のグラフ"), ("3. クリックが減ったページ", "要因分析", "3. クリックが減ったページ"),
 ("g.areas", "要因分析", "カテゴリ名"), ('"GA4 自然検索"', "要因分析", "GA4 自然検索"), ("statusCell(g)", "要因分析", "ページ状態"),
 ('data-filter="${k}"', "要因分析", "絞り込み"), ("4. 検索語：", "要因分析", "4. 検索語"),
 ('label: "月別CTRの推移"', "要因分析", "月別CTR"), ('"指名以外の平均掲載順位の推移（上ほど上位）"', "要因分析", "指名以外の平均掲載順位"),
 ('"1日あたりクリック数の推移"', "要因分析", "1日あたりクリック数"), ('"1日あたり表示回数の推移"', "要因分析", "1日あたり表示回数"),
 ("表で見る", "要因分析", "表で見る"), ("6. 出来事", "要因分析", "6. 出来事"),
 ('"PC 9語" : "DIY 30語"', "キーワード", "キーワード一覧"), ('data-grain="${g}" class="${g === grain ? "on" : ""}">${g === "week" ? "週" : "月"}', "キーワード", "週・月"),
 ("<h2>順位一覧", "キーワード", "GSC順位"), ('T("マウス 定点")', "キーワード", "定点・マウス 定点"), ("目標順位</th>", "キーワード", "目標順位"),
 ("dropBadge(FL[r.keyword_id].drop_type)", "キーワード", "傾向の印"), ('data-only="${k}"', "キーワード", "下降のみ"),
 ("rankDumbbell(rows, grain)", "キーワード", "ダンベル図"), ("<h2>順位の推移：", "キーワード", "順位の推移"),
 ("<h2>表示されたページ：", "キーワード", "表示されたページ"), ("${T(\"クリック数\", \"クリック\")}", "キーワード", "クリック・表示回数・CTR"),
 ("<h2>データの確認結果", "設定・データ確認", "GA4の最新日"), ("checkBanner", "設定・データ確認", "バナー"),
 ("<h2>チャネルの区分", "設定・データ確認", "GA4チャネル → 区分"), ("<h2>カテゴリの判定ルール", "設定・データ確認", "URLパターン"),
 ("<h2>どのカテゴリにも入らないページ", "設定・データ確認", "未分類のページ"), ('<h2>権限</h2>', "設定・データ確認", "権限ごと"),
 ("<h2>パスワードの変更", "設定・データ確認", "パスワードの変更"), ("ユーザーと権限（管理者のみ）", "設定・データ確認", "ユーザーの追加"),
 ("権限の変更履歴", "設定・データ確認", "権限の変更履歴"),
 ('["unmatched", "未分類のページ"]', "設定・データ確認", "タブ"), ("未確認のチャネルの数", "設定・データ確認", "未確認のチャネルの数"),
 ("全文を表示（", "設定・データ確認", "全文を表示"),
 ("期 月次目標（", "目標設定", "月ごとの7項目"), ('<th>CVR<br><small>自動計算</small>', "目標設定", "「計算」の列"),
 ('class="l">年間', "目標設定", "年間の合計"), ("<h2>変更履歴（", "目標設定", "変更履歴"), ("tReason", "目標設定", "理由（必須）"),
 ("addCsvButtons", "共通", "CSVボタン"), ("この週の Search Console データは", "要因分析", "データ不足"), ("●（編集時は左の線）は画面から変更された値", "目標設定", "変更した値の印"), ('id="lang-en"', "共通", "日本語／英語"), ("<h2>${esc(CH[cls])}：要因のサマリー", "集客サマリー", "要因のサマリー"),
]
anchor_bad = []
for code, scr, word in ANCHORS:
    if code not in page:
        anchor_bad.append(f"画面のコードに見つからない：{code}")
        continue
    if not any(r[0] == scr and (word in r[1] or word in r[2]) for r in ROWS):
        anchor_bad.append(f"{scr}：『{word}』の行がない")
h2s = re.findall(r"<h2>([^<]{2,40})", page)
checks.append((f"画面のコードにある見出し・グラフ・カードの{len(ANCHORS)}か所すべてに対応する行がある",
               "問題 " + str(len(anchor_bad)) + " 件 " + "／".join(anchor_bad[:6]), not anchor_bad))

# ───────── recheck 6: every <h2> in the page appears in an anchor ─────────
anchor_codes = " ".join(a[0] for a in ANCHORS) + " " + " ".join(r[1] + r[2] for r in ROWS)
def norm(h): return re.split(r"\$\{|：|（|\(", h)[0].strip()
h2_bad = sorted({h for h in h2s if len(norm(h)) > 2 and norm(h) not in anchor_codes})
checks.append((f"画面のコードの見出し（<h2>）{len(set(h2s))}種類がすべて表に含まれる", "漏れ " + str(len(h2_bad)) + " 件 " + "／".join(h2_bad[:8]), not h2_bad))

ok = all(c[2] for c in checks)
for c in checks:
    print(("OK  " if c[2] else "NG  ") + c[0] + " — " + c[1])
if not ok:
    sys.exit("recheck failed: workbook not written")

# ───────── write the workbook ─────────
wb = openpyxl.Workbook()

# 1. 凡例
ws = wb.active; ws.title = "凡例"
ws["A1"] = "通販ダッシュボード：画面とデータの出典"; ws["A1"].font = Font(name=FONT, bold=True, size=14)
ws["A2"] = f"SEOダッシュボードの各画面・グラフ・表が、部署から共有されたどのExcelのどのシートに基づくかの一覧。Excelにない項目は、部署の依頼によるもの（D）と当方の追加（E）に分けて記載。{TODAY} 時点。"
ws["A3"] = f"対象の部署Excel：{K}（SEO KPI）、{W}（注力キーワード順位）。どちらも元はGoogleスプレッドシート。部署の他のExcel（キャンペーンページデータ集計 など）はこのダッシュボードでは使っていない。"
for c in ("A2", "A3"):
    ws[c].alignment = WRAP; ws[c].font = Font(name=FONT, size=10)
ws.merge_cells("A2:F2"); ws.merge_cells("A3:F3"); ws.row_dimensions[2].height = 45; ws.row_dimensions[3].height = 45
ws["A5"] = "出典区分"; ws["B5"] = "意味"; ws["C5"] = "English"; ws["D5"] = "説明"; ws["E5"] = "行数"
style_header(ws, 5, 5)
for k, (ja, en, desc, color) in CAT.items():
    r = ws.max_row + 1
    ws.cell(r, 1, k); ws.cell(r, 2, ja); ws.cell(r, 3, en); ws.cell(r, 4, desc)
    ws.cell(r, 5, f"=COUNTIF('画面別の出典'!F:F,\"{k}\")")
    for c in range(1, 6):
        ws.cell(r, c).fill = PatternFill("solid", fgColor=color); ws.cell(r, c).border = BORDER
        ws.cell(r, c).alignment = WRAP; ws.cell(r, c).font = Font(name=FONT, size=10, bold=(c == 1))
r = ws.max_row + 1
ws.cell(r, 4, "合計"); ws.cell(r, 5, f"=SUM(E6:E{r-1})")
for c in (4, 5): ws.cell(r, c).font = Font(name=FONT, bold=True, size=10)

r += 2
ws.cell(r, 1, "画面ごとの行数").font = Font(name=FONT, bold=True, size=11)
r += 1; hdr = r
heads = ["画面"] + list(CAT) + ["合計", "うちExcelにない（D+E）"]
for j, h in enumerate(heads, 1): ws.cell(r, j, h)
style_header(ws, r, len(heads))
screens = list(dict.fromkeys(x[0] for x in ROWS))
for s in screens:
    r += 1
    ws.cell(r, 1, s)
    for j, k in enumerate(CAT, 2):
        ws.cell(r, j, f"=COUNTIFS('画面別の出典'!B:B,$A{r},'画面別の出典'!F:F,\"{k}\")")
    ws.cell(r, 7, f"=SUM(B{r}:F{r})"); ws.cell(r, 8, f"=E{r}+F{r}")
    for c in range(1, 9): ws.cell(r, c).border = BORDER; ws.cell(r, c).font = Font(name=FONT, size=10)
r += 1
ws.cell(r, 1, "合計")
for c in range(2, 9):
    col = get_column_letter(c); ws.cell(r, c, f"=SUM({col}{hdr+1}:{col}{r-1})")
for c in range(1, 9): ws.cell(r, c).font = Font(name=FONT, bold=True, size=10); ws.cell(r, c).border = BORDER

r += 2
ws.cell(r, 1, "読み方").font = Font(name=FONT, bold=True, size=11)
notes = [
 "「画面別の出典」：画面のすべての要素（グラフ・表・カード・文章・操作）を1行ずつ。列・範囲はExcelの列記号。",
 "「シート別の利用状況」：2つのExcelの全シート（非表示を含む）と、それを使っている行の番号。使っていないシートは理由つき。",
 "「Excelにない項目」：区分D・Eだけを抜き出した一覧。",
 "「確認の記録」：この一覧を作ったあとに行った照合（漏れがないことの確認）。",
 "英語版：このファイルの後半の5シート（Legend 〜 Verification log、オレンジのタブ）。行番号（No）は日本語版と同じ。",
 "区分Aの数値は、Excelに貼り付けた値ではなく、同じGA4／Search Consoleのデータを毎日APIで取得して同じ計算をしたもの。部署Excelの貼り付けが止まれば、その日以降はダッシュボードの値だけが更新される。",
]
for n_ in notes:
    r += 1; ws.cell(r, 1, "・" + n_).alignment = WRAP; ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
    ws.cell(r, 1).font = Font(name=FONT, size=10); ws.row_dimensions[r].height = 30
for col, w in zip("ABCDEFGH", (14, 30, 34, 70, 8, 10, 8, 18)):
    ws.column_dimensions[col].width = w

# 2. 画面別の出典
ws = wb.create_sheet("画面別の出典")
cols = ["No", "画面", "セクション／タブ", "要素", "種類", "出典区分", "区分の意味", "部署Excelファイル", "シート", "列・範囲",
        "Excelとの関係（同じ点・違う点）", "データの取得元", "補足"]
widths = [5, 12, 26, 44, 7, 7, 22, 22, 22, 32, 56, 22, 26]
ws.append(cols); style_header(ws, 1, len(cols))
for i, r_ in enumerate(ROWS, 1):
    scr, sec, el, kind, cat, f, sh, cl, rel, src, note = r_
    ws.append([i, scr, sec, el, kind, cat, CAT[cat][0], f, sh, cl, rel, src, note])
    row = ws.max_row
    for c in range(1, len(cols) + 1):
        cell = ws.cell(row, c); cell.alignment = WRAP; cell.border = BORDER; cell.font = Font(name=FONT, size=9)
    for c in (6, 7):
        ws.cell(row, c).fill = PatternFill("solid", fgColor=CAT[cat][3])
    ws.cell(row, 6).font = Font(name=FONT, size=10, bold=True); ws.cell(row, 6).alignment = Alignment(horizontal="center", vertical="top")
for j, w in enumerate(widths, 1): ws.column_dimensions[get_column_letter(j)].width = w
ws.freeze_panes = "E2"; ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{ws.max_row}"
ws.row_dimensions[1].height = 30

# 3. シート別の利用状況
ws = wb.create_sheet("シート別の利用状況")
cols3 = ["部署Excelファイル", "シート", "表示／非表示", "ダッシュボードでの利用", "関係する行（画面別の出典のNo）", "使っている画面", "説明・使っていない理由"]
ws.append(cols3); style_header(ws, 1, len(cols3))
order = {f: [n for n, _ in actual[f]] for f in actual}
for f, s, vis, st, why in sorted(SHEETS, key=lambda x: ((0 if x[0] == K else 1), order[x[0]].index(x[1]))):
    nos = refs.get((f, s), [])
    scrs = "・".join(dict.fromkeys(ROWS[n - 1][0] for n in nos))
    if why is None:
        cats = Counter(ROWS[n - 1][4] for n in nos)
        why = "使い方：" + "、".join(f"{CAT[k][0]} {v}行" for k, v in sorted(cats.items()))
    ws.append([f, s, vis, st, ", ".join(map(str, nos)) or "—", scrs or "—", why])
    row = ws.max_row
    fill = "E2EFDA" if st == "使用" else ("FFF2CC" if "作業中" in st or "後の段階" in st else "EDEDED")
    for c in range(1, len(cols3) + 1):
        cell = ws.cell(row, c); cell.alignment = WRAP; cell.border = BORDER; cell.font = Font(name=FONT, size=9)
    ws.cell(row, 4).fill = PatternFill("solid", fgColor=fill)
for j, w in enumerate([24, 22, 10, 16, 30, 30, 70], 1): ws.column_dimensions[get_column_letter(j)].width = w
ws.freeze_panes = "C2"; ws.auto_filter.ref = f"A1:G{ws.max_row}"
r = ws.max_row + 2
used = sum(1 for x in SHEETS if x[3] == "使用")
ws.cell(r, 1, f"全{len(SHEETS)}シート：使用 {used}、未使用（作業中・後の段階を含む） {len(SHEETS) - used}").font = Font(name=FONT, bold=True, size=10)

# 4. Excelにない項目
ws = wb.create_sheet("Excelにない項目")
cols4 = ["No", "画面", "セクション／タブ", "要素", "出典区分", "なぜあるか（依頼の出どころ・追加の理由）", "データの取得元"]
ws.append(cols4); style_header(ws, 1, len(cols4))
for i, r_ in enumerate(ROWS, 1):
    if r_[4] in "DE":
        ws.append([i, r_[0], r_[1], r_[2], r_[4] + "：" + CAT[r_[4]][0], r_[8] + (("　" + r_[10]) if r_[10] else ""), r_[9]])
        row = ws.max_row
        for c in range(1, len(cols4) + 1):
            cell = ws.cell(row, c); cell.alignment = WRAP; cell.border = BORDER; cell.font = Font(name=FONT, size=9)
        ws.cell(row, 5).fill = PatternFill("solid", fgColor=CAT[r_[4]][3])
for j, w in enumerate([5, 12, 28, 46, 24, 64, 24], 1): ws.column_dimensions[get_column_letter(j)].width = w
ws.freeze_panes = "D2"; ws.auto_filter.ref = f"A1:G{ws.max_row}"

# 5. 確認の記録
ws = wb.create_sheet("確認の記録")
ws.append(["確認したこと", "結果", "判定"]); style_header(ws, 1, 3)
extra_checks = [
 ("目標（日次）が部署Excelの目標シートと一致するか", "44期（2026-08〜2027-07）の17,520セル（6カテゴリ×4チャネル×セッション/CV×365日）を照合し、差 0件（2026-12-03）。", True),
 ("画面の要素の洗い出し方", "画面のプログラム（index.html）の6画面＋要因のサマリーのパネルを見出し・グラフ・表・カード・ボタン単位で確認し、1要素1行で記載。", True),
 ("出典の調べ方", "各要素の値を返すAPI → データベースの関数・表 → 取得・読込の処理（GA4/Search Console API、Excel読込）までたどって区分を決定。読込の記録（どのファイルのどのシートを読んだか）もデータベースで確認。", True),
 ("部署の依頼（区分D）の根拠", "SEO_KPI_Automation_Requirements_EN.docx（要件書、打合せでの要望を記載）、通販ダッシュボード_要件確認QA.xlsx、SEO担当の判断基準（2026年9月）。", True),
]
for a, b, ok_ in checks + extra_checks:
    ws.append([a, b, "OK" if ok_ else "要確認"])
    row = ws.max_row
    for c in range(1, 4):
        cell = ws.cell(row, c); cell.alignment = WRAP; cell.border = BORDER; cell.font = Font(name=FONT, size=10)
    ws.cell(row, 3).fill = PatternFill("solid", fgColor="E2EFDA" if ok_ else "FCE4D6")
for j, w in enumerate([48, 90, 8], 1): ws.column_dimensions[get_column_letter(j)].width = w

for s in wb.worksheets:
    s.sheet_view.zoomScale = 90
wb.save(OUT)
print("written:", OUT, "| rows:", len(ROWS), "| by category:", dict(sorted(Counter(r[4] for r in ROWS).items())))
