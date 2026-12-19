"""Shared vocabulary for test cases.

Both storage backends -- MySQL and the filesystem -- speak in these types, so the API
layer never has to know which one is active.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# One definition of what a scenario is and how it is titled, shared with both reports.
# Re-exported here because the Studio's callers have always imported their vocabulary from
# this module, and because studio may import framework but never the other way round.
from framework.reporting.scenarios import (  # noqa: F401
    SCENARIO_MARKERS, humanise, scenarios_in,
)

ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = ROOT / "tests"
REPORTS_DIR = ROOT / "reports"

#: The two engines, and the folder each keeps its tests in.
#:
#: A test case is one case whichever engine runs it, and both suites use the SAME folder
#: key for it -- store_list/TC_003_store_list_filter exists under tests/ and under
#: tests_pw/. So the engine is a property of a RUN rather than of a case, and the Studio
#: lists each case once rather than twice. Listing them twice would show a reviewer two
#: TC_003 rows and leave them working out which is which.
SUITE_ROOTS = {
    "playwright": ROOT / "tests_pw",
}

#: The engine a run uses, and now the only one.
#:
#: There were two. Selenium came first and Playwright was grown beside it so the project
#: was never left with neither a working suite nor a finished new one. That migration is
#: done: Playwright held 65 cases and 269 checks to Selenium's 27 and 27, covered every
#: case Selenium had, and was the only engine with the partner portal at all.
#:
#: Worth recording because it was the live risk rather than an untidiness: this DEFAULTED
#: to "selenium". A run started from the Studio without choosing an engine got 27 checks of
#: the 269 that exist, and no partner coverage, with nothing on screen saying so.
DEFAULT_ENGINE = "playwright"

ENGINE_LABELS = {
    "playwright": "Playwright",
}


def suite_root(engine: str | None = None) -> Path:
    """Where the tests live. The argument is kept for callers that still pass one."""
    return SUITE_ROOTS.get((engine or DEFAULT_ENGINE).strip().lower(),
                           SUITE_ROOTS[DEFAULT_ENGINE])


def engine_name(engine: str | None = None) -> str:
    """The engine key, normalised.

    Anything unrecognised becomes the default, which is what makes retiring an engine safe:
    a run saved last week still says "selenium", and it should run on Playwright rather
    than raise in the middle of the Studio.
    """
    key = (engine or DEFAULT_ENGINE).strip().lower()
    return key if key in SUITE_ROOTS else DEFAULT_ENGINE


def engines_with_code(folder: str) -> list[str]:
    """Which engines actually have a runnable test for this case folder.

    Read from disk rather than recorded, because it changes every time a case is
    converted and nothing would remember to update a column. It is what lets the Studio
    show migration progress honestly: a case is on Playwright when a Playwright test for
    it exists, not when someone says it is.
    """
    found = []
    for key, root in SUITE_ROOTS.items():
        directory = root / (folder or "")
        if directory.is_dir() and any(directory.glob("test_*.py")):
            found.append(key)
    return found

def scenarios_for(folder: str) -> list[dict]:
    """Every scenario in this case, merged across the engines that implement it.

    Merged by function name rather than concatenated: a scenario written for both engines is
    one scenario, and counting it twice would inflate the coverage figure this whole feature
    exists to report accurately. Each entry carries the engines it was found in, so a
    scenario that exists on only one side is visible as exactly that rather than hidden
    inside a total.

    Where both engines have the same function, the one with the fuller description wins --
    the engines drift as cases are converted, and the better-documented version is the one
    worth showing.
    """
    merged: dict[str, dict] = {}
    for engine, root in SUITE_ROOTS.items():
        directory = root / (folder or "")
        if not directory.is_dir():
            continue
        for code_file in sorted(directory.glob("test_*.py")):
            for scenario in scenarios_in(code_file):
                existing = merged.get(scenario["function"])
                if existing is None:
                    merged[scenario["function"]] = dict(scenario, engines=[engine])
                    continue
                existing["engines"].append(engine)
                # Keep whichever version says more about itself.
                if len(scenario["summary"]) > len(existing["summary"]):
                    existing["summary"] = scenario["summary"]
                if len(scenario["steps"]) > len(existing["steps"]):
                    existing["steps"] = scenario["steps"]
                for note in scenario["notes"]:
                    if note not in existing["notes"]:
                        existing["notes"].append(note)
                existing["notes"].sort()
                # One engine may parametrise a scenario the other runs once. Take the
                # fuller description of what varies, and let unknown beat any number --
                # if either engine computes its cases, the total is not knowable here.
                if len(scenario["varies_by"]) > len(existing["varies_by"]):
                    existing["varies_by"] = scenario["varies_by"]
                    existing["values"] = scenario["values"]
                if scenario["runs"] is None or existing["runs"] is None:
                    existing["runs"] = None
                else:
                    existing["runs"] = max(existing["runs"], scenario["runs"])
    return list(merged.values())


MODULES = [
    "Authentication", "Dashboard", "Transactions", "Settlements", "Payouts",
    "Store List", "Manage Approvals", "VAT", "Notifications",
    "Business Overview", "Knowledge Hub", "Support", "User Management", "Cross-cutting",
    # The Partner portal is a different product reached through the same URL: a partner
    # signs in with their own credentials and lands on #/partner/..., with merchants,
    # commissions and a company profile instead of transactions and stores. Its own
    # module so that a reader of the Studio is never left wondering which portal a case
    # belongs to.
    "Partner",
]

PRIORITIES = ["P1", "P2", "P3"]

STATUSES = {
    "draft": "Prompt written, code not generated yet",
    "generated": "Code exists and is runnable",
    "passing": "Last run passed",
    "broken": "Last run failed",
}

_SLUG_STRIP = re.compile(r"[^a-z0-9]+")


def slugify(value: str, limit: int = 46) -> str:
    slug = _SLUG_STRIP.sub("_", (value or "").lower()).strip("_")
    return (slug[:limit].rstrip("_")) or "untitled"


#: Module name -> folder name under tests/. Fixed rather than derived, so renaming a
#: module label in the UI can never silently move every test case on disk.
MODULE_SLUGS = {
    "Authentication": "authentication",
    "Dashboard": "dashboard",
    "Transactions": "transactions",
    "Settlements": "settlements",
    "Payouts": "payouts",
    "Store List": "store_list",
    "Manage Approvals": "manage_approvals",
    "VAT": "vat",
    "Notifications": "notifications",
    "Business Overview": "business_overview",
    "Knowledge Hub": "knowledge_hub",
    "Support": "support",
    "User Management": "user_management",
    "Cross-cutting": "cross_module",
}


def module_slug(module: str) -> str:
    """Folder name for a module. Unknown modules fall back to a slug of their name."""
    return MODULE_SLUGS.get((module or "").strip(), slugify(module or "cross_module", 40))


@dataclass
class TestCase:
    """Plain transfer object handed to the API layer.

    Deliberately not a SQLAlchemy row: a detached ORM object escaping its session raises
    on the next attribute access, and this travels well beyond any session.
    """

    id: str
    name: str
    description: str = ""
    prompt: str = ""
    module: str = "Cross-cutting"
    priority: str = "P2"
    tags: list[str] = field(default_factory=list)
    author: str = ""
    requirement: str = ""
    preconditions: list[str] = field(default_factory=list)
    expected: list[str] = field(default_factory=list)
    status: str = "draft"
    created_at: str = ""
    updated_at: str = ""
    last_run_at: str = ""
    last_outcome: str = ""

    folder: str = ""
    has_code: bool = False
    code_path: str = ""
    nodeid: str = ""
    #: Engines that have a runnable test for this case, e.g. ["selenium",
    #: "playwright"]. Derived from disk on every read.
    engines: list[str] = field(default_factory=list)

    #: The individual scenarios inside this case -- one per test function. A case is a
    #: feature area and almost every one holds several, so a count of cases understates
    #: what is covered by a factor of three or four. Derived from the source on every read.
    scenarios: list[dict] = field(default_factory=list)

    def to_yaml_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "module": self.module,
            "priority": self.priority,
            "tags": self.tags,
            "author": self.author,
            "requirement": self.requirement,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "description": self.description,
            "prompt": self.prompt,
            "preconditions": self.preconditions,
            "expected": self.expected,
        }

    def to_dict(self) -> dict[str, Any]:
        data = self.to_yaml_dict()
        data.update(
            {
                "last_run_at": self.last_run_at,
                "last_outcome": self.last_outcome,
                "folder": self.folder,
                "has_code": self.has_code,
                "code_path": self.code_path,
                "nodeid": self.nodeid,
                "engines": self.engines,
                "scenarios": self.scenarios,
                "scenario_count": len(self.scenarios),
            }
        )
        return data
