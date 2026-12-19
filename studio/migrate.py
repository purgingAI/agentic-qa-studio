"""One-time import of existing filesystem data into MySQL.

Copies every test case the filesystem store can see -- both suites, both layouts -- and
every ``reports/*/report.json`` into the database, then records a marker in
``app_settings`` so it never runs twice.

Cases are read through ``store_fs.TestCaseStore`` rather than by walking the tree here.
That is deliberate: this module used to do its own walk, and the walk fell behind the
layout without anyone noticing, because a migration that imports nothing looks exactly like
a migration that has already run.

It is idempotent regardless of that marker: test cases match on ``folder`` and runs on
``run_id``, so a re-run updates rather than duplicating. The marker exists to keep startup
fast, not to guarantee correctness.

Nothing is deleted. The YAML files stay exactly where they are, so switching back to the
filesystem backend loses nothing.

Run it explicitly with::

    .\\run.ps1 migrate
"""
from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import yaml
from sqlalchemy import select

from studio.db import session_scope
from studio.models import AppSetting, Run, RunStep, RunTest
from studio.models import TestCase as TestCaseRow
from studio.models import TestCaseTag
from studio.testcase import REPORTS_DIR, TESTS_DIR, TestCase, slugify

log = logging.getLogger("studio.migrate")

MARKER = "filesystem_import_completed_at"


def _dt(epoch: float | None) -> datetime | None:
    """Epoch seconds -> naive UTC datetime, which is what the columns store."""
    if not epoch:
        return None
    try:
        return datetime.fromtimestamp(float(epoch), tz=timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OSError):
        return None


