"""
通販 SEO dashboard — API for screens トップ / A / B / C.

Reads ONLY the app.* functions of the database, logged in as the read-only user dashboard_reader
(APP_DB_DSN in ../.env). Every figure is calculated in the database; this layer only passes it on.
The one write — saving targets on 目標設定 — goes through dashboard_editor (EDIT_DB_DSN), which may only
call edit.set_targets; that function checks the user's role again and records the change history.

    cd LOGOS_Retail_Department && webapp/run.sh            # http://127.0.0.1:8091

Every page and API call needs a login (personal accounts, see auth.py; manage with webapp/users.py).
"""
from __future__ import annotations

import datetime as dt
import decimal
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

import json
import logging

import psycopg2
import psycopg2.extras
import psycopg2.pool
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

import auth
import chat

log = logging.getLogger("uvicorn.error")

HERE = Path(__file__).resolve().parent
POOL = auth.WaitingPool(1, int(os.environ.get("APP_DB_POOL", "12")), os.environ["APP_DB_DSN"])   # waits, never fails when busy
app = FastAPI(title="通販 SEO dashboard API", docs_url="/api/docs", openapi_url="/api/openapi.json")
# Set COOKIE_SECURE=1 when the dashboard is served over https (the cookie is then never sent over plain http).
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"
# SIGNUP_OPEN=0 closes self-signup (decided 2026-12-02 for the public devtunnel URL): only admins create accounts.
SIGNUP_OPEN = os.environ.get("SIGNUP_OPEN", "1") == "1"


# ───────────────────────── login ─────────────────────────
# Everything needs a login except the login/signup page and the login/signup/logout calls.
OPEN_PATHS = {"/login", "/signup", "/api/login", "/api/signup", "/api/logout", "/api/config"}


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if path not in OPEN_PATHS:
        sess = auth.session_from_token(request.cookies.get(auth.COOKIE))
        if not sess:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "login required"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        request.state.user, request.state.role = sess
    return await call_next(request)


def need(request: Request, perm: str) -> None:
    """403 unless the logged-in user's role has this permission (auth.PERMS)."""
    if perm not in auth.PERMS.get(getattr(request.state, "role", None), set()):
        raise HTTPException(403, "your role may not do this")


@app.middleware("http")
async def json_only_writes(request: Request, call_next):
    """Writes must be JSON (a plain HTML form cannot send it), on top of the SameSite=strict cookie."""
    if request.method == "POST" and request.url.path.startswith("/api/") and request.url.path != "/api/logout" \
            and not request.headers.get("content-type", "").startswith("application/json"):
        return JSONResponse({"detail": "JSON body required"}, status_code=415)
    return await call_next(request)


class LoginBody(BaseModel):
    email: str = ""
    password: str = ""


@app.get("/login")
@app.get("/signup")
def login_page(request: Request):
    """One page with Login / Signup tabs; the path picks the tab."""
    if auth.user_from_token(request.cookies.get(auth.COOKIE)):
        return RedirectResponse("/", status_code=303)
    if request.url.path == "/signup" and not SIGNUP_OPEN:
        return RedirectResponse("/login", status_code=303)
    return FileResponse(HERE / "static" / "login.html", headers={"Cache-Control": "no-store"})


@app.get("/api/config")
def config():
    """What the login page needs to know before anyone is logged in."""
    return {"signup_open": SIGNUP_OPEN}


def _session(resp: JSONResponse, user: str) -> JSONResponse:
    resp.set_cookie(auth.COOKIE, auth.make_token(user), max_age=int(auth.SESSION_HOURS * 3600),
                    httponly=True, samesite="strict", secure=COOKIE_SECURE, path="/")
    return resp


