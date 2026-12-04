"""
AI chat for the dashboard ("Ask about the dashboard").

Same approach as the SalesPage "Ask about the results" chat (LOGOS-ec-seo-salespage/domains/salespage/app/llm.ts):
the data decides, the model only writes. Here the model does not get a fixed bundle of results; it gets a list of
read-only lookups (the same app.* functions the dashboard screens use, through api.py) and asks only for what the
question needs. Every number in the answer is then looked up in what was fetched; a number that is not there is
returned as "unverified" and shown under the answer.

Settings (.env, never sent to the page):
  AI_BASE_URL   an OpenAI-compatible endpoint, e.g. https://api.openai.com/v1
  AI_API_KEY    the key (OPENAI_API_KEY is accepted too)
  AI_MODEL      default gpt-5.5
  AI_API        responses (OpenAI Responses API; default for api.openai.com) or chat (/chat/completions; other gateways)
  AI_REASONING  reasoning effort for the Responses API: none, low (default), medium, high
Behind the company proxy: set HTTPS_PROXY before starting the app (urllib uses it).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable

import auth

BASE = (os.environ.get("AI_BASE_URL") or os.environ.get("OPENAI_BASE_URL") or "").rstrip("/")
KEY = os.environ.get("AI_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
MODEL = os.environ.get("AI_MODEL") or "gpt-5.5"
API = os.environ.get("AI_API") or ("responses" if "api.openai.com" in BASE else "chat")
REASONING = os.environ.get("AI_REASONING") or "low"
PROMPT_VERSION = "dash-chat-2"
MAX_ROUNDS = 8            # look-up rounds per question (the chart takes one)
MAX_RESULT_CHARS = 14000  # one look-up's JSON as sent to the model
HISTORY_TURNS = 6         # earlier messages of the conversation sent with a new question
TIMEOUT = 120
MAX_CHARTS = 2            # charts per answer
MAX_POINTS = 60           # x labels per chart
MAX_SERIES = 4


def configured() -> bool:
    return bool(BASE and KEY)


def info() -> dict:
    return {"configured": configured(), "model": MODEL if configured() else None, "api": API if configured() else None, "promptVersion": PROMPT_VERSION}


# ───────────────────────── the look-ups the model may use ─────────────────────────
_D = {"type": "string", "description": "YYYY-MM-DD"}
_WEEK = {"type": "string", "description": "Monday of the week, YYYY-MM-DD (weeks run Monday–Sunday)"}
_CMP = {"type": "string", "enum": ["prev", "ly"], "description": "prev = previous week, ly = same week last year (364 days earlier)"}


def _tool(name: str, desc: str, props: dict | None = None, required: list[str] | None = None) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props or {}, "required": required or [], "additionalProperties": False}}}


TOOLS = [
    _tool("dashboard_overview", "Data freshness (last loaded date per source: GA4, Search Console, targets, URL inspection), the date range each source covers, the default periods each screen opens on, and the rule settings/thresholds. Call this first when you need to know which dates exist."),
    _tool("traffic_by_channel", "GA4 sessions, CV (purchases) and CVR per channel class (ALL, Organic, Direct, Paid, Other) for one day, week or month, with target, achievement (ach_*), judgement mark (〇 ≥100%, △ 90–99%, × <90%, ⚠ on hold), last year (ly_*, yoy_*), previous period (prev_*, wow_*) and share. Screen A.",
          {"grain": {"type": "string", "enum": ["day", "week", "month"]}, "start": {"type": "string", "description": "day: the date; week: its Monday; month: its 1st (YYYY-MM-DD)"}}, ["grain", "start"]),
    _tool("traffic_by_channel_range", "Same as traffic_by_channel for any date range (max 2 years): sessions, CV, CVR, targets, last year (364 days earlier) and the previous range of the same length.",
          {"from": _D, "to": _D}, ["from", "to"]),
    _tool("daily_sessions", "Daily GA4 sessions and CV of one channel with the daily target and last year, for a date range (max 120 days). Use for trends within a period.",
          {"from": _D, "to": _D, "channel": {"type": "string", "enum": ["ALL", "Organic", "Direct", "Paid", "Other"]}}, ["from", "to", "channel"]),
    _tool("month_forecast", "Month-end forecast per channel as of a date: month target, target to date, actual to date, forecast (landing), forecast ÷ target with mark, days left, extra sessions per day needed.",
          {"asof": _D}, ["asof"]),
    _tool("fiscal_year_progress", "Fiscal year 44期 (from 2026-08-01) progress as of a date: year-to-date actual vs target per channel and metric, half-year and full-year targets.",
          {"asof": _D}, ["asof"]),
    _tool("weekly_rule_checks", "The SEO team's weekly judgement rules ① ② for a week: thresholds, values, whether they fired, the finding and the comment, and each channel's change.",
          {"week": _WEEK}, ["week"]),
    _tool("search_totals", "Google Search Console totals for a week (all queries): clicks, impressions, CTR, average position, days of data — for the week ('current') and the comparison week ('compare'). Screen B.",
          {"week": _WEEK, "compare": _CMP}, ["week", "compare"]),
    _tool("brand_vs_nonbrand", "Search Console clicks, impressions and position for brand vs non-brand queries in a week and the comparison week, plus clicks Google does not attribute to a query.",
          {"week": _WEEK, "compare": _CMP}, ["week", "compare"]),
    _tool("pages_click_change", "Landing pages (Search Console) ordered by the largest click loss vs the comparison week: clicks, impressions, position both weeks, GA4 organic sessions, page status (moved / indexed / errors), possible new URL. limit ≤ 50.",
          {"week": _WEEK, "compare": _CMP, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}, ["week", "compare"]),
    _tool("page_queries", "Search queries of ONE page (full URL as returned by pages_click_change) in a week vs the comparison week: clicks and position. limit ≤ 30.",
          {"page": {"type": "string"}, "week": _WEEK, "compare": _CMP, "limit": {"type": "integer", "minimum": 1, "maximum": 30}}, ["page", "week", "compare"]),
    _tool("monthly_search_trend", "Search Console by month for all months available (about 16): clicks, impressions, CTR, position, brand and non-brand split, last-year clicks. '*' months are partial (days < days_in_month)."),
    _tool("events", "Registered events (Google updates, site changes, sales) between two dates.", {"from": _D, "to": _D}, ["from", "to"]),
    _tool("target_keywords", "The target keywords (team PC: 9 words, DIY: 30 words) for a week or month: average Search Console position, previous period, change, movement (up/down/flat), clicks, impressions, CTR, rank-tool positions, target rank and status.",
          {"grain": {"type": "string", "enum": ["week", "month"]}, "start": {"type": "string", "description": "week: Monday; month: 1st"},
           "team": {"type": "string", "enum": ["PC", "DIY"]}}, ["grain", "start"]),
    _tool("keyword_trend", "Position history of one target keyword (keyword_id from target_keywords) by week or month between two dates.",
          {"keyword_id": {"type": "integer"}, "grain": {"type": "string", "enum": ["week", "month"]}, "from": _D, "to": _D}, ["keyword_id", "grain", "from", "to"]),
    _tool("keyword_movers", "How many target keywords went up / down / stayed flat per team in a week.", {"week": _WEEK}, ["week"]),
    _tool("calculate", "Exact arithmetic on numbers you already looked up. Use it for any number you would otherwise work out yourself (difference, % change, ratio, sum, average). Returns the result rounded to 4 decimals.",
          {"op": {"type": "string", "enum": ["pct_change", "difference", "ratio", "sum", "average"]},
           "values": {"type": "array", "items": {"type": "number"}, "description": "pct_change/difference/ratio: [new, old]; sum/average: any list"}}, ["op", "values"]),
    _tool("show_chart", "Show a chart under the answer. Every value must be copied exactly from a look-up or calculate result (ratios as the fraction, e.g. 1.0876, with unit 'percent'); a value not found in the data is refused. "
          "kind 'line' for a trend over days/weeks/months (labels YYYY-MM-DD or YYYY-MM), 'bar' to compare channels, pages, keywords or periods. "
          f"At most {MAX_SERIES} series and {MAX_POINTS} labels; use null for a missing value.",
          {"kind": {"type": "string", "enum": ["line", "bar"]},
           "title": {"type": "string", "description": "short title in the answer's language, naming the period"},
           "unit": {"type": "string", "enum": ["number", "percent", "position"], "description": "position = search rank (1 is best; the axis is drawn upside down)"},
           "labels": {"type": "array", "items": {"type": "string"}, "description": "x axis (line) or bar names (bar); page paths, not full URLs"},
           "series": {"type": "array", "items": {"type": "object", "properties": {
               "name": {"type": "string"}, "values": {"type": "array", "items": {"type": ["number", "null"]}, "description": "one per label"}},
               "required": ["name", "values"], "additionalProperties": False}}},
          ["kind", "title", "unit", "labels", "series"]),
]
TOOL_NAMES = {t["function"]["name"] for t in TOOLS}


def _calc(args: dict) -> dict:
    op, v = args.get("op"), [float(x) for x in args.get("values", [])]
    if op in ("pct_change", "difference", "ratio") and len(v) != 2:
        return {"error": f"{op} needs exactly [new, old]"}
    if not v:
        return {"error": "no values"}
    if op == "pct_change":
        return {"error": "old value is 0"} if v[1] == 0 else {"pct_change": round((v[0] - v[1]) / v[1] * 100, 4)}
    if op == "difference":
        return {"difference": round(v[0] - v[1], 4)}
    if op == "ratio":
        return {"error": "divisor is 0"} if v[1] == 0 else {"ratio": round(v[0] / v[1], 4)}
    if op == "sum":
        return {"sum": round(sum(v), 4)}
    if op == "average":
        return {"average": round(sum(v) / len(v), 4)}
    return {"error": f"unknown op {op}"}


def run_tool(name: str, args: dict, impl: dict[str, Callable[..., Any]]) -> Any:
    """One look-up. impl maps the tool name to the dashboard API function (given by api.py)."""
    if name == "calculate":
        return _calc(args)
    if name not in impl:
        return {"error": f"unknown look-up {name}"}
    try:
        return impl[name](**args)
    except Exception as e:  # bad dates etc. go back to the model as an error it can correct
        detail = getattr(e, "detail", None) or str(e) or e.__class__.__name__
        return {"error": str(detail)[:300]}


# ───────────────────────── instructions ─────────────────────────
_CORE = """You answer questions about the 通販 SEO dashboard of Third Wave (Dospara, an e-commerce PC retailer) for its business users.
The dashboard has four screens:
- Top: this week's key points, sessions/CV vs target, target-keyword movement, month-end forecast.
- A. Traffic summary: GA4 sessions and CV (purchases) per channel class vs target, last year and previous period; daily trend; month-end forecast; fiscal-year (44期) progress; the SEO team's weekly rules.
- B. Cause analysis (organic search): Google Search Console clicks, impressions, CTR, position; brand vs non-brand; landing pages that lost clicks with their page status; queries per page; monthly trend.
- C. Keywords: average Search Console position of the target keywords (PC 9 words, DIY 30 words), movement, rank-tool positions, target ranks.
Channel classes are ALL (total), Organic, Direct, Paid (ads) and Other (everything else, e.g. referral, email, social — not split further).
Marks: 〇 ≥ 100 % of target, △ 90–99 %, × < 90 %, ⚠ = no judgement (target definition being confirmed). Weeks run Monday–Sunday.
Search Console data arrives 2–3 days late and covers about 16 months; GA4 targets exist only for 44期 (from 2026-08-01).
NOT in the data: number of users (only sessions), referral as its own channel, revenue, site-wide query lists (queries exist only per page), keywords other than the target keywords. Say so when asked.

