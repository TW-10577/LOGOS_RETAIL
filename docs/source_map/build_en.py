"""Add the English sheets to 通販ダッシュボード_画面とデータ出典.xlsx (Japanese sheets first, English after).

Importing build runs every recheck of the Japanese edition first (and rewrites it, unchanged);
nothing is written here unless those pass and the English text lines up row for row.
"""
import sys
from collections import Counter
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
sys.path.insert(0, __file__.rsplit("/", 1)[0])
import build as B
from rows import ROWS, SHEETS, K, W
from rows_en import (E, SCREEN_EN, KIND_EN, SHEET_EN, SHEET_FIELD_EN, SOURCE_EN, STATE_EN, VIS_EN, SHEET_REASON_EN, FILE_EN)

OUT = B.OUT   # same file: build.py writes the Japanese sheets, this adds the English ones
FONT, BORDER, WRAP, style_header = B.FONT, B.BORDER, B.WRAP, B.style_header
CAT = {k: (v[1], v[3]) for k, v in B.CAT.items()}
DESC = {
 "A": "Same values and calculation as a sheet in the department workbook. The numbers are not pasted from the workbook: they are fetched automatically every day from the GA4 / Search Console APIs.",
 "B": "Values written in the department workbook (targets, keywords, fixed-point ranks etc.), loaded into the database and shown as they are.",
 "C": "A definition in the department workbook (channel definitions, aggregation definitions, AI classification etc.) used as-is as a rule.",
 "D": "Not in the department workbook. Built by us on the department's request: meetings, the requirements QA answers, and the SEO lead's judgement criteria.",
 "E": "Neither in the department workbook nor requested by the department. A display, calculation or feature we added.",
}


def sheet_field(s, f=K):
    if f not in (K, W):
        return s
    if s in SHEET_FIELD_EN:
        return SHEET_FIELD_EN[s]
    if s == "—":
        return "—"
    parts = s.split("・")
    missing = [p for p in parts if p not in SHEET_EN]
    if missing:
        sys.exit(f"no English gloss for sheet(s) {missing} in '{s}'")
    return " · ".join(f"{p} {SHEET_EN[p]}" if SHEET_EN[p] != p else p for p in parts)


# ───────── the English text must line up with rows.py ─────────
problems = []
if len(E) != len(ROWS):
    problems.append(f"rows_en has {len(E)} rows, rows.py has {len(ROWS)}")
for i, (r, e) in enumerate(zip(ROWS, E), 1):
    if len(e) != 5 or not all(e[:4]):
        problems.append(f"row {i}: incomplete English entry")
    if (r[10] == "") != (e[4] == ""):
        problems.append(f"row {i}: note present in one language only")
    if (r[7] == "—") != (e[2] == "—"):
        problems.append(f"row {i}: columns '—' in one language only")
    if r[4] in "DE" and not any(w in e[3].lower() for w in ("not in the workbook", "ours", "by us", "our ")):
        problems.append(f"row {i}: category {r[4]} but the English relation does not say it is not in the workbook / ours")
for name, table, keys in (("screen", SCREEN_EN, {r[0] for r in ROWS}), ("kind", KIND_EN, {r[3] for r in ROWS}),
                          ("source", SOURCE_EN, {r[9] for r in ROWS}), ("state", STATE_EN, {s[3] for s in SHEETS}),
                          ("sheet", SHEET_EN, {s[1] for s in SHEETS})):
    if keys - set(table):
        problems.append(f"no English {name} for {sorted(keys - set(table))}")
no_reason = [s[1] for s in SHEETS if s[4] and s[1] not in SHEET_REASON_EN]
if no_reason:
    problems.append(f"no English reason for sheets {no_reason}")
for r in ROWS:
    sheet_field(r[6], r[5])
if problems:
    sys.exit("English text does not line up:\n  " + "\n  ".join(problems))

