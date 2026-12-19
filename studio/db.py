"""Database engine, connection pool and schema bootstrap.

Bootstrapping order matters and is easy to get wrong: you cannot connect *to* a schema in
order to create it. So this connects to the MySQL server with no database selected, issues
``CREATE DATABASE IF NOT EXISTS``, and only then builds the real pooled engine against the
schema. Both steps are idempotent, so starting the app on a fresh machine and on an
existing one follow the same path.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from framework.config import settings
from studio.models import Base

log = logging.getLogger("studio.db")

_engine: Engine | None = None
_SessionFactory: sessionmaker[Session] | None = None


class DatabaseUnavailable(RuntimeError):
    """Raised with an actionable message when MySQL cannot be reached.

    The Studio stores everything in MySQL, so there is no sensible degraded mode. Failing
    loudly with instructions beats starting up and appearing empty.
    """


def _friendly_error(exc: Exception) -> DatabaseUnavailable:
    return DatabaseUnavailable(
        f"Cannot reach MySQL at {settings.db_host}:{settings.db_port} as "
        f"user {settings.db_user!r}.\n\n"
        f"  Underlying error: {type(exc).__name__}: {exc}\n\n"
        "Checks:\n"
        "  1. Is a MySQL *Server* installed and running? MySQL Workbench is only a client;\n"
        "     it does not include a server.\n"
        "     Install: winget install Oracle.MySQL\n"
        "     Then confirm the service is started:  Get-Service *mysql*\n"
        "  2. Is anything listening on the port?\n"
        "     Get-NetTCPConnection -State Listen | Where-Object LocalPort -eq "
        f"{settings.db_port}\n"
        "  3. Do DB_HOST / DB_PORT / DB_USER / DB_PASSWORD in .env match your server?"
    )


def create_schema_if_missing() -> None:
    """``CREATE DATABASE IF NOT EXISTS`` against the server itself."""
    server = create_engine(settings.db_server_url, pool_pre_ping=True, future=True)
    try:
        with server.connect() as conn:
            conn.execute(
                text(
                    f"CREATE DATABASE IF NOT EXISTS `{settings.db_name}` "
                    f"CHARACTER SET {settings.db_charset} COLLATE {settings.db_charset}_unicode_ci"
                )
            )
            conn.commit()
        log.info("schema %s is present", settings.db_name)
    except OperationalError as exc:
        raise _friendly_error(exc) from exc
    finally:
        server.dispose()


def get_engine() -> Engine:
    """The pooled engine, created once per process."""
    global _engine, _SessionFactory
    if _engine is not None:
        return _engine

    _engine = create_engine(
        settings.db_url,
        pool_size=settings.db_pool_size,          # 20 persistent connections
        max_overflow=settings.db_max_overflow,    # short bursts queue instead of failing
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,    # avoid MySQL's wait_timeout closing them
        pool_pre_ping=True,                       # cheap liveness check on checkout
        echo=settings.db_echo,
        future=True,
    )
    _SessionFactory = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def init_db() -> None:
    """Create the schema and every table if they are not there yet.

    Safe to call on every startup: both ``CREATE DATABASE IF NOT EXISTS`` and
    ``create_all`` skip what already exists.
    """
    create_schema_if_missing()
    engine = get_engine()
    try:
        Base.metadata.create_all(engine)
    except OperationalError as exc:
        raise _friendly_error(exc) from exc
    log.info(
        "database ready: %s tables, pool_size=%s",
        len(Base.metadata.tables),
        settings.db_pool_size,
    )


def session_factory() -> sessionmaker[Session]:
    if _SessionFactory is None:
        get_engine()
    assert _SessionFactory is not None
    return _SessionFactory


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope: commit on success, roll back on failure, always close."""
    session = session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_session() -> Iterator[Session]:
    """FastAPI dependency.

    Yields a session per request and guarantees it is returned to the pool afterwards,
    which is what keeps a 20-connection pool from leaking under load.
    """
    with session_scope() as session:
        yield session


def healthcheck() -> dict:
    """Report pool state -- useful when diagnosing 'the Studio feels slow'."""
    engine = get_engine()
    pool = engine.pool
    with engine.connect() as conn:
        version = conn.execute(text("SELECT VERSION()")).scalar()
    return {
        "connected": True,
        "server_version": version,
        "database": settings.db_name,
        "host": f"{settings.db_host}:{settings.db_port}",
        "pool_size": getattr(pool, "size", lambda: None)(),
        "checked_out": getattr(pool, "checkedout", lambda: None)(),
        "overflow": getattr(pool, "overflow", lambda: None)(),
    }


def dispose() -> None:
    global _engine, _SessionFactory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionFactory = None
