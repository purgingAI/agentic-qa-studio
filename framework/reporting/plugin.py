"""Pytest plugin: turns a test run into a structured report.

Responsibilities
----------------
1. Give every test its own :class:`Recorder` so ``step()`` has somewhere to write.
2. Read the sibling ``testcase.yaml`` so the report carries the test's *intent*
   (name, description, prompt) alongside its result.
3. Emit machine-readable progress lines on stdout so the Studio can stream live updates
   instead of scraping pytest's human output.
4. Write ``report.json`` and a self-contained ``report.html`` when the run finishes.
"""
from __future__ import annotations

import json
import platform
import sys
import time
from pathlib import Path

import pytest

from framework.reporting.scenarios import humanise
from framework.reporting import recorder as rec

#: Prefix for structured events. The Studio watches for these; humans can ignore them.
EVENT = "##STUDIO##"


def emit(kind: str, **payload) -> None:
    """Print one structured event line.

    The leading newline is deliberate. pytest writes progress markers such as
    ``PASSED [100%]`` without a trailing newline, so an event printed straight after one
    would be glued onto the end of that line and never recognised as an event.
    """
    try:
        body = json.dumps({"event": kind, **payload}, default=str)
        print("\n" + EVENT + " " + body, flush=True)
    except Exception:
        pass


def pytest_addoption(parser):
    group = parser.getgroup("openwallet")
    group.addoption("--run-id", action="store", default=None, help="Identifier for this run")
    group.addoption(
        "--report-dir", action="store", default=None, help="Where to write the report"
    )
    group.addoption(
        "--screenshots",
        action="store",
        default="always",
        choices=("always", "on-failure", "never"),
        help="Screenshot capture policy",
    )


#: Which body of tests a run covered, worked out from where its tests live.
#:
#: This exists because the Reports table showed "1015 passed" for runs that touched the
#: portal zero times -- they were tests_unit, the framework checking ITSELF -- and a
#: pass count with nothing saying what it counted reads as coverage of the product.
SUITE_ROOTS = {
    "tests_pw": "portal",
    "tests": "portal",
    "tests_unit": "self_checks",
}

SUITE_LABEL = {
    "portal": "OpenWallet portal",
    "self_checks": "Framework self-checks",
    "mixed": "Portal and self-checks",
    "unknown": "Unknown",
}

#: Said once, where somebody reading a surprising number will see it.
SUITE_NOTE = {
    "portal": "Checks run against the OpenWallet Merchant and Partner portals.",
    "self_checks": "The framework checking itself -- that our own test files hold real "
                   "verdicts, that page objects resolve, that cleanup happens. Nothing "
                   "here touches OpenWallet, so these counts are not product coverage.",
    "mixed": "Both the portal checks and the framework's checks on itself, in one run.",
    "unknown": "",
}


def suite_of(nodeids) -> str:
    """Which suite these tests belong to: portal, self_checks, mixed or unknown."""
    found = set()
    for nodeid in nodeids:
        head = str(nodeid).replace("\\", "/").split("/")[0]
        if head in SUITE_ROOTS:
            found.add(SUITE_ROOTS[head])
    if not found:
        return "unknown"
    if len(found) == 1:
        return found.pop()
    return "mixed"


def _skip_reason(report) -> str:
    """The sentence a skip was given, without the file and line around it.

    pytest hands a skip's longrepr over as ``(path, lineno, "Skipped: <reason>")``. str()
    on that prints the tuple, so the reason -- the only part anybody wants -- ends up
    behind a path and a line number.
    """
    longrepr = getattr(report, "longrepr", None)
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        text = str(longrepr[2])
    elif longrepr is not None:
        text = str(longrepr)
    else:
        text = ""
    text = text.strip()
    for prefix in ("Skipped: ", "Skipped "):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    return rec.mask_secrets(text)[:4000]


