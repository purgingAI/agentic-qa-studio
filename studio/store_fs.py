"""Filesystem storage backend -- test cases as folders of YAML.

This was the original design and remains the fallback when MySQL is not reachable, so the
Studio still starts and works on a machine with no database server. It is also what makes
a test case folder self-describing: copy the folder somewhere and the metadata travels
with it.
"""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from typing import Any

import yaml

from studio.testcase import (  # noqa: F401
    engines_with_code,  # noqa: F401  (re-exported for callers)
    MODULES, PRIORITIES, REPORTS_DIR, ROOT, STATUSES, SUITE_ROOTS, TESTS_DIR, TestCase,
    module_slug, scenarios_for, slugify,
)


class TestCaseStore:
    backend = "filesystem"

    def __init__(self, tests_dir: Path = TESTS_DIR):
        self.tests_dir = tests_dir
        self.tests_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ read

    def _roots(self) -> list[Path]:
        """Every suite root to read from, the primary one first.

        The primary root is where new cases are written. The others are read-only as far as
        this store is concerned: a case that exists in both is described by the primary
        one's testcase.yaml, and one that exists only elsewhere is still listed.
        """
        roots = [self.tests_dir]
        for root in SUITE_ROOTS.values():
            if root.exists() and root not in roots:
                roots.append(root)
        return roots

    def _folders(self) -> list[Path]:
        """Every test case directory, across every suite, grouped by module.

        The layout is ``<suite>/<module_slug>/TC_0NN_<slug>/``, so a case is identified by a
        two-segment key such as ``store_list/TC_010_assign_control_state`` -- the same key
        whichever suite it lives in, which is what lets one row in the app stand for a case
        that exists on both engines. Flat folders left over from the original layout are
        still picked up, so nothing breaks while cases are being moved.

        Searching every root rather than only the Selenium one, because five cases exist
        solely on the Playwright side and the app simply did not show them. Among them is
        the test that pins a live accessibility defect, which is the last case anyone should
        have to go to the filesystem to find.
        """
        found: list[Path] = []
        seen: set[str] = set()

        def offer(folder: Path) -> None:
            key = self._key(folder)
            if key not in seen:
                seen.add(key)
                found.append(folder)

        for root in self._roots():
            for entry in sorted(root.iterdir()):
                if not entry.is_dir() or entry.name.startswith((".", "__")):
                    continue
                if (entry / "testcase.yaml").exists():
                    offer(entry)             # legacy flat layout
                    continue
                for child in sorted(entry.iterdir()):
                    if child.is_dir() and (child / "testcase.yaml").exists():
                        offer(child)         # module/case layout
        return found

    def _root_of(self, folder: Path) -> Path:
        """Which suite root this folder sits under."""
        for root in self._roots():
            try:
                folder.relative_to(root)
                return root
            except ValueError:
                continue
        return self.tests_dir

    def _key(self, folder: Path) -> str:
        """The folder key used by the API and the database: POSIX-style, relative.

        Relative to the folder's OWN suite root, so the same case has one key whichever
        engine it was found under.
        """
        return folder.relative_to(self._root_of(folder)).as_posix()

    @staticmethod
    def _code_file(folder: Path) -> Path | None:
        candidates = sorted(folder.glob("test_*.py"))
        return candidates[0] if candidates else None

    def _load_folder(self, folder: Path) -> TestCase | None:
        meta_path = folder / "testcase.yaml"
        if not meta_path.exists():
            return None
        try:
            raw = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            return None

        code = self._code_file(folder)
        tags = raw.get("tags") or raw.get("type") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]

        case = TestCase(
            id=str(raw.get("id") or folder.name.split("_")[0]),
            name=str(raw.get("name") or raw.get("title") or folder.name),
            description=str(raw.get("description") or "").strip(),
            prompt=str(raw.get("prompt") or "").strip(),
            module=str(raw.get("module") or "Cross-cutting"),
            priority=str(raw.get("priority") or "P2"),
            tags=[str(t) for t in tags],
            author=str(raw.get("author") or ""),
            requirement=str(raw.get("requirement") or ""),
            preconditions=list(raw.get("preconditions") or []),
            expected=list(raw.get("expected") or []),
            status=str(raw.get("status") or ("generated" if code else "draft")),
            created_at=str(raw.get("created_at") or ""),
            updated_at=str(raw.get("updated_at") or ""),
            last_run_at=str(raw.get("last_run_at") or ""),
            last_outcome=str(raw.get("last_outcome") or ""),
        )
        case.folder = self._key(folder)
        case.has_code = code is not None
        case.code_path = str(code.relative_to(ROOT)) if code else ""
        # Named against the suite this folder actually lives in. It used to say "tests/"
        # for everything, which pointed at a Selenium path for a case that only exists on
        # the Playwright side.
        suite = self._root_of(folder).name
        case.nodeid = f"{suite}/{self._key(folder)}" if code else ""
        case.engines = engines_with_code(self._key(folder))
        case.scenarios = scenarios_for(self._key(folder))
        return case

    def list(self) -> list[TestCase]:
        cases = [c for c in (self._load_folder(f) for f in self._folders()) if c]
        return sorted(cases, key=lambda c: (c.id, c.name))

    def path_of(self, folder: str) -> Path:
        """Where this case's folder actually is, whichever suite holds it.

        Public because the MySQL migration needs it: a case with no created_at in its YAML
        has the folder's own mtime used instead, and that requires the path rather than the
        key.
        """
        return self._safe_folder(folder)

    def get(self, folder: str) -> TestCase | None:
        path = self._safe_folder(folder)
        return self._load_folder(path) if path.exists() else None

    def code(self, folder: str) -> str:
        path = self._safe_folder(folder)
        code = self._code_file(path) if path.exists() else None
        return code.read_text(encoding="utf-8") if code else ""

    def next_id(self) -> str:
        highest = 0
        for case in self.list():
            match = re.search(r"(\d+)", case.id or "")
            if match:
                highest = max(highest, int(match.group(1)))
        return f"TC_{highest + 1:03d}"

    def counts_by_module(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for case in self.list():
            counts[case.module] = counts.get(case.module, 0) + 1
        return counts

    # ----------------------------------------------------------------- write

    def _safe_folder(self, folder: str, *, for_writing: bool = False) -> Path:
        """Resolve a folder key to a path, refusing anything that escapes a suite root.

        Reading looks through every suite, so a Playwright-only case can be opened; writing
        resolves against the primary root only, so authoring in the app puts a new case
        where new cases go rather than wherever it happened to be found.
        """
        roots = [self.tests_dir] if for_writing else self._roots()
        first: Path | None = None
        for root in roots:
            candidate = (root / folder).resolve()
            if not str(candidate).startswith(str(root.resolve())):
                raise ValueError(
                    f"Refusing to touch a path outside the test suites: {folder!r}")
            first = first or candidate
            if candidate.exists():
                return candidate
        return first if first is not None else (self.tests_dir / folder).resolve()

    def create(self, case: TestCase) -> TestCase:
        case.id = case.id or self.next_id()
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        case.created_at = case.created_at or stamp
        case.updated_at = stamp
        case.status = case.status or "draft"

        folder_name = f"{module_slug(case.module)}/{case.id}_{slugify(case.name)}"
        folder = self._safe_folder(folder_name, for_writing=True)
        if folder.exists():
            raise FileExistsError(f"A test case folder named {folder_name!r} already exists")
        folder.mkdir(parents=True)

        self._write_yaml(folder, case)
        (folder / "README.md").write_text(
            f"# {case.id} -- {case.name}\n\n{case.description}\n\n"
            "## Prompt\n\n```\n" + case.prompt + "\n```\n",
            encoding="utf-8",
        )
        case.folder = self._key(folder)
        case.has_code = False
        return case

    def update(self, folder: str, changes: dict[str, Any]) -> TestCase:
        path = self._safe_folder(folder)
        existing = self._load_folder(path)
        if existing is None:
            raise FileNotFoundError(f"No test case in folder {folder!r}")

        for key, value in changes.items():
            if hasattr(existing, key) and key not in (
                "id", "folder", "has_code", "code_path", "nodeid"
            ):
                setattr(existing, key, value)
        existing.updated_at = time.strftime("%Y-%m-%d %H:%M:%S")
        self._write_yaml(path, existing)
        return self._load_folder(path) or existing

    def write_code(self, folder: str, code: str, filename: str | None = None) -> Path:
        path = self._safe_folder(folder)
        if not path.exists():
            raise FileNotFoundError(f"No test case in folder {folder!r}")
        if filename is None:
            filename = f"test_{slugify(folder)}.py"
        if not filename.startswith("test_") or not filename.endswith(".py"):
            raise ValueError("Test files must be named test_*.py for pytest to collect them")
        target = path / filename
        target.write_text(code, encoding="utf-8")
        self.update(folder, {"status": "generated"})
        return target

    def delete(self, folder: str) -> None:
        path = self._safe_folder(folder)
        if path.exists():
            shutil.rmtree(path)

    @staticmethod
    def _write_yaml(folder: Path, case: TestCase) -> None:
        text = yaml.safe_dump(
            case.to_yaml_dict(), sort_keys=False, allow_unicode=True,
            default_flow_style=False, width=95,
        )
        (folder / "testcase.yaml").write_text(text, encoding="utf-8")

    # --------------------------------------------------------------- history

    def mark_results(self, results: dict[str, str]) -> None:
        for folder, outcome in results.items():
            try:
                path = self._safe_folder(folder)
                if not path.exists():
                    continue
                case = self._load_folder(path)
                if case is None:
                    continue
                case.status = "passing" if outcome == "passed" else "broken"
                case.last_outcome = outcome
                case.last_run_at = time.strftime("%Y-%m-%d %H:%M:%S")
                # updated_at deliberately untouched: it means "last edited", not "last run".
                self._write_yaml(path, case)
            except (ValueError, OSError):
                continue


store = TestCaseStore()
