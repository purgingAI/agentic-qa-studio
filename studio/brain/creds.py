"""Logins entered in the Studio, held in this process's memory only.

Nothing is written to disk or .env: restart the Studio and they are gone, and the page asks again.
  portal   Merchant Portal user + password — handed to each test run as P10_USER / P10_PASS
  jira     Jira email + API token — used to read tickets; checked against Jira before it is kept
The API never returns a secret, only who is signed in.
"""
from __future__ import annotations

import threading

_lock = threading.Lock()
_c: dict[str, dict] = {}


def set(kind: str, user: str, secret: str) -> None:            # noqa: A001 — mirrors get/clear
    with _lock:
        _c[kind] = {"user": user.strip(), "secret": secret}


def get(kind: str) -> dict | None:
    with _lock:
        return dict(_c[kind]) if kind in _c else None


def clear(kind: str | None = None) -> None:
    with _lock:
        if kind:
            _c.pop(kind, None)
        else:
            _c.clear()


def status() -> dict:
    with _lock:
        return {k: {"signed_in": k in _c, "user": _c[k]["user"] if k in _c else None} for k in KINDS}


# portal = Merchant Portal; the apps keep mobile number + PIN/password
KINDS = ("portal", "jira", "admin_console", "customer_app", "biz_app")
