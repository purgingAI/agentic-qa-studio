"""Test case repository -- MySQL for the data, the filesystem for the code.

The split, and why it is not a compromise
----------------------------------------
All test case *metadata* lives in MySQL: name, description, prompt, module, priority,
tags, preconditions, expectations, status and timestamps. So does every run and every
result.

The generated ``test_*.py`` stays on disk, because **pytest collects tests from the
filesystem**. It imports modules from paths; it cannot execute a test stored in a database
row. That is a property of the runner, not a design preference, so the code has to be on
disk for anything to run at all.

Each row therefore carries ``folder`` and ``code_filename``, which are the link between
the two halves. The DB is the source of truth for everything you can query; the folder is
the source of truth for what pytest executes.
"""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from studio.db import session_scope
from studio.models import TestCase as TestCaseRow
from studio.models import TestCaseTag, utcnow
from studio.testcase import (  # noqa: F401  (re-exported for callers)
    MODULES, PRIORITIES, REPORTS_DIR, ROOT, STATUSES, SUITE_ROOTS, TESTS_DIR, TestCase,
    engines_with_code, scenarios_for, slugify,
)

def _suite_roots() -> list[Path]:
    """Every suite root, the Selenium one first."""
    roots = [TESTS_DIR]
    for root in SUITE_ROOTS.values():
        if root not in roots:
            roots.append(root)
    return roots


def _code_file(folder: str, filename: str | None) -> Path | None:
    """This case's code, in whichever suite holds it.

    Searched across suites rather than in the Selenium root alone: five cases exist only on
    the Playwright side, and looking in one place reported them as having no code at all.
    """
    for root in _suite_roots():
        directory = root / folder
        if not directory.is_dir():
            continue
        if filename:
            candidate = directory / filename
            if candidate.exists():
                return candidate
        files = sorted(directory.glob("test_*.py"))
        if files:
            return files[0]
    return None


def _suite_of(path: Path | None) -> str:
    """The suite directory name a code file sits under, for building a nodeid."""
    if path is None:
        return TESTS_DIR.name
    for root in _suite_roots():
        try:
            path.relative_to(root)
            return root.name
        except ValueError:
            continue
    return TESTS_DIR.name


def _to_dto(row: TestCaseRow) -> TestCase:
    code = _code_file(row.folder, row.code_filename)
    return TestCase(
        id=row.tc_id,
        name=row.name,
        description=row.description or "",
        prompt=row.prompt or "",
        module=row.module,
        priority=row.priority,
        tags=sorted(t.tag for t in row.tags),
        author=row.author or "",
        requirement=row.requirement or "",
        preconditions=list(row.preconditions or []),
        expected=list(row.expected or []),
        status=row.status,
        created_at=_iso(row.created_at),
        updated_at=_iso(row.updated_at),
        last_run_at=_iso(row.last_run_at),
        last_outcome=row.last_outcome or "",
        folder=row.folder,
        has_code=code is not None,
        code_path=str(code.relative_to(ROOT)) if code else "",
        # Named after the suite the code was found in, not always "tests".
        nodeid=f"{_suite_of(code)}/{row.folder}" if code else "",
        engines=engines_with_code(row.folder),
        # Read from the source on every load, same as the engines. A scenario list
        # stored in a column would be stale the first time anybody edits a test.
        scenarios=scenarios_for(row.folder),
    )