class OpenWalletReporter:
    def __init__(self, config):
        self.config = config
        self.run_id = config.getoption("run_id") or time.strftime("%Y-%m-%d_%H-%M-%S")
        base = config.getoption("report_dir")
        from framework.config import settings

        self.report_dir = Path(base) if base else settings.reports_dir / self.run_id
        # Nothing is going to be reported on a collect-only run, so do not leave a directory
        # behind for it. Anyone listing what a path collects -- a build step, or a person
        # checking a selection -- would otherwise create one every time.
        self.collect_only = bool(getattr(config.option, "collectonly", False))
        if not self.collect_only:
            self.report_dir.mkdir(parents=True, exist_ok=True)
        rec.SCREENSHOT_MODE = config.getoption("screenshots")

        self.suite = "unknown"
        self.results: dict[str, dict] = {}
        self.order: list[str] = []
        self.started = time.time()
        self.settings = settings

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, session, config, items):
        """Record which body of tests this run covers, once that is known.

        Here rather than from the command line: a run can be started by folder, by marker,
        by -k, or with no arguments at all, and only the collected set says what it really
        contains.
        """
        self.suite = suite_of(item.nodeid for item in items)

        # The framework's own checks do not belong in the OpenWallet reports list. They are the
        # harness checking itself, they run on every edit, and left where they were they
        # buried the portal runs they exist to protect -- of the last eight reports stored,
        # seven were these.
        #
        # Moved here rather than at startup because only the collected set says what a run
        # contains. Nothing has been written yet: screenshots arrive during the tests.
        if self.suite == "self_checks" and not self.collect_only:
            if self.config.getoption("report_dir"):
                return                      # an explicit path was asked for; honour it
            previous = self.report_dir
            self.report_dir = previous.parent / "_framework" / previous.name
            self.report_dir.mkdir(parents=True, exist_ok=True)
            try:
                previous.rmdir()            # only ever removes it while it is empty
            except OSError:
                pass
            if getattr(self.config.option, "xmlpath", None):
                self.config.option.xmlpath = str(self.report_dir / "junit.xml")

    # ------------------------------------------------------------ metadata

    @staticmethod
    def _load_testcase_yaml(nodeid: str) -> dict:
        """Read the testcase.yaml that lives beside the test file."""
        path = Path(nodeid.split("::", 1)[0])
        candidate = path.parent / "testcase.yaml"
        if not candidate.exists():
            return {}
        try:
            import yaml

            return yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
        except Exception:
            return {}

    def _entry(self, item) -> dict:
        if item.nodeid not in self.results:
            meta = self._load_testcase_yaml(item.nodeid)
            directory = Path(item.nodeid.split("::", 1)[0]).parent
            folder = directory.name
            # Whether this check belongs to a test case at all. The offline suite's checks
            # do not -- they check the harness rather than the product -- and a report that
            # counted their shared folder as a case said "501 checks across 1 test case".
            case_folder = folder if (
                len(directory.parts) >= 3 and (directory / "testcase.yaml").exists()
            ) else ""
            # The scenario's OWN title. Without this every check in a case reports under
            # the case's name, and a case holding eight of them produces eight identical
            # rows -- which is how a suite of 85 checks came to read as 42.
            function, _, params = item.name.partition("[")
            self.results[item.nodeid] = {
                "nodeid": item.nodeid,
                "folder": folder,
                "case_folder": case_folder,
                "id": meta.get("id") or folder.split("_")[0] if folder else folder,
                "name": meta.get("name") or meta.get("title") or item.name,
                "case_name": meta.get("name") or meta.get("title") or "",
                "function": function,
                "params": params.rstrip("]"),
                "scenario": humanise(function) + (
                    f" ({params.rstrip(']')})" if params else ""),
                "description": meta.get("description", ""),
                "prompt": meta.get("prompt", ""),
                # A framework self-check belongs to the framework, not to a OpenWallet
                # module. It used to read "Uncategorised", which left a reader hunting for
                # which part of the portal it covered -- the answer being none of them.
                "module": meta.get(
                    "module",
                    "Framework self-checks"
                    if str(item.nodeid).replace("\\", "/").startswith("tests_unit/")
                    else "Uncategorised",
                ),
                "priority": meta.get("priority", ""),
                "tags": meta.get("tags", []) or meta.get("type", []),
                "preconditions": meta.get("preconditions", []),
                "expected": meta.get("expected", []),
                "requirement": meta.get("requirement", ""),
                "author": meta.get("author", ""),
                #: Taken from @pytest.mark.bug_guard, not from the yaml tags: the
                #: marker is what actually governs the test, so it cannot drift.
                "bug_guard": False,
                #: And our own unfinished work, which fails on purpose too and is not a
                #: product defect. Kept apart so a report never offers one as the other.
                "coverage_gap": item.get_closest_marker("coverage_gap") is not None,
                "outcome": "pending",
                "duration": 0.0,
                "error": None,
                "steps": [],
                "logs": [],
                "console_errors": [],
                "skip_reason": "",
                "diagnosis": None,
            }
            self.order.append(item.nodeid)
        return self.results[item.nodeid]

    # --------------------------------------------------------------- hooks

    def pytest_sessionstart(self, session):
        emit(
            "run_started",
            run_id=self.run_id,
            env=self.settings.env_name,
            base_url=self.settings.base_url,
            browser=self.settings.browser,
            headless=self.settings.headless,
        )

    def pytest_collection_finish(self, session):
        emit("collected", count=len(session.items),
             tests=[i.nodeid for i in session.items])

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        entry = self._entry(item)
        entry["bug_guard"] = item.get_closest_marker("bug_guard") is not None
        recorder = rec.Recorder(
            test_id=entry["id"],
            bug_guard=item.get_closest_marker("bug_guard") is not None,
        )
        rec.set_active(recorder)
        # A fresh check starts with no subject. This is the boundary the old per-step
        # clear was really protecting -- a handle left over from the PREVIOUS test, on a
        # browser shared by the whole session -- and it belongs here, where a test begins,
        # rather than between the steps of one check where it destroyed the subject the
        # next step needed.
        rec.clear_focus()
        item._p10_recorder = recorder
        emit("test_started", nodeid=item.nodeid, id=entry["id"], name=entry["name"],
             scenario=entry["scenario"], module=entry["module"])
        started = time.perf_counter()

        yield

        entry["duration"] = time.perf_counter() - started
        payload = recorder.to_dict()
        entry["steps"] = payload["steps"]
        entry["logs"] = payload["logs"]
        entry["console_errors"] = payload["console_errors"]
        entry["diagnosis"] = payload.get("diagnosis")
        rec.set_active(None)
        emit(
            "test_finished",
            nodeid=item.nodeid,
            id=entry["id"],
            outcome=entry["outcome"],
            duration=round(entry["duration"], 2),
            steps=len(entry["steps"]),
        )

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        report = outcome.get_result()
        entry = self._entry(item)

        if report.when == "call":
            entry["outcome"] = report.outcome
        elif report.when == "setup" and report.outcome != "passed":
            entry["outcome"] = "error" if report.failed else report.outcome
        elif report.when == "teardown" and report.failed and entry["outcome"] == "passed":
            entry["outcome"] = "error"

        if report.failed and report.longrepr is not None and not entry.get("error"):
            entry["error"] = rec.mask_secrets(str(report.longrepr))[:12000]

        # Why it was skipped, which was being thrown away: a skipped report is not failed,
        # so the branch above never caught one and 48 skipped checks in a run reported no
        # reason at all.
        #
        # A skip here is almost always a statement about the DATA, not the product --
        # "every Active store already has a manager, so there is no unassigned one to open
        # the picker from" -- which makes it the most actionable line in the report, since
        # somebody can go and create the condition. Silently dropping it turned that into
        # a check that quietly did not run.
        if report.skipped and not entry.get("skip_reason"):
            entry["skip_reason"] = _skip_reason(report)

    def pytest_sessionfinish(self, session, exitstatus):
        if self.collect_only:
            # Nothing ran, the directory was deliberately not created, and writing a report
            # about no results would only fail on the missing directory.
            return
        finished = time.time()
        tests = [self.results[n] for n in self.order]
        summary = {
            "total": len(tests),
            "passed": sum(1 for t in tests if t["outcome"] == "passed"),
            "failed": sum(1 for t in tests if t["outcome"] == "failed"),
            "error": sum(1 for t in tests if t["outcome"] == "error"),
            "skipped": sum(1 for t in tests if t["outcome"] == "skipped"),
        }
        # A bug guard failing is a result, not a regression: it is doing its job of
        # pinning a defect the product has not fixed yet. Counting it beside genuine
        # failures makes a healthy suite look broken, and buries the failures that
        # actually need someone's attention tonight.
        summary["known_defects"] = sum(
            1 for t in tests
            if t["outcome"] in ("failed", "error") and t.get("bug_guard")
        )
        # Our own unwritten checks. They fail on purpose like a bug guard and are not
        # a product defect, so they are counted apart -- otherwise "3 known defects"
        # quietly means "1 bug and 2 things nobody has written", and somebody takes all
        # three to engineering.
        summary["coverage_gaps"] = sum(
            1 for t in tests
            if t["outcome"] in ("failed", "error") and t.get("coverage_gap")
        )
        summary["unexpected"] = (
            summary["failed"] + summary["error"]
            - summary["known_defects"] - summary["coverage_gaps"]
        )
        summary["pass_rate"] = round(
            (summary["passed"] / summary["total"] * 100) if summary["total"] else 0.0, 1
        )
        # The health rate answers "is the suite behaving?" -- a run where everything either
        # passed or confirmed a known defect is a 100% healthy run.
        # A gap counts as healthy for the same reason a bug guard does: health answers
        # "is the suite behaving?", not "is the work finished?". An unwritten check that
        # correctly reports itself as unwritten is the suite behaving.
        summary["health_rate"] = round(
            (((summary["passed"] + summary["known_defects"] + summary["coverage_gaps"])
              / summary["total"] * 100))
            if summary["total"] else 0.0, 1
        )

        run = {
            "run_id": self.run_id,
            "started_at": self.started,
            "finished_at": finished,
            "duration": round(finished - self.started, 2),
            "exit_status": int(exitstatus),
            "suite": self.suite,
            "suite_label": SUITE_LABEL.get(self.suite, self.suite),
            "suite_note": SUITE_NOTE.get(self.suite, ""),
            "summary": summary,
            "environment": {
                "target": self.settings.base_url,
                "api": self.settings.api_url,
                "env": self.settings.env_name,
                "browser": self.settings.browser,
                "headless": self.settings.headless,
                "slow_mo_ms": self.settings.slow_mo_ms,
                "python": sys.version.split()[0],
                "platform": platform.platform(),
                "machine": platform.node(),
            },
            "tests": tests,
        }

        json_path = self.report_dir / "report.json"
        json_path.write_text(json.dumps(run, indent=2, default=str), encoding="utf-8")

        try:
            from framework.reporting.html_report import render_report

            html_path = self.report_dir / "report.html"
            html_path.write_text(render_report(run), encoding="utf-8")
        except Exception as exc:  # never let reporting break the run
            print(f"[reporting] HTML generation failed: {exc}", file=sys.stderr, flush=True)

        emit("run_finished", run_id=self.run_id, summary=summary,
             duration=run["duration"], report=str(self.report_dir / "report.html"))


