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
import math
import threading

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


def _session(resp: JSONResponse, user: str, request: Request) -> JSONResponse:
    # Secure whenever the browser reached us over https (the Dev Tunnel; uvicorn takes the scheme from the
    # tunnel's X-Forwarded-Proto), so the cookie is never sent over plain http there. Local http still works.
    secure = COOKIE_SECURE or request.url.scheme == "https"
    resp.set_cookie(auth.COOKIE, auth.make_token(user), max_age=int(auth.SESSION_HOURS * 3600),
                    httponly=True, samesite="strict", secure=secure, path="/")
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
    with auth.login_attempt(ip, body.email):
        wait = auth.locked_for(ip, body.email)
        if wait:
            return JSONResponse({"detail": "locked", "retry_after": wait}, status_code=429,
                                headers={"Retry-After": str(wait)})
        user = auth.check_login(body.email, body.password)
        if not user:
            auth.record_fail(ip, body.email)
            return JSONResponse({"detail": "invalid"}, status_code=401)
        auth.clear_fails(ip, body.email)
    return _session(JSONResponse({"user": user}), user, request)


@app.post("/api/logout")
def logout(request: Request):
    """End this session on the server too: a copied cookie stops working at once, not when it expires."""
    auth.revoke(request.cookies.get(auth.COOKIE))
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
    if not auth.MIN_PASSWORD <= len(body.new) <= auth.MAX_PASSWORD:
        return JSONResponse({"detail": "weak_password", "min_password": auth.MIN_PASSWORD}, status_code=400)
    auth.set_password(user, body.new)
    return _session(JSONResponse({"ok": True}), user, request)


@app.get("/api/me")
def me(request: Request):
    role = request.state.role
    return {"user": request.state.user, "role": role, "perms": sorted(auth.PERMS.get(role, set())),
            "roles": auth.ROLES, "monitor": "monitor" in auth.PERMS.get(role, set()),
            "assignable": auth.ROLES if role == "sysadmin" else [r for r in auth.ROLES if r != "sysadmin"]}