class TestCaseStore:
    """All reads and writes go through a short-lived session from the pool."""

    def __init__(self, tests_dir: Path = TESTS_DIR):
        self.tests_dir = tests_dir
        self.tests_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ read

    def list(self) -> list[TestCase]:
        with session_scope() as session:
            rows = session.scalars(
                select(TestCaseRow).order_by(TestCaseRow.tc_id, TestCaseRow.name)
            ).all()
            return [_to_dto(r) for r in rows]

    def get(self, folder: str) -> TestCase | None:
        with session_scope() as session:
            row = self._row_by_folder(session, folder)
            return _to_dto(row) if row else None

    @staticmethod
    def _row_by_folder(session: Session, folder: str) -> TestCaseRow | None:
        return session.scalars(
            select(TestCaseRow).where(TestCaseRow.folder == folder)
        ).first()

    def code(self, folder: str) -> str:
        with session_scope() as session:
            row = self._row_by_folder(session, folder)
            filename = row.code_filename if row else None
        path = _code_file(folder, filename)
        return path.read_text(encoding="utf-8") if path else ""

    def next_id(self) -> str:
        with session_scope() as session:
            ids = session.scalars(select(TestCaseRow.tc_id)).all()
        highest = 0
        for value in ids:
            match = re.search(r"(\d+)", value or "")
            if match:
                highest = max(highest, int(match.group(1)))
        return f"TC_{highest + 1:03d}"

    # ----------------------------------------------------------------- write

    def _safe_folder(self, folder: str) -> Path:
        candidate = (self.tests_dir / folder).resolve()
        if not str(candidate).startswith(str(self.tests_dir.resolve())):
            raise ValueError(f"Refusing to touch a path outside tests/: {folder!r}")
        return candidate

    def create(self, case: TestCase) -> TestCase:
        tc_id = case.id or self.next_id()
        folder_name = f"{tc_id}_{slugify(case.name)}"
        directory = self._safe_folder(folder_name)

        with session_scope() as session:
            clash = session.scalars(
                select(TestCaseRow).where(
                    (TestCaseRow.folder == folder_name) | (TestCaseRow.tc_id == tc_id)
                )
            ).first()
            if clash or directory.exists():
                raise FileExistsError(
                    f"A test case with id {tc_id!r} or folder {folder_name!r} already exists"
                )

            row = TestCaseRow(
                tc_id=tc_id,
                folder=folder_name,
                name=case.name,
                description=case.description,
                prompt=case.prompt,
                module=case.module,
                priority=case.priority,
                status=case.status or "draft",
                author=case.author,
                requirement=case.requirement,
                preconditions=list(case.preconditions or []),
                expected=list(case.expected or []),
            )
            row.tags = [TestCaseTag(tag=t) for t in dict.fromkeys(case.tags or [])]
            session.add(row)
            session.flush()

            # The folder is created only after the row inserts cleanly, so a rejected
            # insert cannot leave an orphan directory behind.
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "README.md").write_text(
                f"# {tc_id} -- {case.name}\n\n{case.description}\n\n"
                "## Prompt\n\n```\n" + (case.prompt or "") + "\n```\n\n"
                "_Metadata for this test case lives in MySQL. This folder holds the "
                "generated Python, because pytest collects tests from disk._\n",
                encoding="utf-8",
            )
            session.refresh(row)
            return _to_dto(row)

    def update(self, folder: str, changes: dict[str, Any]) -> TestCase:
        with session_scope() as session:
            row = self._row_by_folder(session, folder)
            if row is None:
                raise FileNotFoundError(f"No test case in folder {folder!r}")

            for key in ("name", "description", "prompt", "module", "priority",
                        "author", "requirement", "status"):
                if key in changes and changes[key] is not None:
                    setattr(row, key, changes[key])

            for key in ("preconditions", "expected"):
                if key in changes and changes[key] is not None:
                    setattr(row, key, list(changes[key]))

            if changes.get("tags") is not None:
                wanted = list(dict.fromkeys(changes["tags"]))
                row.tags.clear()
                session.flush()
                row.tags = [TestCaseTag(tag=t) for t in wanted]

            session.flush()
            session.refresh(row)
            return _to_dto(row)

    def write_code(self, folder: str, code: str, filename: str | None = None) -> Path:
        directory = self._safe_folder(folder)
        with session_scope() as session:
            row = self._row_by_folder(session, folder)
            if row is None:
                raise FileNotFoundError(f"No test case in folder {folder!r}")
            if filename is None:
                filename = f"test_{slugify(folder)}.py"
            if not filename.startswith("test_") or not filename.endswith(".py"):
                raise ValueError(
                    "Test files must be named test_*.py for pytest to collect them"
                )
            directory.mkdir(parents=True, exist_ok=True)
            target = directory / filename
            target.write_text(code, encoding="utf-8")
            row.code_filename = filename
            if row.status == "draft":
                row.status = "generated"
            return target

    def delete(self, folder: str) -> None:
        directory = self._safe_folder(folder)
        with session_scope() as session:
            row = self._row_by_folder(session, folder)
            if row is not None:
                session.delete(row)
        if directory.exists():
            shutil.rmtree(directory)

    # --------------------------------------------------------------- history

    def mark_results(self, results: dict[str, str]) -> None:
        """Fold a run's outcomes back onto each test case.

        ``updated_at`` is intentionally untouched -- it means "when did I last edit this",
        and stamping it on every run made every case show the same timestamp.
        """
        if not results:
            return
        now = utcnow()
        with session_scope() as session:
            for folder, outcome in results.items():
                row = self._row_by_folder(session, folder)
                if row is None:
                    continue
                row.status = "passing" if outcome == "passed" else "broken"
                row.last_outcome = outcome
                row.last_run_at = now

    def counts_by_module(self) -> dict[str, int]:
        with session_scope() as session:
            rows = session.execute(
                select(TestCaseRow.module, func.count()).group_by(TestCaseRow.module)
            ).all()
        return {module: count for module, count in rows}


store = TestCaseStore()
