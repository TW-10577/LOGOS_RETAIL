"""
通販 SEO dashboard — API for screens トップ / A / B / C.

Reads ONLY the app.* functions of the database, logged in as the read-only user dashboard_reader
(APP_DB_DSN in ../.env). Every figure is calculated in the database; this layer only passes it on.

    cd LOGOS_Retail_Department && webapp/run.sh            # http://127.0.0.1:8091

Every page and API call needs a login (personal accounts, see auth.py; manage with webapp/users.py).
"""
from __future__ import annotations

import datetime as dt
import decimal
import os
from contextlib import contextmanager
from pathlib import Path

import psycopg2
import psycopg2.extras
import psycopg2.pool
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

import auth

HERE = Path(__file__).resolve().parent
POOL = psycopg2.pool.SimpleConnectionPool(1, 5, os.environ["APP_DB_DSN"])
app = FastAPI(title="通販 SEO dashboard API", docs_url="/api/docs", openapi_url="/api/openapi.json")
# Set COOKIE_SECURE=1 when the dashboard is served over https (the cookie is then never sent over plain http).
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0") == "1"


# ───────────────────────── login ─────────────────────────
# Everything needs a login except the login/signup page and the login/signup/logout calls.
OPEN_PATHS = {"/login", "/signup", "/api/login", "/api/signup", "/api/logout"}


@app.middleware("http")
async def require_login(request: Request, call_next):
    path = request.url.path
    if path not in OPEN_PATHS:
        user = auth.user_from_token(request.cookies.get(auth.COOKIE))
        if not user:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "login required"}, status_code=401)
            return RedirectResponse("/login", status_code=303)
        request.state.user = user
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
    return FileResponse(HERE / "static" / "login.html", headers={"Cache-Control": "no-store"})


def _session(resp: JSONResponse, user: str) -> JSONResponse:
    resp.set_cookie(auth.COOKIE, auth.make_token(user), max_age=int(auth.SESSION_HOURS * 3600),
                    httponly=True, samesite="strict", secure=COOKIE_SECURE, path="/")
    return resp


@app.post("/api/signup")
def signup(body: LoginBody, request: Request):
    """Open signup: any valid email address. No session is set: the user logs in afterwards (decided 2026-12-01)."""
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


@app.get("/api/me")
def me(request: Request):
    return {"user": request.state.user}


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
    return {
        "freshness": fresh,
        "bounds": bounds,
        "settings": q("SELECT key, value, note FROM app.settings()"),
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


# ───────────────────────── page ─────────────────────────
@app.get("/")
def index():
    return FileResponse(HERE / "static" / "index.html", headers={"Cache-Control": "no-store"})


@app.exception_handler(psycopg2.Error)
def db_error(_, exc: psycopg2.Error):
    return JSONResponse({"detail": "database error", "code": exc.pgcode}, status_code=500)