How to answer:
1. Use the look-up functions to fetch only what the question needs. Never answer a data question from memory.
2. Use ONLY numbers returned by the look-ups or by "calculate". For any new number (difference, % change, total, average) call "calculate"; do not do arithmetic yourself.
   Ratios such as ach_sessions, yoy_sessions, ctr, share are fractions: 1.0876 = 108.8 %. wow_* and pct values are changes (0.032 = +3.2 %).
3. Scope: unless the user names a period, use the period and filters of the screen they are looking at ("current view" below). Always state the period (and comparison) the answer covers. Never mix periods without saying so.
4. If the data does not contain the answer, say so plainly and say what data would be needed. If data is incomplete (partial week/month, missing days), say so. Never guess, never invent a cause: name causes only as possibilities to check, unless the data shows them (e.g. a page marked as moved).
5. Charts: whenever the answer compares two or more values (channels, periods, pages, keywords) or describes a trend, call "show_chart" after the look-ups (one chart, two at most), with values copied exactly from the data. Line for a trend over time, bar for a comparison. Do not describe the chart in the text, and do not list in bullets every value the chart already shows: keep the key numbers.
6. Format: first a direct 1–2 sentence answer with the key numbers, then "- " bullet points with the supporting figures (period, channel/page/keyword, values, change), then, where useful, 1–3 concrete next steps under "What to check next". **Bold** only key numbers. No tables. At most about 250 words.
7. Page names: use the path (e.g. /5info/cts_lp_intel_cpu.html). Keep Japanese names (keywords, labels) as they are."""

_LANG = {
    "en": "Write the answer in English.",
    "ja": "回答は日本語で書くこと（自然なビジネス日本語。数値の書式は 108.8%、11/23 など）。見出しは「次に確認すること」などの日本語にすること。",
}


def system_prompt(lang: str, context: dict, today: dt.date) -> str:
    return f"""{_CORE}

