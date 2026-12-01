"""
Login for the dashboard: personal accounts (email address + password), hashed passwords, signed session cookie.

Accounts live in PostgreSQL, schema auth (db/auth.sql), reached through their own login dashboard_auth
(AUTH_DB_DSN in .env) — that login can touch only the auth tables, and dashboard_reader cannot see them.
Manage accounts with webapp/users.py.

    auth.app_user   email (lowercase) | pw_hash (scrypt) | ver | via (signup/admin) | created_at | changed_at
    auth.setting    cookie_secret (signs the session cookies)

`ver` goes up when a password changes, which ends that user's open sessions; removing a user ends them too.
Passwords use the standard library only (hashlib.scrypt, hmac).
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import psycopg2
import psycopg2.pool

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE.parent / ".env"
COOKIE = "seo_dash_session"
SESSION_HOURS = float(os.environ.get("SESSION_HOURS", "12"))
EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9-]+(\.[a-z0-9-]+)+$")   # lowercase; no "|" (the cookie separator)
MAX_EMAIL = 254
MIN_PASSWORD = 8

# scrypt: N=2^14, r=8, p=1 (~16 MB, ~50 ms) — the commonly recommended interactive-login setting.
_N, _R, _P = 2 ** 14, 8, 1


# ───────────────────────── password hashing ─────────────────────────
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, dk = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p), dklen=len(_unb64(dk)))
        return hmac.compare_digest(got, _unb64(dk))
    except (ValueError, TypeError):
        return False


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))   # same cost for unknown email addresses


# ───────────────────────── account store (PostgreSQL, schema auth) ─────────────────────────
def _dsn() -> str:
    """AUTH_DB_DSN from the environment, else from ../.env (so users.py works without sourcing it)."""
    dsn = os.environ.get("AUTH_DB_DSN")
    if not dsn and ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.startswith("AUTH_DB_DSN="):
                dsn = line.split("=", 1)[1].strip()
    if not dsn:
        raise RuntimeError("AUTH_DB_DSN is not set (run scripts/setup.sh)")
    return dsn


_pool: psycopg2.pool.ThreadedConnectionPool | None = None
_pool_lock = threading.Lock()


@contextmanager
def _db():
    """A cursor on the auth login; commits when the block ends, rolls back if it raises."""
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = psycopg2.pool.ThreadedConnectionPool(1, 5, _dsn())
    conn = _pool.getconn()
    try:
        with conn, conn.cursor() as cur:
            yield cur
    finally:
        _pool.putconn(conn)


def valid_email(email: str) -> bool:
    return len(email) <= MAX_EMAIL and bool(EMAIL_RE.match(email))


def create_user(email: str, password: str, via: str = "signup") -> str:
    """Signup (or users.py add). Returns "ok", "invalid_email", "weak_password" or "exists"."""
    email = (email or "").strip().lower()
    if not valid_email(email):
        return "invalid_email"
    if len(password or "") < MIN_PASSWORD:
        return "weak_password"
    pw_hash = hash_password(password)
    with _db() as cur:
        cur.execute("INSERT INTO auth.app_user (email, pw_hash, via) VALUES (%s, %s, %s) "
                    "ON CONFLICT (email) DO NOTHING", (email, pw_hash, via))
        return "ok" if cur.rowcount == 1 else "exists"


def set_password(email: str, password: str) -> bool:
    """New password; ver + 1 ends that user's open sessions. False if there is no such user."""
    pw_hash = hash_password(password)
    with _db() as cur:
        cur.execute("UPDATE auth.app_user SET pw_hash = %s, ver = ver + 1, changed_at = now() WHERE email = %s",
                    (pw_hash, (email or "").strip().lower()))
        return cur.rowcount == 1


def remove_user(email: str) -> bool:
    with _db() as cur:
        cur.execute("DELETE FROM auth.app_user WHERE email = %s", ((email or "").strip().lower(),))
        return cur.rowcount == 1