# English wording of build.py's six rechecks (same results, same order)
EN_CHECKS = [
 ("Every sheet of both department workbooks is listed in 'Sheet usage'",
  f"{K}: {len(B.actual[K])} sheets, {W}: {len(B.actual[W])} sheets. Not listed {len(B.missing)}, listed but not in the file {len(B.extra)}, wrong visible/hidden {len(B.state_bad)}"),
 ("Every sheet name a row cites exists in the workbook", f"Errors: {len(B.cite_bad)}"),
 ("Every 'used' sheet is cited by a screen row, and every unused sheet has a reason",
  f"Used sheets nobody cites: {len(B.unused_cited)}; unused sheets without a reason: {len(B.no_reason)}"),
 ("Every row has a category and an explanation, and the category agrees with the source", f"Problems: {len(B.bad_rows)}"),
 (f"Each of the {len(B.ANCHORS)} headings, charts and card groups found in the page code has a matching row", f"Problems: {len(B.anchor_bad)}"),
 (f"All {len(set(B.h2s))} distinct headings (<h2>) in the page code are covered", f"Missing: {len(B.h2_bad)}"),
]
assert len(EN_CHECKS) == len(B.checks)
checks = [(en[0], en[1], ja[2]) for en, ja in zip(EN_CHECKS, B.checks)]
print("English text lines up with all", len(ROWS), "rows and", len(SHEETS), "sheets")

S1, S2, S3, S4, S5 = "Legend", "Elements by screen", "Sheet usage", "Not in the workbook", "Verification log"
wb = openpyxl.load_workbook(OUT)   # the Japanese sheets build.py just wrote
JA_SHEETS = wb.sheetnames[:]

# 1. Legend
ws = wb.create_sheet(S1)
ws["A1"] = "Mail-order (通販) dashboard: screens and data sources"; ws["A1"].font = Font(name=FONT, bold=True, size=14)
ws["A2"] = (f"Which department workbook, and which sheet in it, each screen, chart and table of the SEO dashboard is based on. "
            f"Items not in the workbooks are split into those requested by the department (D) and those added by us (E). As of {B.TODAY}.")
ws["A3"] = (f"Department workbooks covered: {K} (SEO KPI) and {W} (focus keyword ranks); both were originally Google Sheets. "
            "The department's other workbooks (e.g. campaign page data) are not used by this dashboard. "
            "Sheet names are kept in Japanese as they appear in the workbooks, with an English gloss.")
for c in ("A2", "A3"):
    ws[c].alignment = WRAP; ws[c].font = Font(name=FONT, size=10)
ws.merge_cells("A2:F2"); ws.merge_cells("A3:F3"); ws.row_dimensions[2].height = 45; ws.row_dimensions[3].height = 55
for j, h in enumerate(["Category", "Meaning", "Japanese label", "Description", "Rows"], 1): ws.cell(5, j, h)
style_header(ws, 5, 5)
for k, (en, color) in CAT.items():
    r = ws.max_row + 1
    ws.cell(r, 1, k); ws.cell(r, 2, en); ws.cell(r, 3, B.CAT[k][0]); ws.cell(r, 4, DESC[k])
    ws.cell(r, 5, f"=COUNTIF('{S2}'!F:F,\"{k}\")")
    for c in range(1, 6):
        ws.cell(r, c).fill = PatternFill("solid", fgColor=color); ws.cell(r, c).border = BORDER
        ws.cell(r, c).alignment = WRAP; ws.cell(r, c).font = Font(name=FONT, size=10, bold=(c == 1))
r = ws.max_row + 1
ws.cell(r, 4, "Total"); ws.cell(r, 5, f"=SUM(E6:E{r-1})")
for c in (4, 5): ws.cell(r, c).font = Font(name=FONT, bold=True, size=10)

r += 2
ws.cell(r, 1, "Rows per screen").font = Font(name=FONT, bold=True, size=11)
r += 1; hdr = r
heads = ["Screen"] + list(CAT) + ["Total", "Not in the workbook (D+E)"]
for j, h in enumerate(heads, 1): ws.cell(r, j, h)
style_header(ws, r, len(heads))
for s in dict.fromkeys(x[0] for x in ROWS):
    r += 1
    ws.cell(r, 1, SCREEN_EN[s])
    for j, k in enumerate(CAT, 2):
        ws.cell(r, j, f"=COUNTIFS('{S2}'!B:B,$A{r},'{S2}'!F:F,\"{k}\")")
    ws.cell(r, 7, f"=SUM(B{r}:F{r})"); ws.cell(r, 8, f"=E{r}+F{r}")
    for c in range(1, 9): ws.cell(r, c).border = BORDER; ws.cell(r, c).font = Font(name=FONT, size=10)
r += 1
ws.cell(r, 1, "Total")
for c in range(2, 9):
    col = get_column_letter(c); ws.cell(r, c, f"=SUM({col}{hdr+1}:{col}{r-1})")