#: Markers that describe a test's effect on the shared environment, with the variable that
#: permits each one in a build. Declared as data rather than as branches so that adding a
#: third kind of side effect is one line and cannot be forgotten in one of two places.
SIDE_EFFECTS = (
    (
        "spends_money",
        "P10_ALLOW_SPEND",
        "moves real money and cannot be undone",
    ),
    (
        "accumulates",
        "P10_ALLOW_ACCUMULATE",
        "leaves a record behind that the portal offers no way to remove",
    ),
)

#: Deliberately NOT withheld: "mutating" on its own.
#:
#: A test that writes and then puts everything back is safe to run on every commit -- the
#: refund authentication toggles and the beneficiary add-check-delete lifecycle each restore
#: what they touched, and they are among the most valuable tests here. Withholding them
#: because they "mutate" would trade the best coverage in the suite for nothing. What a
#: build must avoid is a side effect it cannot undo, which is what the two markers above
#: mean.


def _permitted(variable: str) -> bool:
    import os

    return os.getenv(variable, "").strip().lower() in ("1", "true", "yes", "on")


def _cases_covered(items) -> set[str]:
    """Which test cases a set of collected items covers.

    Keyed on the case FOLDER rather than the full path, so a case that runs on both engines
    counts once -- counting it twice made a run of both suites report 70 cases where the
    Studio shows 42, and two screens disagreeing about the same number is how a reader
    learns to trust neither.

    A case is a folder laid out as <suite>/<module>/<case>/ and carrying a testcase.yaml --
    the same rule the Studio applies, so the two always report the same number. The engine
    readiness check sits at the suite root with a testcase.yaml of its own and is therefore
    not one: it is a real check, and counted as a check, but it tests the harness rather
    than the product and the Studio does not list it either.
    """
    found = set()
    for item in items:
        folder = Path(item.nodeid.split("::", 1)[0]).parent
        if len(folder.parts) >= 3 and (folder / "testcase.yaml").exists():
            found.add(folder.name)
    return found