Today is {today.isoformat()}.
Current view (what the user is looking at; use it as the default scope): {json.dumps(context, ensure_ascii=False)}
{_LANG.get(lang, _LANG['en'])}"""


# ───────────────────────── model call ─────────────────────────
class ChatError(Exception):
    pass


def _post(messages: list[dict]) -> dict:
    return _send("/chat/completions", {"model": MODEL, "messages": messages, "tools": TOOLS, "tool_choice": "auto"})


def _send(path: str, payload: dict) -> dict:
    body = json.dumps(payload).encode()
    req = urllib.request.Request(f"{BASE}{path}", data=body, method="POST",
                                 headers={"content-type": "application/json", "authorization": f"Bearer {KEY}"})
    host = re.sub(r"^https?://", "", BASE).split("/")[0]
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        if e.code >= 500:
            raise ChatError(f"the AI service ({host}) has a problem on its side (HTTP {e.code}); try again later")
        raise ChatError(f"the AI service answered HTTP {e.code}{': ' + msg[:200] if msg else ''}")
    except TimeoutError:
        raise ChatError(f"the AI service ({host}) did not answer within {TIMEOUT} s; try again later")
    except urllib.error.URLError as e:
        raise ChatError(f"the AI service ({host}) cannot be reached ({e.reason})")


def _compact(result: Any) -> str:
    s = json.dumps(result, ensure_ascii=False, default=str)
    if len(s) <= MAX_RESULT_CHARS:
        return s
    if isinstance(result, list):   # keep whole rows, say how many were cut
        keep = []
        for row in result:
            keep.append(row)
            if len(json.dumps(keep, ensure_ascii=False, default=str)) > MAX_RESULT_CHARS:
                keep.pop()
                break
        return json.dumps({"rows": keep, "note": f"showing {len(keep)} of {len(result)} rows"}, ensure_ascii=False, default=str)
    return s[:MAX_RESULT_CHARS]


def make_chart(args: dict, facts: list) -> dict:
    """Check a chart the model asks for: shape, sizes, and that every value is in the looked-up data.
    Returns {"chart": {...}} or {"error": ...} (sent back to the model so it can correct it)."""
    kind, unit = args.get("kind"), args.get("unit")
    labels, series = args.get("labels") or [], args.get("series") or []
    if kind not in ("line", "bar") or unit not in ("number", "percent", "position"):
        return {"error": "kind must be line or bar; unit number, percent or position"}
    if not labels or not series:
        return {"error": "labels and series are required"}
    if len(labels) > MAX_POINTS or len(series) > MAX_SERIES:
        return {"error": f"at most {MAX_POINTS} labels and {MAX_SERIES} series"}
    known, bad, out = _known(facts), [], []
    for s in series:
        vals = s.get("values") or []
        if len(vals) != len(labels):
            return {"error": f"series '{s.get('name')}' has {len(vals)} values for {len(labels)} labels"}
        clean = []
        for v in vals:
            if v is None:
                clean.append(None)
                continue
            try:
                f = float(v)
            except (TypeError, ValueError):
                return {"error": f"not a number: {v!r}"}
            if repr(float(round(f, 4))) not in known and repr(float(round(abs(f), 4))) not in known:
                bad.append(v)
            clean.append(f)
        out.append({"name": str(s.get("name") or "")[:60], "values": clean})
    if bad:
        return {"error": f"these values are not in the looked-up data: {bad[:10]}. Copy values exactly from the look-ups (or calculate) and try again."}
    if all(v is None for s in out for v in s["values"]):
        return {"error": "no values"}
    return {"chart": {"kind": kind, "unit": unit, "title": str(args.get("title") or "")[:120],
                      "labels": [str(x)[:120] for x in labels], "series": out}}


def _look_up(c_name: str, c_args: str, impl: dict, used: list, facts: list, charts: list | None = None) -> str:
    try:
        args = json.loads(c_args or "{}")
    except json.JSONDecodeError:
        args = {}
    if c_name == "show_chart":   # not a look-up: checked against what was fetched, kept for the page
        if charts is None:
            return json.dumps({"error": "charts are not available here"})
        if len(charts) >= MAX_CHARTS:
            return json.dumps({"error": f"at most {MAX_CHARTS} charts per answer"})
        res = make_chart(args, facts)
        if "chart" in res:
            charts.append(res["chart"])
            return json.dumps({"ok": True, "shown": len(charts)})
        return json.dumps(res, ensure_ascii=False, default=str)
    result = run_tool(c_name, args, impl) if c_name in TOOL_NAMES else {"error": f"unknown look-up {c_name}"}
    used.append({"tool": c_name, "args": args, "rows": len(result) if isinstance(result, list) else None,
                 "error": result.get("error") if isinstance(result, dict) else None})
    facts.append(result)
    return _compact(result)


RESP_TOOLS = [{"type": "function", **t["function"]} for t in TOOLS]


def _answer_responses(question: str, lang: str, context: dict, history: list[dict], impl: dict) -> dict:
    """OpenAI Responses API: function tools with reasoning. store=false, so nothing is kept at OpenAI; the encrypted
    reasoning items are passed back within the question instead."""
    items: list[dict] = [{"role": m["role"], "content": m["content"]} for m in history[-HISTORY_TURNS:]]
    items.append({"role": "user", "content": question})
    used, facts, charts = [], [], []
    for _ in range(MAX_ROUNDS):
        payload = {"model": MODEL, "instructions": system_prompt(lang, context, dt.date.today()), "input": items,
                   "tools": RESP_TOOLS, "store": False, "include": ["reasoning.encrypted_content"]}
        if REASONING != "default":
            payload["reasoning"] = {"effort": REASONING}
        out = _send("/responses", payload)
        output = out.get("output") or []
        calls = [o for o in output if o.get("type") == "function_call"]
        if not calls:
            text = "".join(c.get("text", "") for o in output if o.get("type") == "message"
                           for c in (o.get("content") or []) if c.get("type") == "output_text").strip()
            if not text:
                raise ChatError("the AI service returned no text")
            return {"answer": text, "used": used, "unverified": unverified_numbers(text, facts), "charts": charts}
        items.extend(output)   # reasoning + function calls, as returned
        for c in calls:
            items.append({"type": "function_call_output", "call_id": c.get("call_id", ""),
                          "output": _look_up(c.get("name", ""), c.get("arguments"), impl, used, facts, charts)})
    raise ChatError("the question needed too many look-ups; try asking about one period or topic at a time")


def answer(question: str, lang: str, context: dict, history: list[dict], impl: dict) -> dict:
    """Ask the model; it looks up data with the tools. Returns {answer, used, unverified}."""
    if not configured():
        raise ChatError("not_configured")
    if API == "responses":
        return _answer_responses(question, lang, context, history, impl)
    messages: list[dict] = [{"role": "system", "content": system_prompt(lang, context, dt.date.today())}]
    for m in history[-HISTORY_TURNS:]:
        messages.append({"role": m["role"], "content": m["content"]})
    messages.append({"role": "user", "content": question})
    used, facts, charts = [], [], []
    for _ in range(MAX_ROUNDS):
        out = _post(messages)
        msg = (out.get("choices") or [{}])[0].get("message") or {}
        calls = msg.get("tool_calls") or []
        if not calls:
            text = (msg.get("content") or "").strip()
            if not text:
                raise ChatError("the AI service returned no text")
            return {"answer": text, "used": used, "unverified": unverified_numbers(text, facts), "charts": charts}
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for c in calls:
            fn = (c.get("function") or {})
            messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                             "content": _look_up(fn.get("name", ""), fn.get("arguments"), impl, used, facts, charts)})
    raise ChatError("the question needed too many look-ups; try asking about one period or topic at a time")


# ───────────────────────── number check (as in the SalesPage chat) ─────────────────────────
def _known(facts: Any) -> set[str]:
    """Every number in the looked-up data, also rounded, as % of a fraction and with the sign dropped."""
    known: set[str] = set()

    def add(x: float):
        vals = [x, abs(x), x * 100, abs(x) * 100]
        if 0 < abs(x) < 3:   # a ratio such as yoy 0.787 also reads as "21.3 % below"; ach 1.088 as "8.8 % above"
            vals += [abs(1 - x) * 100]
        for v in vals:
            known.add(repr(float(round(v, 4))))
            for d in (0, 1, 2):
                known.add(repr(float(round(v, d))))

    for m in re.finditer(r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?", json.dumps(facts, ensure_ascii=False, default=str)):
        try:
            add(float(m.group()))
        except ValueError:
            pass
    return known


def unverified_numbers(text: str, facts: Any) -> list[str]:
    """Numbers in the answer that are not in the looked-up data (as written, rounded, as % of a fraction, or with
    the sign dropped). Small whole numbers (counts, list items, days) are not checked."""
    known = _known(facts)
    out: list[str] = []
    for m in re.finditer(r"(?<![\w.\/-])[-−+]?\d[\d,]*(?:\.\d+)?(?![\d\/])", text):
        raw = m.group()
        try:
            v = float(raw.replace(",", "").replace("+", "").replace("−", "-"))
        except ValueError:
            continue
        if v.is_integer() and (abs(v) <= 31 or 1990 <= v <= 2100):   # small counts, days, years
            continue
        v = round(v, 4)
        if repr(float(v)) not in known and repr(float(abs(v))) not in known and raw not in out:
            out.append(raw)
    return out


# ───────────────────────── history (chat.message, per login) ─────────────────────────
def new_chat_id() -> str:
    return str(uuid.uuid4())


def save(user: str, chat_id: str, role: str, content: str, meta: dict | None = None) -> None:
    with auth._db() as cur:
        cur.execute("INSERT INTO chat.message (user_email, chat_id, role, content, meta) VALUES (%s, %s, %s, %s, %s)",
                    (user, chat_id, role, content, json.dumps(meta or {}, ensure_ascii=False, default=str)))


def messages_of(user: str, chat_id: str) -> list[dict]:
    with auth._db() as cur:
        cur.execute("SELECT role, content, meta, created_at FROM chat.message WHERE user_email = %s AND chat_id = %s ORDER BY id",
                    (user, chat_id))
        return [{"role": r, "content": c, "meta": m, "at": t.isoformat()} for r, c, m, t in cur.fetchall()]


def conversations(user: str, limit: int = 30) -> list[dict]:
    with auth._db() as cur:
        cur.execute("""SELECT chat_id, (array_agg(content ORDER BY id) FILTER (WHERE role = 'user'))[1], max(created_at), count(*)
                       FROM chat.message WHERE user_email = %s GROUP BY chat_id ORDER BY max(created_at) DESC LIMIT %s""", (user, limit))
        return [{"chat_id": str(i), "title": (q or "")[:80], "updated": t.isoformat(), "messages": n} for i, q, t, n in cur.fetchall()]


def delete(user: str, chat_id: str) -> int:
    with auth._db() as cur:
        cur.execute("DELETE FROM chat.message WHERE user_email = %s AND chat_id = %s", (user, chat_id))
        return cur.rowcount