def _json(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


@contextmanager
def _cur():
    conn = POOL.getconn()
    broken = False
    try:
        conn.autocommit = True
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            yield cur
    except psycopg2.extensions.QueryCanceledError:
        raise
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        broken = True
        auth._suspect_all(POOL)
        raise
    finally:
        POOL.putconn(conn, close=broken)


def q(sql: str, *params) -> list[dict]:
    for attempt in (1, 2):   # read-only queries: safe to run again on a fresh connection
        try:
            with _cur() as cur:
                cur.execute(sql, params)
                return [{k: _json(v) for k, v in row.items()} for row in cur.fetchall()]
        except psycopg2.extensions.QueryCanceledError:
            raise
        except (psycopg2.OperationalError, psycopg2.InterfaceError):
            if attempt == 2:
                raise
            log.warning("database connection lost; retrying on a new connection")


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
    d = _date(start, "start")
    if grain == "week" and d.weekday() != 0:
        raise HTTPException(400, "start must be a Monday for grain=week")
    if grain == "month" and d.day != 1:
        raise HTTPException(400, "start must be the 1st for grain=month")
    return q("SELECT * FROM app.a_drivers(%s, %s, %s)", grain, d, compare)


@app.get("/api/a/months")
def a_months():
    return q("SELECT * FROM app.a_month_achievement()")


@app.get("/api/a/forecast_weekday")
def a_forecast_weekday(asof: str):
    return q("SELECT * FROM app.a_forecast_weekday(%s)", _date(asof, "asof"))


# tab 時間帯: GA4 by hour (db/hourly.sql). Search Console hourly data is stored but not shown.
HOURLY_CHANNEL = "^(ALL|Organic|Direct|Paid|Other)$"


@app.get("/api/a/hourly_grid")
def a_hourly_grid(date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to"),
                  channel: str = Query("ALL", pattern=HOURLY_CHANNEL)):
    return q("SELECT * FROM app.a_hourly_grid(%s, %s, %s)", *_span(date_from, date_to), channel)


@app.get("/api/a/hourly_line")
def a_hourly_line(date_from: str = Query(..., alias="from"), date_to: str = Query(..., alias="to"),
                  channel: str = Query("ALL", pattern=HOURLY_CHANNEL)):
    return q("SELECT * FROM app.a_hourly_line(%s, %s, %s)", *_span(date_from, date_to), channel)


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


@app.get("/api/defs/history")
def defs_history(limit: int = Query(100, ge=1, le=500)):
    return q("SELECT * FROM app.definition_history(%s)", limit)


# Editing チャネルの区分 / カテゴリの判定 (db/definitions.sql). Role editor or admin ('edit_definitions');
# the database checks the role again and records every change in meta.definition_change.
class ChannelEdit(BaseModel):
    channel_name: str
    channel_class: str | None = None     # Organic / Direct / Paid; None = その他 (全体 only)


class AreaRuleEdit(BaseModel):
    ord: int | None = None               # None = add a rule
    area: str
    pattern: str
    is_regex: bool


class AreaRuleDelete(BaseModel):
    ord: int


def _def_call(request: Request, sql: str, *params):
    need(request, "edit_definitions")
    pool = _edit_cur()                   # defined with 目標設定 below; same EDIT_DB_DSN login
    conn = pool.getconn()
    try:
        with conn, conn.cursor() as cur:
            cur.execute(sql, (request.state.user, *params))
            return cur.fetchone()[0]
    except psycopg2.Error as e:
        if e.pgcode == "42501":
            raise HTTPException(403, "your role may not change definitions")
        if e.pgcode == "22023":
            raise HTTPException(400, e.diag.message_primary or "invalid value")
        raise
    finally:
        pool.putconn(conn)


@app.post("/api/defs/channel")
def defs_channel_save(body: ChannelEdit, request: Request):
    changed = _def_call(request, "SELECT edit.set_channel_class(%s, %s, %s)", body.channel_name, body.channel_class)
    return {"changed": changed}


@app.post("/api/defs/area_rule")
def defs_area_rule_save(body: AreaRuleEdit, request: Request):
    ord_ = _def_call(request, "SELECT edit.save_area_rule(%s, %s, %s, %s, %s)",
                     body.ord, body.area, body.pattern, body.is_regex)
    return {"ord": ord_}


@app.post("/api/defs/area_rule/delete")
def defs_area_rule_delete(body: AreaRuleDelete, request: Request):
    return {"deleted": _def_call(request, "SELECT edit.delete_area_rule(%s, %s)", body.ord)}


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
def c_trend(keyword_id: int = Query(ge=1, le=2_147_483_647), grain: str = Query("week", pattern="^(day|week|month)$"),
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
def c_keyword_pages(keyword_id: int = Query(ge=1, le=2_147_483_647), asof: str | None = None, limit: int = Query(20, ge=1, le=100)):
    return q("SELECT * FROM app.c_keyword_pages(%s, %s, %s)", keyword_id,
             _date(asof, "asof") if asof else None, limit)


# ───────────────────────── 目標設定 (FR-13, NFR-03, NFR-04) ─────────────────────────
_EDIT_POOL: psycopg2.pool.ThreadedConnectionPool | None = None
_EDIT_POOL_LOCK = threading.Lock()


def _edit_cur():
    global _EDIT_POOL
    dsn = os.environ.get("EDIT_DB_DSN")
    if not dsn:
        raise HTTPException(503, "target editing is not set up (run scripts/setup.sh: EDIT_DB_DSN)")
    with _EDIT_POOL_LOCK:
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
    if any(c.value is not None and not math.isfinite(c.value) for c in body.changes):
        raise HTTPException(400, "values must be finite numbers")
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
def _guard_sysadmin(request: Request, email: str | None = None, new_role: str | None = None) -> None:
    """Only a System Admin may give the sysadmin role or touch a sysadmin's account (role, password, removal)."""
    if request.state.role == "sysadmin":
        return
    if new_role == "sysadmin" or (email and auth.role_of(email.strip().lower()) == "sysadmin"):
        raise HTTPException(403, "only a System Admin can do this")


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
    _guard_sysadmin(request, new_role=body.role)
    pw = auth.temp_password()
    res = auth.create_user(body.email, pw, via="admin", role=body.role)
    if res == "invalid_email":
        raise HTTPException(400, "not a valid email address")
    if res == "exists":
        raise HTTPException(409, "this email already has an account")
    email = body.email.strip().lower()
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
    _guard_sysadmin(request, email)
    pw = auth.temp_password()
    if not auth.set_password(email, pw):
        raise HTTPException(404, "no such user")
    role = next((u[4] for u in auth.list_users() if u[0] == email), None)   # (email, via, created_at, _, role)
    auth.log_role(request.state.user, email, role, "password_reset")    # account history
    return {"email": email, "password": pw}


@app.post("/api/admin/remove")
def admin_remove(body: EmailBody, request: Request):
    need(request, "admin")
    email = body.email.strip().lower()
    if email == request.state.user:
        raise HTTPException(400, "you cannot remove yourself")
    _guard_sysadmin(request, email)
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
    _guard_sysadmin(request, body.email, body.role)
    res = auth.set_role(body.email, body.role, by=request.state.user)
    if res == "bad_role":
        raise HTTPException(400, "unknown role")
    if res == "no_user":
        raise HTTPException(404, "no such user")
    return {"ok": True, "changed": res == "ok"}


# ───────────────────────── usage tracking (db/usage.sql) ─────────────────────────
# Every logged-in page sends what was opened, active time per screen/tab and clicks; only System Admins can read it.
USAGE_SCREENS = {"top", "a", "b", "c", "chk", "targets", "usage", "profile"}


class UsageEvent(BaseModel):
    kind: str
    screen: str
    tab: str = ""
    detail: str = ""
    ms: int = 0


class UsageBody(BaseModel):
    session: str
    events: list[UsageEvent]


@app.post("/api/usage")
def usage_log(body: UsageBody, request: Request):
    try:
        sid = str(uuid.UUID(body.session))
    except ValueError:
        raise HTTPException(400, "bad session")
    rows = [(e.kind, e.screen, e.tab[:40], e.detail[:120], max(0, min(e.ms, 600_000))) for e in body.events[:100]
            if e.kind in ("view", "time", "action") and e.screen in USAGE_SCREENS]
    if rows:
        with auth._db() as cur:
            psycopg2.extras.execute_values(
                cur, "INSERT INTO usage.event (user_email, session_id, kind, screen, tab, detail, ms) VALUES %s",
                [(request.state.user, sid, *r) for r in rows])
    return {"saved": len(rows)}


def _monitor(request: Request) -> None:
    """404 (not 403) for everyone else: the page does not exist for them."""
    if "monitor" not in auth.PERMS.get(request.state.role, set()):
        raise HTTPException(404, "Not Found")


@app.get("/api/usage/summary")
def usage_summary(request: Request, days: int = Query(30, ge=1, le=180), mine: bool = False):
    _monitor(request)
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    w = "at >= %s AND NOT (user_email = ANY(%s))"
    with auth._db() as cur:
        # by default the System Admins (the development team, you included) are left out of the numbers
        cur.execute("SELECT email FROM auth.app_user WHERE role = 'sysadmin'")
        devs = sorted(r[0] for r in cur.fetchall())
        skip = [] if mine else devs
        out: dict = {"days": days, "mine": mine, "excluded": len(devs)}
        cur.execute("DELETE FROM usage.event WHERE at < now() - interval '180 days'")

        def rows(sql, *params):
            cur.execute(sql, params)
            cols = [c.name for c in cur.description]
            return [{k: _json(v) for k, v in zip(cols, r)} for r in cur.fetchall()]

        out["totals"] = rows(f"""SELECT count(DISTINCT user_email) AS users, count(DISTINCT session_id) AS sessions,
              coalesce(sum(ms) FILTER (WHERE kind = 'time'), 0) AS active_ms, count(*) FILTER (WHERE kind = 'view') AS views,
              count(*) FILTER (WHERE kind = 'action') AS clicks FROM usage.event WHERE {w}""", since, skip)[0]
        out["daily"] = rows(f"""SELECT (at AT TIME ZONE 'Asia/Tokyo')::date AS d, count(DISTINCT user_email) AS users,
              count(DISTINCT session_id) AS sessions, coalesce(sum(ms) FILTER (WHERE kind = 'time'), 0) AS active_ms
              FROM usage.event WHERE {w} GROUP BY 1 ORDER BY 1""", since, skip)
        out["screens"] = rows(f"""SELECT screen, tab, count(*) FILTER (WHERE kind = 'view') AS views,
              count(DISTINCT user_email) AS users, coalesce(sum(ms) FILTER (WHERE kind = 'time'), 0) AS active_ms,
              count(*) FILTER (WHERE kind = 'action') AS clicks
              FROM usage.event WHERE {w} GROUP BY 1, 2 ORDER BY active_ms DESC, views DESC""", since, skip)
        out["users"] = rows(f"""WITH e AS (SELECT * FROM usage.event WHERE {w}),
              s AS (SELECT user_email, screen, sum(ms) AS t, row_number() OVER (PARTITION BY user_email ORDER BY sum(ms) DESC) AS rn
                    FROM e WHERE kind = 'time' GROUP BY 1, 2)
              SELECT u.email, u.role, count(DISTINCT e.session_id) AS sessions,
                     count(DISTINCT (e.at AT TIME ZONE 'Asia/Tokyo')::date) AS days_active,
                     coalesce(sum(e.ms) FILTER (WHERE e.kind = 'time'), 0) AS active_ms,
                     count(*) FILTER (WHERE e.kind = 'view') AS views, max(e.at) AS last_seen,
                     (SELECT s.screen FROM s WHERE s.user_email = u.email AND s.rn = 1) AS top_screen
              FROM auth.app_user u LEFT JOIN e ON e.user_email = u.email
              WHERE NOT (u.email = ANY(%s))
              GROUP BY u.email, u.role ORDER BY active_ms DESC, last_seen DESC NULLS LAST, u.email""", since, skip, skip)
        out["actions"] = rows(f"""SELECT detail, screen, count(*) AS clicks, count(DISTINCT user_email) AS users
              FROM usage.event WHERE {w} AND kind = 'action' GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 40""", since, skip)
        out["chat"] = rows("""SELECT user_email, count(*) AS questions, max(created_at) AS last_at FROM chat.message
              WHERE role = 'user' AND created_at >= %s AND NOT (user_email = ANY(%s)) GROUP BY 1 ORDER BY 2 DESC""", since, skip)
    out["changes"] = q("SELECT * FROM app.recent_changes(%s)", 100)
    return out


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
    meta_ = {"used": res["used"], "unverified": res["unverified"], "charts": res.get("charts") or [],
             "model": chat.MODEL, "prompt": chat.PROMPT_VERSION}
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