def _parse_stamp(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except (TypeError, ValueError):
            continue
    return None


def _split_data_uri(value: str | None) -> tuple[bytes | None, str | None]:
    """'data:image/jpeg;base64,AAAA' -> (raw bytes, 'image/jpeg').

    Storing the decoded bytes rather than the base64 text saves about a third of the space;
    the report re-encodes when it renders.
    """
    if not value or not isinstance(value, str) or "base64," not in value:
        return None, None
    header, _, payload = value.partition("base64,")
    mime = header[5:].rstrip(";") if header.startswith("data:") else "image/jpeg"
    try:
        return base64.b64decode(payload), mime
    except Exception:
        return None, None


# ------------------------------------------------------------------ test cases


def _row_values(case: TestCase, folder_path: Path | None) -> dict:
    """The column values a case maps onto, as plain data.

    Separated from the writing so it can be checked without a database, which is how this
    was verified: run it over every case the store finds and read what would be inserted.
    A migration nobody can inspect until MySQL is up is a migration nobody checks.
    """
    # A missing created_at is repaired from the folder's own mtime rather than invented:
    # TC_001 was seeded by hand and carries an empty string.
    created_at = _parse_stamp(case.created_at)
    if created_at is None and folder_path is not None and folder_path.exists():
        created_at = _dt(folder_path.stat().st_mtime)
    created_at = created_at or datetime.utcnow()

    code_name = Path(case.code_path).name if case.code_path else None

    return {
        "tc_id": case.id,
        "name": case.name,
        "description": (case.description or "").strip(),
        "prompt": (case.prompt or "").strip(),
        "module": case.module or "Cross-cutting",
        "priority": case.priority or "P2",
        "status": case.status or ("generated" if code_name else "draft"),
        "author": case.author or "",
        "requirement": case.requirement or "",
        "preconditions": list(case.preconditions or []),
        "expected": list(case.expected or []),
        "code_filename": code_name,
        "created_at": created_at,
        "updated_at": _parse_stamp(case.updated_at) or created_at,
        "tags": list(dict.fromkeys(str(t) for t in (case.tags or []))),
    }


def import_test_cases(tests_dir: Path = TESTS_DIR) -> dict:
    """Copy every case the filesystem store can see into the database.

    Reading through the store rather than walking the tree here, and that is the whole
    point of this function's shape. The walk it used to do had drifted into being wrong in
    three separate ways at once: it handled only the flat legacy layout so it imported
    nothing from the current tree, it keyed rows by the bare folder name while the reader
    needs the module-qualified key, and it looked only under tests/ so every Playwright-only
    case was invisible to it.

    None of those are hard to fix in a second scanner. The point is not to have a second
    scanner: the store is what the app itself reads with when there is no database, so
    importing through it means the two backends see the same cases by construction.
    """
    from studio.store_fs import TestCaseStore as FilesystemStore

    created = updated = skipped = 0
    if not tests_dir.exists():
        return {"created": 0, "updated": 0, "skipped": 0}

    source = FilesystemStore(tests_dir)
    cases = source.list()

    with session_scope() as session:
        for case in cases:
            if not case.folder:
                skipped += 1
                continue

            try:
                folder_path = source.path_of(case.folder)
            except ValueError:
                folder_path = None

            values = _row_values(case, folder_path)
            tags = values.pop("tags")

            row = session.scalars(
                select(TestCaseRow).where(TestCaseRow.folder == case.folder)
            ).first()
            is_new = row is None
            if is_new:
                row = TestCaseRow(folder=case.folder)
                session.add(row)

            for column, value in values.items():
                setattr(row, column, value)

            row.tags.clear()
            session.flush()
            row.tags = [TestCaseTag(tag=t) for t in tags]

            created += int(is_new)
            updated += int(not is_new)

    return {"created": created, "updated": updated, "skipped": skipped}


# ------------------------------------------------------------------------ runs


def import_runs(reports_dir: Path = REPORTS_DIR) -> dict:
    created = updated = skipped = steps_total = 0
    if not reports_dir.exists():
        return {"created": 0, "updated": 0, "skipped": 0, "steps": 0}

    with session_scope() as session:
        cases = {
            row.folder: row.id
            for row in session.scalars(select(TestCaseRow)).all()
        }

        for folder in sorted(p for p in reports_dir.iterdir() if p.is_dir()):
            report = folder / "report.json"
            if not report.exists():
                skipped += 1
                continue
            try:
                data = json.loads(report.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                skipped += 1
                continue

            run_id = str(data.get("run_id") or folder.name)
            summary = data.get("summary") or {}
            env = data.get("environment") or {}

            run = session.scalars(select(Run).where(Run.run_id == run_id)).first()
            is_new = run is None
            if is_new:
                run = Run(run_id=run_id)
                session.add(run)
            else:
                # Re-import replaces the children rather than duplicating them.
                for existing in list(run.tests):
                    session.delete(existing)
                session.flush()

            run.started_at = _dt(data.get("started_at")) or datetime.utcnow()
            run.finished_at = _dt(data.get("finished_at"))
            run.duration_s = data.get("duration")
            run.exit_code = data.get("exit_status")
            run.total = int(summary.get("total") or 0)
            run.passed = int(summary.get("passed") or 0)
            run.failed = int(summary.get("failed") or 0)
            run.errored = int(summary.get("error") or 0)
            run.skipped = int(summary.get("skipped") or 0)
            run.pass_rate = float(summary.get("pass_rate") or 0)
            run.status = "passed" if run.total and run.failed + run.errored == 0 else (
                "failed" if run.total else "error"
            )
            run.trigger = "imported"
            run.env_name = env.get("env")
            run.base_url = env.get("target")
            run.api_url = env.get("api")
            run.browser = env.get("browser")
            run.headless = bool(env.get("headless")) if env.get("headless") is not None else None
            run.slow_mo_ms = env.get("slow_mo_ms")
            run.python_version = env.get("python")
            run.platform = env.get("platform")
            run.machine = env.get("machine")
            run.report_dir = folder.name
            session.flush()

            for test in data.get("tests") or []:
                folder_name = test.get("folder") or ""
                rt = RunTest(
                    run_pk=run.id,
                    test_case_id=cases.get(folder_name),
                    tc_id=test.get("id"),
                    name=test.get("name"),
                    module=test.get("module"),
                    priority=test.get("priority"),
                    description=test.get("description"),
                    prompt=test.get("prompt"),
                    requirement=test.get("requirement"),
                    preconditions=test.get("preconditions") or [],
                    expected=test.get("expected") or [],
                    nodeid=test.get("nodeid") or f"{folder_name}::unknown",
                    folder=folder_name,
                    outcome=test.get("outcome") or "pending",
                    duration_s=test.get("duration"),
                    error=test.get("error"),
                    console_errors=test.get("console_errors") or [],
                    logs=test.get("logs") or [],
                )
                session.add(rt)
                session.flush()

                for step in test.get("steps") or []:
                    blob, mime = _split_data_uri(step.get("screenshot"))
                    session.add(
                        RunStep(
                            run_test_id=rt.id,
                            idx=int(step.get("index") or 0),
                            title=(step.get("title") or "")[:512],
                            status=step.get("status") or "passed",
                            duration_s=step.get("duration"),
                            url=(step.get("url") or "")[:1024] or None,
                            detail=step.get("detail"),
                            error=step.get("error"),
                            screenshot=blob,
                            screenshot_mime=mime,
                        )
                    )
                    steps_total += 1

            created += int(is_new)
            updated += int(not is_new)

    return {"created": created, "updated": updated, "skipped": skipped, "steps": steps_total}


# ----------------------------------------------------------------------- entry


def already_done() -> bool:
    with session_scope() as session:
        row = session.get(AppSetting, MARKER)
        return row is not None


def run_import(force: bool = False) -> dict:
    """Import everything on disk. Returns a summary of what moved."""
    if already_done() and not force:
        return {"skipped": True, "reason": "already imported"}

    cases = import_test_cases()
    runs = import_runs()

    with session_scope() as session:
        row = session.get(AppSetting, MARKER)
        stamp = datetime.utcnow().isoformat(timespec="seconds")
        if row is None:
            session.add(AppSetting(key=MARKER, value=stamp))
        else:
            row.value = stamp

    result = {"skipped": False, "test_cases": cases, "runs": runs}
    log.info("filesystem import complete: %s", result)
    return result


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    from studio.db import init_db

    init_db()
    result = run_import(force="--force" in __import__("sys").argv)

    if result.get("skipped"):
        print("Import already completed previously. Use --force to run it again.")
        return 0

    tc, runs = result["test_cases"], result["runs"]
    print()
    print("  Filesystem -> MySQL import complete")
    print(f"    test cases : {tc['created']} created, {tc['updated']} updated, "
          f"{tc['skipped']} skipped")
    print(f"    runs       : {runs['created']} created, {runs['updated']} updated, "
          f"{runs['skipped']} skipped")
    print(f"    steps      : {runs['steps']} imported (screenshots included)")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