for c in range(1, 9): ws.cell(r, c).font = Font(name=FONT, bold=True, size=10); ws.cell(r, c).border = BORDER

r += 2
ws.cell(r, 1, "How to read this workbook").font = Font(name=FONT, bold=True, size=11)
notes = [
 f"'{S2}': every element on the screens (charts, tables, cards, text, controls), one per row. Columns/ranges use the workbook's column letters.",
 f"'{S3}': every sheet of both workbooks (hidden ones included) and the numbers of the rows that use it. Unused sheets carry a reason.",
 f"'{S4}': only the category D and E rows.",
 f"'{S5}': the cross-checks run after this list was made, to confirm nothing is missing.",
 "Category A figures are not values pasted into the workbook: the same GA4 / Search Console data is fetched daily via the APIs and the same calculation applied. If the department stops pasting into the workbook, only the dashboard keeps updating from that day on.",
 "The first five sheets of this file are the Japanese version (凡例, 画面別の出典, シート別の利用状況, Excelにない項目, 確認の記録); these five are the English version. Row numbers (No) are the same in both.",
]
for n_ in notes:
    r += 1; ws.cell(r, 1, "• " + n_).alignment = WRAP; ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
    ws.cell(r, 1).font = Font(name=FONT, size=10); ws.row_dimensions[r].height = 30
for col, w in zip("ABCDEFGH", (22, 30, 30, 70, 8, 10, 8, 20)):
    ws.column_dimensions[col].width = w

# 2. Elements by screen
ws = wb.create_sheet(S2)
cols = ["No", "Screen", "Section / tab", "Element", "Type", "Category", "Category meaning", "Department workbook",
        "Sheet", "Columns / range", "Relation to the workbook (same / different)", "Data source", "Note"]
widths = [5, 14, 28, 46, 9, 8, 24, 24, 28, 34, 58, 26, 28]
ws.append(cols); style_header(ws, 1, len(cols))
for i, (r_, e) in enumerate(zip(ROWS, E), 1):
    scr, sec, el, kind, cat, f, sh, cl, rel, src, note = r_
    ws.append([i, SCREEN_EN[scr], e[0], e[1], KIND_EN[kind], cat, CAT[cat][0], FILE_EN.get(f, f), sheet_field(sh, f), e[2], e[3], SOURCE_EN[src], e[4]])
    row = ws.max_row
    for c in range(1, len(cols) + 1):
        cell = ws.cell(row, c); cell.alignment = WRAP; cell.border = BORDER; cell.font = Font(name=FONT, size=9)
    for c in (6, 7):
        ws.cell(row, c).fill = PatternFill("solid", fgColor=CAT[cat][1])
    ws.cell(row, 6).font = Font(name=FONT, size=10, bold=True); ws.cell(row, 6).alignment = Alignment(horizontal="center", vertical="top")
for j, w in enumerate(widths, 1): ws.column_dimensions[get_column_letter(j)].width = w
ws.freeze_panes = "E2"; ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{ws.max_row}"
ws.row_dimensions[1].height = 30

# 3. Sheet usage
ws = wb.create_sheet(S3)
cols3 = ["Department workbook", "Sheet", "Sheet (English)", "Visible / hidden", "Use in the dashboard",
         f"Related rows (No in '{S2}')", "Screens using it", "How it is used / why it is not used"]
ws.append(cols3); style_header(ws, 1, len(cols3))
order = {f: [n for n, _ in B.actual[f]] for f in B.actual}
for f, s, vis, st, why in sorted(SHEETS, key=lambda x: ((0 if x[0] == K else 1), order[x[0]].index(x[1]))):
    nos = B.refs.get((f, s), [])
    scrs = ", ".join(dict.fromkeys(SCREEN_EN[ROWS[n - 1][0]] for n in nos))
    if why is None:
        cats = Counter(ROWS[n - 1][4] for n in nos)
        why_en = "Used as: " + "; ".join(f"{k} {CAT[k][0]} ({v} rows)" for k, v in sorted(cats.items()))
    else:
        why_en = SHEET_REASON_EN[s]
    ws.append([f, s, SHEET_EN[s], VIS_EN[vis], STATE_EN[st], ", ".join(map(str, nos)) or "—", scrs or "—", why_en])
    row = ws.max_row
    fill = "E2EFDA" if st == "使用" else ("FFF2CC" if "作業中" in st or "後の段階" in st else "EDEDED")
    for c in range(1, len(cols3) + 1):
        cell = ws.cell(row, c); cell.alignment = WRAP; cell.border = BORDER; cell.font = Font(name=FONT, size=9)
    ws.cell(row, 5).fill = PatternFill("solid", fgColor=fill)
