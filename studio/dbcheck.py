"""Diagnose the database connection.

    .\\run.ps1 dbcheck

Prints exactly what the app will do at startup, so a connection problem is obvious before
launching the Studio rather than after.
"""
from __future__ import annotations

import socket
import sys

from framework.config import settings


def main() -> int:
    print()
    print("  OpenWallet Test Studio -- database check")
    print("  " + "-" * 52)
    print(f"  host          : {settings.db_host}:{settings.db_port}")
    print(f"  user          : {settings.db_user}")
    print(f"  password      : {'(set)' if settings.db_password else '(empty)'}")
    print(f"  schema        : {settings.db_name}")
    print(f"  pool size     : {settings.db_pool_size} (+{settings.db_max_overflow} overflow)")
    print(f"  backend mode  : {__import__('os').getenv('STORAGE_BACKEND', 'auto')}")
    print()

    # Step 1: is anything even listening? This separates "no server" from "bad credentials".
    sock = socket.socket()
    sock.settimeout(4)
    try:
        sock.connect((settings.db_host, settings.db_port))
        print(f"  [ok]   TCP {settings.db_host}:{settings.db_port} is accepting connections")
    except OSError as exc:
        print(f"  [FAIL] nothing is listening on {settings.db_host}:{settings.db_port}")
        print(f"         {exc}")
        print()
        print("  Most likely cause: MySQL *Server* is not installed or not running.")
        print("  MySQL Workbench is only a GUI client -- it does not include a server.")
        print()
        print("    winget install Oracle.MySQL")
        print("    Get-Service *mysql*            # confirm it exists and is Running")
        print("    Start-Service MySQL80          # if it is stopped")
        print()
        return 1
    finally:
        sock.close()

    # Step 2: can we authenticate and create the schema?
    try:
        from studio.db import healthcheck, init_db

        init_db()
        print(f"  [ok]   schema '{settings.db_name}' and all tables are present")
        info = healthcheck()
        print(f"  [ok]   MySQL {info['server_version']}")
        print(f"         pool size={info['pool_size']} checked_out={info['checked_out']}")
    except Exception as exc:
        print(f"  [FAIL] connected to the port, but the database call failed")
        print(f"         {type(exc).__name__}: {exc}")
        return 1

    # Step 3: what is actually stored?
    try:
        from sqlalchemy import func, select

        from studio.db import session_scope
        from studio.models import Run, RunStep, RunTest, TestCase

        with session_scope() as session:
            counts = {
                "test_cases": session.scalar(select(func.count()).select_from(TestCase)),
                "runs": session.scalar(select(func.count()).select_from(Run)),
                "run_tests": session.scalar(select(func.count()).select_from(RunTest)),
                "run_steps": session.scalar(select(func.count()).select_from(RunStep)),
            }
        print()
        print("  rows:")
        for name, count in counts.items():
            print(f"    {name:<12} {count}")
        if not counts["test_cases"]:
            print()
            print("  The database is empty. Import what is on disk with:")
            print("    .\\run.ps1 migrate")
    except Exception as exc:
        print(f"  [warn] could not count rows: {exc}")

    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