def list_users() -> list[tuple]:
    """(email, via, created_at, changed_at) for every account."""
    with _db() as cur:
        cur.execute("SELECT email, via, created_at, changed_at FROM auth.app_user ORDER BY email")
        return cur.fetchall()


def new_secret() -> None:
    """A new cookie secret: every open session ends."""
    with _db() as cur:
        cur.execute("UPDATE auth.setting SET value = %s WHERE key = 'cookie_secret'", (secrets.token_urlsafe(32),))


def now_iso() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


# ───────────────────────── login + sessions ─────────────────────────
def check_login(email: str, password: str) -> str | None:
    """The email if the password is right, else None (same work either way)."""
    email = (email or "").strip().lower()
    with _db() as cur:
        cur.execute("SELECT pw_hash FROM auth.app_user WHERE email = %s", (email,))
        row = cur.fetchone()
    ok = verify_password(password or "", row[0] if row else _DUMMY_HASH)
    return email if (row and ok) else None


def make_token(email: str) -> str:
    with _db() as cur:
        cur.execute("SELECT (SELECT value FROM auth.setting WHERE key = 'cookie_secret'), "
                    "(SELECT ver FROM auth.app_user WHERE email = %s)", (email,))
        secret, ver = cur.fetchone()
    expires = int(time.time() + SESSION_HOURS * 3600)
    body = _b64(f"{email}|{ver}|{expires}".encode())
    return body + "." + _sign(secret, body)


def user_from_token(token: str | None) -> str | None:
    """The logged-in email for a session cookie, or None (bad signature, expired, password changed, user removed)."""
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    try:
        email, ver, expires = _unb64(body).decode().split("|")
    except (ValueError, UnicodeDecodeError):
        return None
    if int(expires) < time.time():
        return None
    with _db() as cur:
        cur.execute("SELECT (SELECT value FROM auth.setting WHERE key = 'cookie_secret'), "
                    "(SELECT ver FROM auth.app_user WHERE email = %s)", (email,))
        secret, cur_ver = cur.fetchone()
    if not secret or not hmac.compare_digest(sig, _sign(secret, body)):
        return None
    if cur_ver is None or str(cur_ver) != ver:
        return None
    return email


def _sign(secret: str, body: str) -> str:
    return _b64(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())


# ───────────────────────── failed-login limit ─────────────────────────
MAX_FAILS, WINDOW = 5, 600          # 5 wrong passwords in 10 minutes → locked for the rest of the window
_fails: dict[tuple[str, str], list[float]] = {}


def locked_for(ip: str, email: str) -> int:
    """Seconds until this ip+email may try again (0 = allowed)."""
    key = (ip, (email or "").strip().lower())
    recent = [t for t in _fails.get(key, []) if t > time.time() - WINDOW]
    _fails[key] = recent
    return int(recent[0] + WINDOW - time.time()) + 1 if len(recent) >= MAX_FAILS else 0


def record_fail(ip: str, email: str) -> None:
    _fails.setdefault((ip, (email or "").strip().lower()), []).append(time.time())


def clear_fails(ip: str, email: str) -> None:
    _fails.pop((ip, (email or "").strip().lower()), None)


# ───────────────────────── signup limit ─────────────────────────
MAX_SIGNUPS, SIGNUP_WINDOW = 10, 3600   # at most 10 new accounts per address per hour (stops scripted mass signup)
_signups: dict[str, list[float]] = {}


def signup_allowed(ip: str) -> int:
    """Seconds until this ip may sign up again (0 = allowed)."""
    recent = [t for t in _signups.get(ip, []) if t > time.time() - SIGNUP_WINDOW]
    _signups[ip] = recent
    return int(recent[0] + SIGNUP_WINDOW - time.time()) + 1 if len(recent) >= MAX_SIGNUPS else 0


def record_signup(ip: str) -> None:
    _signups.setdefault(ip, []).append(time.time())