for j, w in enumerate([24, 22, 24, 10, 18, 30, 30, 70], 1): ws.column_dimensions[get_column_letter(j)].width = w
ws.freeze_panes = "D2"; ws.auto_filter.ref = f"A1:H{ws.max_row}"
r = ws.max_row + 2
used = sum(1 for x in SHEETS if x[3] == "使用")
ws.cell(r, 1, f"All {len(SHEETS)} sheets: used {used}, not used (including in progress / later phase) {len(SHEETS) - used}").font = Font(name=FONT, bold=True, size=10)

# 4. Not in the workbook
ws = wb.create_sheet(S4)
cols4 = ["No", "Screen", "Section / tab", "Element", "Category", "Why it is there (who asked / why we added it)", "Data source"]
ws.append(cols4); style_header(ws, 1, len(cols4))
for i, (r_, e) in enumerate(zip(ROWS, E), 1):
    if r_[4] in "DE":
        ws.append([i, SCREEN_EN[r_[0]], e[0], e[1], f"{r_[4]}: {CAT[r_[4]][0]}", e[3] + (("  " + e[4]) if e[4] else ""), SOURCE_EN[r_[9]]])
        row = ws.max_row
        for c in range(1, len(cols4) + 1):
            cell = ws.cell(row, c); cell.alignment = WRAP; cell.border = BORDER; cell.font = Font(name=FONT, size=9)
        ws.cell(row, 5).fill = PatternFill("solid", fgColor=CAT[r_[4]][1])
for j, w in enumerate([5, 14, 30, 48, 28, 66, 26], 1): ws.column_dimensions[get_column_letter(j)].width = w
ws.freeze_panes = "D2"; ws.auto_filter.ref = f"A1:G{ws.max_row}"

# 5. Verification log
ws = wb.create_sheet(S5)
ws.append(["What was checked", "Result", "Verdict"]); style_header(ws, 1, 3)
extra = [
 ("Do the daily targets match the 目標 (Targets) sheet of the department workbook?",
  "All 17,520 cells for 44期 (2026-08 to 2027-07: 6 categories × 4 channels × sessions/CV × 365 days) compared; 0 differences (2026-12-03).", True),
 ("How the screen elements were listed",
  "The page code (index.html) for the 6 screens plus the cause summary panel was gone through heading by heading, chart, table, card and button; one element per row.", True),
 ("How the sources were traced",
  "For each element: the API that returns its values → the database function / table → the fetch or load step (GA4 / Search Console API, workbook load). The load log in the database (which sheet of which file was read) was also checked.", True),
 ("Evidence for department requests (category D)",
  "SEO_KPI_Automation_Requirements_EN.docx (requirements, records the requests made in meetings), 通販ダッシュボード_要件確認QA.xlsx (requirements QA), the SEO lead's judgement criteria (September 2026).", True),
 ("English sheets line up with the Japanese sheets",
  f"Same {len(ROWS)} rows in the same order and numbering, same {len(SHEETS)} sheets; every screen, type, sheet and source has an English label; every D/E row says why it is not in the workbook.", True),
]
for a, b_, ok_ in checks + extra:
    ws.append([a, b_, "OK" if ok_ else "Check"])
    row = ws.max_row
    for c in range(1, 4):
        cell = ws.cell(row, c); cell.alignment = WRAP; cell.border = BORDER; cell.font = Font(name=FONT, size=10)
    ws.cell(row, 3).fill = PatternFill("solid", fgColor="E2EFDA" if ok_ else "FCE4D6")
for j, w in enumerate([52, 90, 8], 1): ws.column_dimensions[get_column_letter(j)].width = w

for s in wb.worksheets:
    s.sheet_view.zoomScale = 90
    s.sheet_properties.tabColor = "1F3864" if s.title in JA_SHEETS else "C55A11"   # blue = 日本語, orange = English
wb.save(OUT)
print("written:", OUT, "| rows:", len(ROWS), "| by category:", dict(sorted(Counter(r[4] for r in ROWS).items())))
