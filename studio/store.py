"""Storage backend selection.

The Studio stores test cases and run history in **MySQL**. This module decides, once at
startup, whether that is actually possible.

Why a fallback exists at all
----------------------------
MySQL Workbench is a client, not a server -- a machine can have Workbench installed and no
database to connect to. Rather than refusing to start (which would make the Studio useless
on that machine), the app falls back to the original filesystem storage and says so
loudly, in the API and on screen. Nothing is silently lost either way: the one-time import
copies whatever is on disk into MySQL as soon as a server appears.

Set ``STORAGE_BACKEND`` in .env to force a choice:
    auto    (default)  use MySQL if reachable, otherwise the filesystem
    mysql              require MySQL, fail loudly if it is unavailable
    filesystem         never touch the database
"""
from __future__ import annotations

import logging
import os

from studio.testcase import (  # noqa: F401  (public re-exports)
    MODULES, PRIORITIES, REPORTS_DIR, ROOT, STATUSES, TESTS_DIR, TestCase, slugify,
)

log = logging.getLogger("studio.store")

#: Filled in by :func:`select_backend`. Read by /api/meta so the UI can show the truth.
ACTIVE_BACKEND = "unknown"
BACKEND_REASON = ""

store = None  # type: ignore[assignment]


def _use_filesystem(reason: str):
    global ACTIVE_BACKEND, BACKEND_REASON, store
    from studio import store_fs

    ACTIVE_BACKEND, BACKEND_REASON = "filesystem", reason
    store = store_fs.store
    return store


def _use_mysql():
    global ACTIVE_BACKEND, BACKEND_REASON, store
    from studio import store_db
    from studio.db import init_db

    init_db()
    ACTIVE_BACKEND, BACKEND_REASON = "mysql", ""
    store = store_db.store
    return store


def select_backend(mode: str | None = None):
    """Choose a backend. Safe to call more than once."""
    mode = (mode or os.getenv("STORAGE_BACKEND", "auto")).strip().lower()

    if mode == "filesystem":
        return _use_filesystem("STORAGE_BACKEND=filesystem")

    if mode == "mysql":
        return _use_mysql()  # deliberately unguarded: the operator asked for MySQL only

    try:
        return _use_mysql()
    except Exception as exc:
        log.warning("MySQL unavailable, falling back to filesystem storage: %s", exc)
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        return _use_filesystem(first_line)


def backend_info() -> dict:
    return {
        "backend": ACTIVE_BACKEND,
        "reason": BACKEND_REASON,
        "is_database": ACTIVE_BACKEND == "mysql",
    }


# Choose eagerly on import so `from studio.store import store` keeps working everywhere.
select_backend()
