#!/usr/bin/env python3
"""
Manage dashboard logins (email address + password, stored hashed in PostgreSQL, table auth.app_user).
Changes apply at once, no restart needed.

    .venv/bin/python webapp/users.py add <email>       # asks for the password twice
    .venv/bin/python webapp/users.py passwd <email>    # new password; ends that user's open sessions
    .venv/bin/python webapp/users.py remove <email>    # deletes the login; ends its sessions
    .venv/bin/python webapp/users.py role <email> <role> # viewer | analyst | target_owner | editor | admin
    .venv/bin/python webapp/users.py list
    .venv/bin/python webapp/users.py logout-all        # ends every session (new cookie secret)

New accounts can only view until given a role. Email addresses are stored in lowercase, so logging in is not case-sensitive. Passwords: at least 8 characters.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auth  # noqa: E402


def _ask_password() -> str:
    while True:
        pw = getpass.getpass("Password: ")
        if len(pw) < auth.MIN_PASSWORD:
            print(f"  at least {auth.MIN_PASSWORD} characters, please")
            continue
        if getpass.getpass("Repeat password: ") != pw:
            print("  the two passwords differ, try again")
            continue
        return pw


def _email(raw: str) -> str:
    email = raw.strip().lower()
    if not auth.valid_email(email):
        sys.exit(f"not a valid email address: {raw!r}")
    return email


def main() -> None:
    ap = argparse.ArgumentParser(description="Manage dashboard logins")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("add", "passwd", "remove"):
        sub.add_parser(c).add_argument("email")
    r = sub.add_parser("role", help="give a role: " + ", ".join(auth.ROLES))
    r.add_argument("email")
    r.add_argument("role", choices=auth.ROLES)
    sub.add_parser("list")
    sub.add_parser("logout-all")
    a = ap.parse_args()

    if a.cmd == "list":
        rows = auth.list_users()
        if not rows:
            print("no users yet — add one with: webapp/users.py add <email>, or sign up on the website")
        fmt = lambda t: t.strftime("%Y-%m-%d %H:%M") if t else "-"
        for email, via, created, changed, role in rows:
            print(f"{email:<40} {role:<13} created {fmt(created)} ({via})   password changed {fmt(changed or created)}")
    elif a.cmd == "role":
        res = auth.set_role(a.email, a.role, by="users.py")
        if res == "no_user":
            sys.exit(f"no user {a.email.strip().lower()}")
        print(f"{a.email.strip().lower()} is now {a.role}" if res == "ok" else f"{a.email.strip().lower()} already has role {a.role}")
    elif a.cmd == "logout-all":
        auth.new_secret()
        print("all sessions ended — everyone has to log in again")
    elif a.cmd == "add":
        email = _email(a.email)
        if email in {r[0] for r in auth.list_users()}:
            sys.exit(f"{email} already exists (use passwd to change the password)")
        if auth.create_user(email, _ask_password(), via="admin") != "ok":
            sys.exit(f"{email} already exists (use passwd to change the password)")
        print(f"added {email}")
    elif a.cmd == "passwd":
        email = a.email.strip().lower()
        if email not in {r[0] for r in auth.list_users()}:
            sys.exit(f"no user {email}")
        auth.set_password(email, _ask_password())
        print(f"password changed for {email}; their open sessions have ended")
    elif a.cmd == "remove":
        if not auth.remove_user(a.email):
            sys.exit(f"no user {a.email.strip().lower()}")
        print(f"removed {a.email.strip().lower()}")


if __name__ == "__main__":
    main()