@app.post("/api/signup")
def signup(body: LoginBody, request: Request):
    """Open signup: any valid email address. No session is set: the user logs in afterwards (decided 2026-12-01)."""
    if not SIGNUP_OPEN:
        return JSONResponse({"detail": "signup_closed"}, status_code=403)
    ip = request.client.host if request.client else "?"
    wait = auth.signup_allowed(ip)
    if wait:
        return JSONResponse({"detail": "too_many_signups", "retry_after": wait}, status_code=429,
                            headers={"Retry-After": str(wait)})
    result = auth.create_user(body.email, body.password)
    if result != "ok":
        return JSONResponse({"detail": result, "min_password": auth.MIN_PASSWORD},
                            status_code=409 if result == "exists" else 400)
    auth.record_signup(ip)
    return JSONResponse({"user": body.email.strip().lower()}, status_code=201)


@app.post("/api/login")
def login(body: LoginBody, request: Request):
    ip = request.client.host if request.client else "?"
    wait = auth.locked_for(ip, body.email)
    if wait:
        return JSONResponse({"detail": "locked", "retry_after": wait}, status_code=429,
                            headers={"Retry-After": str(wait)})
    user = auth.check_login(body.email, body.password)
    if not user:
        auth.record_fail(ip, body.email)
        return JSONResponse({"detail": "invalid"}, status_code=401)
    auth.clear_fails(ip, body.email)
    return _session(JSONResponse({"user": user}), user)