def pytest_report_collectionfinish(config, items):
    """Say how many CHECKS are about to run, and how many cases they cover.

    Printed on every run, not only in a pipeline, because the two numbers are the honest
    size of the suite and the pipeline log is the only report some people read. "42 tests"
    describes the folders; the 85 checks inside them are what actually ran.
    """
    cases = _cases_covered(items)
    if not items:
        return []
    return [
        f"coverage: {len(items)} check(s) across {len(cases)} test case(s) -- a case is a "
        f"feature area and most hold several checks"
    ]


def pytest_collection_modifyitems(config, items):
    """In a build: expect known defects to fail, and refuse to cause side effects.

    Runs as a plain module-level hook rather than on the reporter, because it has to see
    every item once and reporter hooks are registered per run.
    """
    from framework.config import settings

    if not settings.pipeline:
        return

    guards = 0
    gaps = 0
    withheld: dict[str, list[str]] = {}

    for item in items:
        # A known defect is EXPECTED to fail here. Non-strict, so one that starts passing is
        # reported as an unexpected pass rather than failing the build: the product having
        # been fixed should not turn the pipeline red until somebody edits a marker.
        if item.get_closest_marker("bug_guard") is not None:
            item.add_marker(
                pytest.mark.xfail(
                    reason="known defect, pinned by a bug guard: expected to fail until the "
                           "product is fixed",
                    strict=False,
                    run=True,
                )
            )
            guards += 1

        # Our own unfinished work, which is also an expected failure and is NOT a product
        # defect. Counted apart so a report never presents three unwritten checks as three
        # bugs for somebody to take to engineering.
        if item.get_closest_marker("coverage_gap") is not None:
            item.add_marker(
                pytest.mark.xfail(
                    reason="not covered yet: expected to fail until the test is finished",
                    strict=False,
                    run=True,
                )
            )
            gaps += 1

        for marker, variable, why in SIDE_EFFECTS:
            if item.get_closest_marker(marker) is None or _permitted(variable):
                continue
            item.add_marker(
                pytest.mark.skip(
                    reason=f"skipped in a pipeline because it {why}. Set {variable}=true to "
                           "run it deliberately."
                )
            )
            withheld.setdefault(marker, []).append(item.nodeid)
            break

    # Said out loud. A suite that quietly skipped its writing tests looks exactly like a
    # suite that ran them and passed.
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return
    reporter.write_sep("-", "pipeline mode")
    cases = _cases_covered(items)
    reporter.write_line(
        f"{len(items)} check(s) across {len(cases)} test case(s). Known defects are expected "
        "failures here, so the exit code reports only what changed."
    )
    if guards:
        reporter.write_line(f"  {guards} bug guard(s) will be reported rather than failing "
                            "the build. Each pins a defect in the PRODUCT.")
    if gaps:
        reporter.write_line(f"  {gaps} coverage gap(s) will be reported rather than failing "
                            "the build. Each pins something WE have not covered yet, and is "
                            "not a product defect.")
    for marker, variable, why in SIDE_EFFECTS:
        held = withheld.get(marker) or []
        if held:
            reporter.write_line(
                f"  {len(held)} test(s) NOT run because each {why}. "
                f"Set {variable}=true to include them:")
            for nodeid in held:
                reporter.write_line(f"      {nodeid}")


def pytest_configure(config):
    config._p10 = OpenWalletReporter(config)
    config.pluginmanager.register(config._p10, "openwallet-reporter")
    config.addinivalue_line("markers", "mutating: test creates or modifies data in the target environment")
    config.addinivalue_line("markers", "smoke: part of the smoke suite")
    config.addinivalue_line(
        "markers",
        "spends_money: test moves real money in the target environment and cannot be undone",
    )
    config.addinivalue_line(
        "markers",
        "accumulates: test leaves a record the portal cannot remove, so a build would add "
        "one every time",
    )

    # A build server reads XML. Written next to the run's own report so the two travel
    # together, and only in a pipeline: at a desk it is noise nobody opens.
    from framework.config import settings

    if settings.pipeline and not config.option.xmlpath and not config._p10.collect_only:
        config.option.xmlpath = str(config._p10.report_dir / "junit.xml")
