"""What actually happened to each test case, read from the reports on disk.

Why this file exists
--------------------
``TestCaseStore.mark_results`` writes an outcome into each ``testcase.yaml``, but it only
runs for runs launched *from the Studio*. A run started from the command line -- which is
how the whole suite is usually exercised -- never touches it. The result was a Test Cases
screen confidently reporting "PASSING 5, BROKEN 1" for 23 tests while the real figures were
19 passing and 4 deliberate bug-guard failures. Numbers that are wrong are worse than no
numbers: nobody can tell which of them to trust.

So status is *derived* rather than *remembered*. Every run already writes a complete
``reports/<run_id>/report.json``; that file is the record. This module reads the newest one
that mentions each test and reports what it says.

The vocabulary matters too. A test carrying ``@pytest.mark.bug_guard`` fails on purpose, to
pin a defect the product has not fixed. Calling that "broken" would make a healthy suite
look like a disaster in front of anyone reading the screen, so it gets its own state.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REPORTS_DIR = ROOT / "reports"

#: Statuses this module can report, most-attention-first. The UI colours them in this order.
KNOWN_DEFECT = "known-defect"   # failed on purpose; the PRODUCT defect it pins is present
COVERAGE_GAP = "not-covered"    # failed on purpose; WE have not written this check yet
FAILING = "failing"             # failed and was NOT expected to -- someone must look
PASSING = "passing"             # passed
NEVER_RUN = "never-run"         # has code, but no report mentions it yet
NO_CODE = "no-code"             # a scenario written down but not yet implemented

#: Scanning every report on every request would be wasteful, and there are already 42 run
#: folders after a few days of use. The cache key is the newest modification time plus how
#: many folders there are, so a new run invalidates it immediately and nothing else does.
_cache: dict[str, Any] = {"key": None, "value": {}}


def _report_dirs() -> list[Path]:
    """Run folders, newest first.

    Sorted by modification time, NOT by name. Most run ids are timestamps
    (``2026-09-08_14-56-29``) which would sort correctly, but the folder also holds
    hand-named runs from earlier development -- ``smoke_first``, ``refunds_v1``,
    ``staging_03``. Letters sort above digits, so those stale folders came out "newest" and
    a test that passed minutes ago was reported as failing from a run days old.
    """
    if not REPORTS_DIR.exists():
        return []
    dirs = [p for p in REPORTS_DIR.iterdir() if p.is_dir() and (p / "report.json").exists()]
    return sorted(dirs, key=lambda p: (p / "report.json").stat().st_mtime, reverse=True)


def _cache_key(dirs: list[Path]) -> str:
    if not dirs:
        return "0:"
    newest = (dirs[0] / "report.json").stat().st_mtime
    return f"{len(dirs)}:{newest}"


def _is_coverage_gap(test: dict) -> bool:
    """Whether this failure is ours rather than the product's.

    Kept apart from a bug guard on purpose. Both fail deliberately and neither should
    alarm anybody, but they ask different people for different things: a bug guard is
    waiting on engineering to fix something, and a coverage gap is waiting on us to finish
    writing it. Showing them as one status sends unfinished work to the wrong queue.
    """
    if test.get("coverage_gap"):
        return True
    tags = [str(t).lower() for t in (test.get("tags") or [])]
    return "coverage-gap" in tags or "coverage_gap" in tags


def _is_bug_guard(test: dict) -> bool:
    """Both spellings, because the marker says bug_guard and the yaml tag says bug-guard."""
    if test.get("bug_guard"):
        return True
    tags = [str(t).lower() for t in (test.get("tags") or [])]
    return "bug-guard" in tags or "bug_guard" in tags


def _status_for(test: dict) -> str:
    outcome = (test.get("outcome") or "").lower()
    if outcome == "passed":
        return PASSING
    if outcome in ("failed", "error"):
        # Checked before bug_guard: a gap wears its own marker and must not be absorbed
        # into the product's defect count.
        if _is_coverage_gap(test):
            return COVERAGE_GAP
        return KNOWN_DEFECT if _is_bug_guard(test) else FAILING
    return NEVER_RUN


#: A few hundred bytes of outcomes, written beside each report the first time it is read.
#: report.json inlines a base64 screenshot per step, so it is measured here at 5 MB on
#: average and 17.5 MB at worst -- parsing that just to learn "TC_010 failed" is absurd,
#: and it gets slower every run. The sidecar makes a repeat scan effectively free, and it
#: is disposable: delete it and it is rebuilt.
_SIDECAR = "outcomes.json"


def _outcomes_of(folder: Path) -> dict | None:
    """The outcome-only view of one run, from the sidecar when possible."""
    report = folder / "report.json"
    sidecar = folder / _SIDECAR
    try:
        if sidecar.exists() and sidecar.stat().st_mtime >= report.stat().st_mtime:
            return json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass

    try:
        run = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    slim = {
        "run_id": run.get("run_id") or folder.name,
        "started_at": run.get("started_at"),
        "tests": [
            {
                "id": t.get("id"),
                "folder": t.get("folder"),
                "outcome": t.get("outcome"),
                "bug_guard": t.get("bug_guard"),
                "coverage_gap": t.get("coverage_gap"),
                "tags": t.get("tags") or [],
                "duration": t.get("duration"),
                "error": (t.get("error") or "").split("\n")[0][:400] or None,
            }
            for t in (run.get("tests") or [])
        ],
    }
    try:
        sidecar.write_text(json.dumps(slim), encoding="utf-8")
    except OSError:
        pass    # a read-only reports folder is not a reason to fail
    return slim


def latest_results(limit: int = 60, need: set[str] | None = None) -> dict[str, dict]:
    """Map every test to its most recent outcome.

    Keyed by BOTH the test case id (``TC_020``) and the folder name, because the Studio
    knows cases by folder while reports identify them by id -- and a folder can be renamed
    without the id changing.

    Only the newest ``limit`` runs are read. A test not mentioned in any of them is
    reported as never run, which is honest: a result from 200 runs ago says nothing useful
    about the code as it stands today.
    """
    dirs = _report_dirs()
    # The early exit below means the answer depends on WHICH cases were asked about, so the
    # set is part of the cache key. Without that, a lookup for one case could be served back
    # as if it were the answer for all of them.
    key = _cache_key(dirs) + "|" + (",".join(sorted(need)) if need else "*")
    if _cache["key"] == key:
        return _cache["value"]

    # These files are big -- screenshots are inlined per step, so they average about 5 MB
    # and the largest here is 17.5 MB. Parsing all of them costs half a second today and
    # would cost seconds once there are hundreds of runs, on every page load.
    #
    # So they are read newest-first and the walk stops as soon as every case being asked
    # about has a verdict. In the normal case -- the last full-suite run covered everything
    # -- that is one file. `need` carries the ids the caller actually cares about.
    found: dict[str, dict] = {}
    outstanding = set(need) if need else None

    for folder in dirs[:limit]:
        run = _outcomes_of(folder)
        if run is None:
            continue
        for test in run.get("tests") or []:
            record = {
                "status": _status_for(test),
                "outcome": test.get("outcome"),
                "bug_guard": _is_bug_guard(test),
                "coverage_gap": _is_coverage_gap(test),
                "run_id": run.get("run_id") or folder.name,
                "run_folder": folder.name,
                "at": run.get("started_at"),
                "duration": test.get("duration"),
                "error": (test.get("error") or "").split("\n")[0][:400] or None,
            }
            # Newest run wins: directories are walked newest-first, so never overwrite.
            for identifier in (test.get("id"), test.get("folder")):
                if identifier and identifier not in found:
                    found[identifier] = record
                    if outstanding is not None:
                        outstanding.discard(identifier)

        if outstanding is not None and not outstanding:
            break   # every case asked about has a verdict; older runs cannot improve on it

    _cache["key"] = key
    _cache["value"] = found
    return found


def status_for_case(case: dict, results: dict[str, dict] | None = None) -> dict:
    """Return the fields to merge into one case dict for the API.

    A case with no code cannot have run, so it reports ``no-code`` regardless of history --
    otherwise deleting a test's code would leave a stale green tick behind it.
    """
    results = latest_results() if results is None else results

    if not case.get("has_code"):
        return {"status": NO_CODE, "last_outcome": "", "last_run_at": "",
                "last_run_id": "", "last_error": None, "bug_guard": False}

    hit = results.get(case.get("id") or "") or results.get(case.get("folder") or "")
    if not hit:
        return {"status": NEVER_RUN, "last_outcome": "", "last_run_at": "",
                "last_run_id": "", "last_error": None,
                "bug_guard": "bug-guard" in [str(t).lower() for t in (case.get("tags") or [])]}

    at = hit.get("at")
    return {
        "status": hit["status"],
        "last_outcome": hit.get("outcome") or "",
        "last_run_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at)) if at else "",
        "last_run_id": hit.get("run_id") or "",
        "last_run_folder": hit.get("run_folder") or "",
        "last_duration": hit.get("duration"),
        "last_error": hit.get("error"),
        "bug_guard": bool(hit.get("bug_guard")),
    }


def apply_to(cases: list[dict]) -> list[dict]:
    """Overwrite every case's status with what the reports actually say."""
    wanted = {c.get("id") for c in cases if c.get("id")}
    wanted |= {c.get("folder") for c in cases if c.get("folder")}
    results = latest_results(need=wanted)
    for case in cases:
        case.update(status_for_case(case, results))

        # A test can stop being a bug guard. TC_019 pinned a naming difference until that
        # turned out to be a requirement rather than a defect; an older run still records
        # it as a guard. The test file as it stands today is the authority, so a stale
        # "known defect" is downgraded to a plain failure rather than being excused.
        tags = [str(t).lower() for t in (case.get("tags") or [])]
        if case.get("status") == KNOWN_DEFECT and "bug-guard" not in tags:
            case["status"] = FAILING
            case["bug_guard"] = False
    return cases