@app.post("/api/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE, path="/")
    return resp


class PasswordBody(BaseModel):
    current: str
    new: str


@app.post("/api/password")
def change_password(body: PasswordBody, request: Request):
    """Change your own password. Other sessions of this user end; this one gets a fresh cookie."""
    user = request.state.user
    ip = request.client.host if request.client else "?"
    if auth.locked_for(ip, user):
        return JSONResponse({"detail": "locked"}, status_code=429)
    if not auth.check_login(user, body.current):
        auth.record_fail(ip, user)
        return JSONResponse({"detail": "wrong_password"}, status_code=400)
    if len(body.new) < auth.MIN_PASSWORD:
        return JSONResponse({"detail": "weak_password", "min_password": auth.MIN_PASSWORD}, status_code=400)
    auth.set_password(user, body.new)
    return _session(JSONResponse({"ok": True}), user)


@app.get("/api/me")
def me(request: Request):
    role = request.state.role
    return {"user": request.state.user, "role": role, "perms": sorted(auth.PERMS.get(role, set())),
            "roles": auth.ROLES}


def _json(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


@contextmanager
def _cur():
    conn = POOL.getconn()
    try:
        conn.autocommit = True
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
    finally:
        POOL.putconn(conn)


def q(sql: str, *params) -> list[dict]:
    with _cur() as cur:
        cur.execute(sql, params)
        return [{k: _json(v) for k, v in row.items()} for row in cur.fetchall()]


def _date(s: str | None, name: str) -> dt.date | None:
    if s is None:
        return None
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        raise HTTPException(400, f"{name} must be YYYY-MM-DD")


def _monday(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


# ───────────────────────── common ─────────────────────────
@app.get("/api/meta")
def meta():
    """Freshness, settings and the default periods each screen opens on."""
    fresh = q("SELECT * FROM app.data_freshness()")
    last = {f["source"]: dt.date.fromisoformat(f["last_date"]) for f in fresh if f["last_date"]}
    ga4, gsc = last.get("ga4"), last.get("gsc")
    # A complete Monday–Sunday week: its Sunday must be loaded.
    a_week = _monday(ga4 - dt.timedelta(days=6)) if ga4 else None
    b_week = _monday(gsc - dt.timedelta(days=6)) if gsc else None
    bounds = {b["source"]: b for b in q("SELECT * FROM app.data_bounds()")}
    bounds["target"] = q("SELECT * FROM app.target_bounds()")[0]
    return {
        "freshness": fresh,
        "bounds": bounds,
        "settings": q("SELECT key, value, note FROM app.settings()"),
        "provisional_from": (q("SELECT app.ga4_provisional_from() AS d")[0]["d"] or None),
        "checks": q("SELECT * FROM app.run_checks()"),
        "defaults": {
            "a_day": ga4.isoformat() if ga4 else None,
            "a_week": a_week.isoformat() if a_week else None,
            "a_month": ga4.replace(day=1).isoformat() if ga4 else None,
            "b_week": b_week.isoformat() if b_week else None,
            "c_week": b_week.isoformat() if b_week else None,
            "asof": ga4.isoformat() if ga4 else None,
        },
    }


# ───────────────────────── Screen A ─────────────────────────
@app.get("/api/a/channels")
def a_channels(grain: str = Query("week", pattern="^(day|week|month)$"), start: str = Query(...)):
    return q("SELECT * FROM app.a_channels(%s, %s)", grain, _date(start, "start"))


@app.get("/api/a/range")
def a_range(date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to")):
    f, t = _date(date_from, "from"), _date(date_to, "to")
    if t < f:
        raise HTTPException(400, "to must not be before from")
    if (t - f).days > 731:
        raise HTTPException(400, "range is limited to 2 years")
    return q("SELECT * FROM app.a_range(%s, %s)", f, t)


@app.get("/api/a/trend")
def a_trend(date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to"),
            channel: str = Query("Organic", pattern="^(ALL|Organic|Direct|Paid|Other)$")):
    return q("SELECT * FROM app.a_trend(%s, %s, %s)", _date(date_from, "from"), _date(date_to, "to"), channel)


@app.get("/api/a/forecast")
def a_forecast(asof: str):
    return q("SELECT * FROM app.a_forecast(%s)", _date(asof, "asof"))


@app.get("/api/a/progress")
def a_progress(asof: str):
    return q("SELECT * FROM app.a_fy_progress(%s)", _date(asof, "asof"))


@app.get("/api/a/rules")
def a_rules(week: str):
    return q("SELECT * FROM app.a_rules(%s)", _date(week, "week"))


def _span(date_from: str, date_to: str) -> tuple[dt.date, dt.date]:
    f, t = _date(date_from, "from"), _date(date_to, "to")
    if t < f:
        raise HTTPException(400, "to must not be before from")
    if (t - f).days > 731:
        raise HTTPException(400, "range is limited to 2 years")
    return f, t


@app.get("/api/a/ai")
def a_ai(date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to")):
    return q("SELECT * FROM app.a_ai(%s, %s)", *_span(date_from, date_to))


@app.get("/api/a/ai_daily")
def a_ai_daily(date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to")):
    return q("SELECT * FROM app.a_ai_daily(%s, %s)", *_span(date_from, date_to))


@app.get("/api/a/drivers")
def a_drivers(grain: str = Query("week", pattern="^(day|week|month)$"), start: str = Query(...),
              compare: str = Query("prev", pattern="^(prev|ly)$")):
    return q("SELECT * FROM app.a_drivers(%s, %s, %s)", grain, _date(start, "start"), compare)


@app.get("/api/a/months")
def a_months():
    return q("SELECT * FROM app.a_month_achievement()")


@app.get("/api/a/forecast_weekday")
def a_forecast_weekday(asof: str):
    return q("SELECT * FROM app.a_forecast_weekday(%s)", _date(asof, "asof"))


# ───────────────────────── data checks & definitions ─────────────────────────
@app.get("/api/checks")
def checks():
    return q("SELECT * FROM app.run_checks()")


@app.get("/api/defs/channels")
def defs_channels():
    return q("SELECT * FROM app.channel_map()")


@app.get("/api/defs/areas")
def defs_areas():
    return q("SELECT * FROM app.area_rules()")


@app.get("/api/defs/unmatched")
def defs_unmatched(limit: int = Query(30, ge=1, le=200)):
    return q("SELECT * FROM app.unmatched_pages(%s)", limit)


# ───────────────────────── Screen B ─────────────────────────
def _cmp(compare: str | None) -> str | None:
    if compare not in (None, "ly", "prev"):
        raise HTTPException(400, "compare must be ly or prev")
    return compare


@app.get("/api/b/totals")
def b_totals(week: str, compare: str | None = None):
    return q("SELECT * FROM app.b_search_totals(%s, %s)", _date(week, "week"), _cmp(compare))


@app.get("/api/b/brand")
def b_brand(week: str, compare: str | None = None):
    return q("SELECT * FROM app.b_brand(%s, %s)", _date(week, "week"), _cmp(compare))


@app.get("/api/b/pages")
def b_pages(week: str, compare: str | None = None, limit: int = Query(30, ge=1, le=200)):
    return q("SELECT * FROM app.b_pages(%s, %s, %s)", _date(week, "week"), _cmp(compare), limit)


@app.get("/api/b/monthly")
def b_monthly():
    return q("SELECT * FROM app.b_monthly_trend()")


@app.get("/api/b/queries")
def b_queries(page: str, week: str, compare: str | None = None, limit: int = Query(30, ge=1, le=200)):
    return q("SELECT * FROM app.b_page_queries(%s, %s, %s, %s)", page, _date(week, "week"), _cmp(compare), limit)


@app.get("/api/events")
def events(date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to")):
    return q("SELECT * FROM app.events(%s, %s)", _date(date_from, "from"), _date(date_to, "to"))


# ───────────────────────── Screen C ─────────────────────────
@app.get("/api/c/keywords")
def c_keywords(grain: str = Query("week", pattern="^(week|month)$"), start: str = Query(...),
               team: str | None = Query(None, pattern="^(PC|DIY)$")):
    return q("SELECT * FROM app.c_keywords(%s, %s, %s)", grain, _date(start, "start"), team)


@app.get("/api/c/trend")
def c_trend(keyword_id: int, grain: str = Query("week", pattern="^(day|week|month)$"),
            date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to")):
    return q("SELECT * FROM app.c_keyword_trend(%s, %s, %s, %s)", keyword_id, grain,
             _date(date_from, "from"), _date(date_to, "to"))


@app.get("/api/c/movers")
def c_movers(week: str):
    return q("SELECT * FROM app.c_movers(%s)", _date(week, "week"))


@app.get("/api/c/flags")
def c_flags(asof: str | None = None):
    return q("SELECT * FROM app.c_keyword_flags(%s)", _date(asof, "asof") if asof else None)


@app.get("/api/c/keyword_pages")
def c_keyword_pages(keyword_id: int, asof: str | None = None, limit: int = Query(20, ge=1, le=100)):
    return q("SELECT * FROM app.c_keyword_pages(%s, %s, %s)", keyword_id,
             _date(asof, "asof") if asof else None, limit)


# ───────────────────────── 目標設定 (FR-13, NFR-03, NFR-04) ─────────────────────────
_EDIT_POOL: psycopg2.pool.ThreadedConnectionPool | None = None


def _edit_cur():
    global _EDIT_POOL
    dsn = os.environ.get("EDIT_DB_DSN")
    if not dsn:
        raise HTTPException(503, "target editing is not set up (run scripts/setup.sh: EDIT_DB_DSN)")
    if _EDIT_POOL is None:
        _EDIT_POOL = auth.WaitingPool(1, 3, dsn)
    return _EDIT_POOL


def _area(area: str) -> str:
    if area not in ("全体", "PC", "DIY", "中古販売", "中古買取", "サービス"):
        raise HTTPException(400, "unknown area")
    return area


@app.get("/api/targets")
def targets(fy: int = Query(..., ge=30, le=70), area: str = "全体"):
    return {"values": q("SELECT * FROM app.targets_monthly(%s, %s)", _area(area), fy),
            "source": (q("SELECT * FROM app.target_source()") or [None])[0]}


@app.get("/api/targets/history")
def targets_history(area: str = "全体", fy: int | None = Query(None, ge=30, le=70), limit: int = Query(200, ge=1, le=1000)):
    return q("SELECT * FROM app.target_history(%s, %s, %s)", _area(area), fy, limit)


class TargetChange(BaseModel):
    month: dt.date
    channel_class: str
    metric: str
    value: float | None


class TargetSave(BaseModel):
    area: str
    reason: str
    changes: list[TargetChange]


@app.post("/api/targets")
def targets_save(body: TargetSave, request: Request):
    need(request, "edit_targets")
    if not body.reason.strip():
        raise HTTPException(400, "a reason is required")
    if not 1 <= len(body.changes) <= 500:
        raise HTTPException(400, "1–500 changes per save")
    payload = json.dumps([{"month": c.month.isoformat(), "channel_class": c.channel_class, "metric": c.metric,
                           "value": c.value} for c in body.changes])
    pool = _edit_cur()
    conn = pool.getconn()
    try:
        with conn, conn.cursor() as cur:
            cur.execute("SELECT edit.set_targets(%s, %s, %s, %s::jsonb)",
                        (request.state.user, _area(body.area), body.reason, payload))
            set_id = cur.fetchone()[0]
    except psycopg2.Error as e:
        if e.pgcode == "42501":
            raise HTTPException(403, "your role may not change targets")
        if e.pgcode == "22023":
            raise HTTPException(400, e.diag.message_primary or "invalid value")
        raise
    finally:
        pool.putconn(conn)
    return {"set_id": set_id, "changed": set_id is not None}


# ───────────────────────── users and roles (admin) ─────────────────────────
@app.get("/api/admin/users")
def admin_users(request: Request):
    need(request, "admin")
    return {"users": [{"email": e, "via": v, "created_at": _json(c), "role": r} for e, v, c, _, r in auth.list_users()],
            "changes": [{"changed_at": _json(a), "changed_by": b, "email": e, "old_role": o, "new_role": n}
                        for a, b, e, o, n in auth.role_changes(50)]}


class RoleBody(BaseModel):
    email: str
    role: str


class NewUserBody(BaseModel):
    email: str
    role: str = "viewer"


@app.post("/api/admin/users")
def admin_add_user(body: NewUserBody, request: Request):
    """Create an account with a one-time password, shown once to the admin to pass on."""
    need(request, "admin")
    if body.role not in auth.ROLES:
        raise HTTPException(400, "unknown role")
    pw = auth.temp_password()
    res = auth.create_user(body.email, pw, via="admin")
    if res == "invalid_email":
        raise HTTPException(400, "not a valid email address")
    if res == "exists":
        raise HTTPException(409, "this email already has an account")
    email = body.email.strip().lower()
    with auth._db() as cur:
        cur.execute("UPDATE auth.app_user SET role = %s WHERE email = %s", (body.role, email))
    auth.log_role(request.state.user, email, None, body.role)
    return {"email": email, "role": body.role, "password": pw}


class EmailBody(BaseModel):
    email: str


@app.post("/api/admin/reset")
def admin_reset(body: EmailBody, request: Request):
    """New one-time password for a user (ends their sessions)."""
    need(request, "admin")
    email = body.email.strip().lower()
    if email == request.state.user:
        raise HTTPException(400, "change your own password from the account menu")
    pw = auth.temp_password()
    if not auth.set_password(email, pw):
        raise HTTPException(404, "no such user")
    return {"email": email, "password": pw}


@app.post("/api/admin/remove")
def admin_remove(body: EmailBody, request: Request):
    need(request, "admin")
    email = body.email.strip().lower()
    if email == request.state.user:
        raise HTTPException(400, "you cannot remove yourself")
    old = auth.role_of(email)
    if not auth.remove_user(email):
        raise HTTPException(404, "no such user")
    auth.log_role(request.state.user, email, old, "removed")
    return {"ok": True}


@app.post("/api/admin/role")
def admin_role(body: RoleBody, request: Request):
    need(request, "admin")
    if body.email.strip().lower() == request.state.user:
        raise HTTPException(400, "you cannot change your own role")
    res = auth.set_role(body.email, body.role, by=request.state.user)
    if res == "bad_role":
        raise HTTPException(400, "unknown role")
    if res == "no_user":
        raise HTTPException(404, "no such user")
    return {"ok": True, "changed": res == "ok"}


# ───────────────────────── AI chat ("Ask about the dashboard") ─────────────────────────
# The model may only call these read-only look-ups: the same functions as the screens above, with explicit
# defaults, weeks snapped to their Monday and row counts / ranges capped. Nothing else of the database is reachable.
def _wk(s: str) -> str:
    return _monday(_date(s, "week")).isoformat()


def _chat_span(f: str, t: str, days: int) -> tuple[str, str]:
    a, b = _date(f, "from"), _date(t, "to")
    if b < a:
        raise HTTPException(400, "to must not be before from")
    if (b - a).days > days:
        raise HTTPException(400, f"range is limited to {days} days for this look-up")
    return a.isoformat(), b.isoformat()


CHAT_TOOLS = {
    "dashboard_overview": lambda: meta(),
    "traffic_by_channel": lambda grain, start: a_channels(grain, start),
    "traffic_by_channel_range": lambda **k: a_range(k["from"], k["to"]),
    "daily_sessions": lambda channel="Organic", **k: a_trend(*_chat_span(k["from"], k["to"], 120), channel),
    "month_forecast": lambda asof: a_forecast(asof),
    "fiscal_year_progress": lambda asof: a_progress(asof),
    "weekly_rule_checks": lambda week: a_rules(_wk(week)),
    "search_totals": lambda week, compare="prev": b_totals(_wk(week), compare),
    "brand_vs_nonbrand": lambda week, compare="prev": b_brand(_wk(week), compare),
    "pages_click_change": lambda week, compare="prev", limit=20: b_pages(_wk(week), compare, max(1, min(int(limit), 50))),
    "page_queries": lambda page, week, compare="prev", limit=20: b_queries(page, _wk(week), compare, max(1, min(int(limit), 30))),
    "monthly_search_trend": lambda: b_monthly(),
    "events": lambda **k: events(*_chat_span(k["from"], k["to"], 731)),
    "target_keywords": lambda grain, start, team=None: c_keywords(grain, start, team),
    "keyword_trend": lambda keyword_id, grain, **k: c_trend(int(keyword_id), grain, *_chat_span(k["from"], k["to"], 731)),
    "keyword_movers": lambda week: c_movers(_wk(week)),
}


class ChatBody(BaseModel):
    question: str = ""
    chat_id: str | None = None
    lang: str = "ja"
    context: dict = {}


def _chat_id(s: str | None) -> str | None:
    if s is None:
        return None
    try:
        return str(uuid.UUID(s))
    except ValueError:
        raise HTTPException(400, "bad chat_id")


@app.get("/api/chat/status")
def chat_status():
    return chat.info()


@app.post("/api/chat")
def chat_ask(body: ChatBody, request: Request):
    user = request.state.user
    question = body.question.strip()
    if not question:
        raise HTTPException(400, "empty question")
    if len(question) > 1000:
        raise HTTPException(400, "question is limited to 1000 characters")
    if not chat.configured():
        return JSONResponse({"detail": "not_configured"}, status_code=503)
    lang = "en" if body.lang == "en" else "ja"
    cid = _chat_id(body.chat_id) or chat.new_chat_id()
    history = [{"role": m["role"], "content": m["content"]} for m in chat.messages_of(user, cid)]
    context = {k: body.context.get(k) for k in ("screen", "params", "defaults") if k in body.context}
    try:
        res = chat.answer(question, lang, context, history, CHAT_TOOLS)
    except chat.ChatError as e:
        return JSONResponse({"detail": "ai_error", "message": str(e), "chat_id": cid}, status_code=502)
    chat.save(user, cid, "user", question, {"context": context, "lang": lang})
    meta_ = {"used": res["used"], "unverified": res["unverified"], "model": chat.MODEL, "prompt": chat.PROMPT_VERSION}
    chat.save(user, cid, "assistant", res["answer"], meta_)
    return {"chat_id": cid, "answer": res["answer"], **meta_}


@app.get("/api/chat/history")
def chat_history(request: Request, chat_id: str | None = None):
    user = request.state.user
    cid = _chat_id(chat_id)
    return chat.messages_of(user, cid) if cid else chat.conversations(user)


@app.delete("/api/chat/history")
def chat_delete(request: Request, chat_id: str):
    return {"deleted": chat.delete(request.state.user, _chat_id(chat_id))}

# ───────────────────────── page ─────────────────────────
@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html", headers={"Cache-Control": "no-store"})


@app.exception_handler(psycopg2.Error)
def db_error(request: Request, exc: psycopg2.Error):
    log.error("database error on %s: %s %s", request.url.path, type(exc).__name__, str(exc).strip()[:300])
    return JSONResponse({"detail": "database error", "code": exc.pgcode}, status_code=500)
