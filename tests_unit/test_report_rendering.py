"""The run report has to answer four questions, and these pin all four.

A report is read by somebody who has just been told a run finished. They want, in order:

    1. is anything wrong?
    2. which check?
    3. where in it?
    4. what did the screen look like, and what did the log say?

Every one of those was in the data already and the old report made the reader assemble
them: checks were a flat list, a failure showed its steps and left you to find the red one,
and the evidence sat behind three differently-labelled disclosure widgets.

These run offline against a constructed run, so they need no browser and no portal. They
check STRUCTURE -- that the answers are present and distinguishable -- rather than styling,
because styling is a judgement and structure is not.

The live behaviour (filtering, the lightbox, that the PDF carries its screenshots) is
exercised against a real browser in scratchpad/check_report.py; what is pinned here is
everything that can be known without one.
"""
import pytest

from framework.reporting.html_report import (
    _headline_error,
    _status_of,
    _steps_html,
    _where_it_failed,
    render_report,
)

TRACEBACK = """AssertionError: 'Today' was chosen and the dashboard still shows 'This Month'.
assert 'this month' == 'today'

Traceback (most recent call last):
  File "recorder.py", line 554, in step
    yield record
AssertionError: 'Today' was chosen and the dashboard still shows 'This Month'."""


def _check(**overrides) -> dict:
    base = {
        "nodeid": "tests_pw/dashboard/TC_048_x/test_x.py::test_a_thing",
        "folder": "TC_048_x", "case_folder": "TC_048_x", "id": "TC_048",
        "name": "The Dashboard states figures a merchant can trust",
        "case_name": "The Dashboard states figures a merchant can trust",
        "function": "test_a_thing", "scenario": "A thing is true",
        "module": "Dashboard", "priority": "P1", "tags": [],
        "outcome": "passed", "duration": 1.5, "steps": [],
        "bug_guard": False, "coverage_gap": False,
    }
    base.update(overrides)
    return base


FAILING = _check(
    scenario="Changing the period changes what is selected",
    outcome="failed",
    error=TRACEBACK,
    logs=["10:37:54  STEP 1: Read the periods", "10:37:56  STEP 3 FAILED"],
    console_errors=["Uncaught TypeError: x is not a function"],
    steps=[
        {"index": 1, "title": "Read the periods", "status": "passed", "duration": 0.02,
         "screenshot": "data:image/jpeg;base64,AAAA", "url": "https://uat/#/dashboard"},
        {"index": 2, "title": "Choose 'Today'", "status": "passed", "duration": 2.3},
        {"index": 3, "title": "Verify the screen followed", "status": "failed",
         "duration": 0.003, "error": TRACEBACK},
    ],
    diagnosis={"layer": "UI", "layer_label": "User interface",
               "headline": "The screen did not update",
               "what_happened": "The period was chosen and the heading did not change.",
               "evidence": ["Failed during: Verify the screen followed"],
               "suggestions": ["Check the period control's change handler"],
               "confidence": "likely"},
)

RUN = {
    "run_id": "2026-10-06_10-36-29",
    "started_at": 1759000000.0, "finished_at": 1759000092.0, "duration": 92.0,
    "exit_status": 1, "suite": "portal", "suite_label": "OpenWallet portal",
    "suite_note": "Checks run against the OpenWallet Merchant and Partner portals.",
    "summary": {"total": 5, "passed": 1, "failed": 1, "error": 0, "skipped": 1,
                "known_defects": 1, "coverage_gaps": 1, "unexpected": 1, "pass_rate": 20.0},
    "environment": {"target": "https://uatmerchant.example.com", "env": "UAT",
                    "browser": "chrome", "headless": False, "python": "3.13",
                    "platform": "Windows", "machine": "DESKTOP"},
    "tests": [
        _check(),
        FAILING,
        _check(scenario="A known defect", outcome="failed", bug_guard=True,
               error="AssertionError: still broken"),
        _check(scenario="Not written yet", outcome="failed", coverage_gap=True,
               error="AssertionError: not covered"),
        _check(scenario="Skipped for data", outcome="skipped",
               error="No unassigned store exists"),
    ],
}


@pytest.fixture(scope="module")
def html() -> str:
    return render_report(RUN)


# ------------------------------------------------------- 1. is anything wrong?

def test_the_report_opens_with_a_verdict(html):
    """A sentence, before any number. The first question deserves a direct answer."""
    assert "needs attention" in html
    assert "class=\"verdict is-bad\"" in html or "verdict is-bad" in html


def test_a_clean_run_says_so_rather_than_showing_a_zero(html):
    clean = dict(RUN, tests=[_check(), _check(scenario="Another")],
                 summary={"total": 2, "passed": 2, "failed": 0, "skipped": 0,
                          "pass_rate": 100.0})
    page = render_report(clean)
    assert "Everything passed" in page
    assert "needs attention" not in page


def test_the_five_states_are_kept_apart():
    """A bug guard fails on purpose and a coverage gap means the opposite of both.

    Counting them with genuine failures makes a healthy run look broken, which is the
    single thing that would stop anybody trusting the number at the top.
    """
    assert _status_of(_check(outcome="passed"))[0] == "passed"
    assert _status_of(_check(outcome="failed"))[0] == "failed"
    assert _status_of(_check(outcome="failed", bug_guard=True))[0] == "known"
    assert _status_of(_check(outcome="failed", coverage_gap=True))[0] == "gap"
    assert _status_of(_check(outcome="skipped"))[0] == "skipped"


def test_a_status_is_never_colour_alone(html):
    """Roughly one reader in twelve cannot separate the red from the green, and a PDF may
    be printed in greyscale. Every state carries an icon and a word as well."""
    for word in ("Passed", "Failed", "Known defect", "Not covered yet", "Skipped"):
        assert f">{word}<" in html, f"{word!r} is not written anywhere as a word"


# -------------------------------------------------------------- 2. which check?

def test_every_check_is_its_own_row_with_its_own_result(html):
    assert html.count("class='check ") == len(RUN["tests"]), (
        "the number of check rows does not match the number of checks"
    )
    for test in RUN["tests"]:
        assert test["scenario"] in html, f"{test['scenario']!r} is not in the report"


def test_checks_are_grouped_under_their_case(html):
    """A flat list of 269 rows hides what the suite is organised by."""
    assert "class='case'" in html or "class='case' open" in html
    assert RUN["tests"][0]["case_name"] in html


def test_what_needs_attention_is_listed_at_the_top(html):
    """And only genuine failures. A panel that always has something in it is one nobody
    reads, so the bug guard and the coverage gap stay out of it."""
    triage = html.split("What needs attention")[1].split("</div>")[0]
    assert "Changing the period changes what is selected" in triage
    assert "A known defect" not in triage
    assert "Not written yet" not in triage


# -------------------------------------------------------------- 3. where in it?

def test_a_failure_says_which_step_it_failed_at():
    assert _where_it_failed(FAILING) == (
        "Failed at step 3 of 3 &mdash; Verify the screen followed")


def test_a_failure_with_no_failing_step_still_says_something():
    assert "every step finished" in _where_it_failed(
        _check(outcome="failed", steps=[{"title": "x", "status": "passed"}]))
    assert "before its first step" in _where_it_failed(_check(outcome="failed", steps=[]))


def test_the_failing_step_is_marked_in_the_steps(html):
    assert "FAILED HERE" in html


def test_the_assertion_is_shown_without_its_traceback():
    """The panel's job is to say what went wrong in a sentence.

    A recorded error is the assertion, then the frames, then -- because pytest repeats
    itself -- the assertion again. Printing all of it made the reader scroll three screens
    looking for the sentence.
    """
    cut = _headline_error(TRACEBACK)
    assert "still shows 'This Month'" in cut
    assert "Traceback (most recent call last)" not in cut
    assert "recorder.py" not in cut


def test_a_pytest_longrepr_is_reduced_to_its_assertion():
    """The other shape an error arrives in."""
    cut = _headline_error(
        "tests_pw/x.py:186: in test_y\n    assert a == b\n"
        "E   AssertionError: the footer says 12\nE   assert 12 == 7")
    assert cut == "AssertionError: the footer says 12\nassert 12 == 7"


def test_the_assertion_is_not_printed_twice():
    """The panel takes its message from the failing step, so printing both duplicated it."""
    with_errors = _steps_html(FAILING["steps"], show_errors=True)
    without = _steps_html(FAILING["steps"], show_errors=False)
    assert "still shows" in with_errors
    assert "still shows" not in without
    assert "FAILED HERE" in without, "the step must still be identifiable without it"


# ------------------------------------------------- 4. screenshots, logs, console

def test_the_screenshots_are_in_the_report(html):
    assert "data:image/jpeg;base64,AAAA" in html
    assert "Click to enlarge" in html


def test_the_logs_and_console_errors_are_in_the_report(html):
    assert "Run log" in html
    assert "10:37:54  STEP 1: Read the periods" in html
    assert "Browser console errors" in html
    assert "Uncaught TypeError" in html
    assert "Full stack trace" in html


def test_console_errors_are_open_and_the_log_is_not(html):
    """A console error is a fact about the product and is worth seeing without a click.
    Five hundred lines of run log is not."""
    before = html.split("Browser console errors")[0]
    console_tag = before[before.rindex("<details"):]
    assert " open" in console_tag, f"the console block is not expanded: {console_tag[:80]!r}"

    before_log = html.split("Run log")[0]
    log_tag = before_log[before_log.rindex("<details"):]
    assert " open" not in log_tag, "the run log is expanded; it can be hundreds of lines"


def test_a_check_with_no_steps_says_why(html):
    offline = render_report(dict(RUN, tests=[
        _check(nodeid="tests_unit/test_x.py::test_y", outcome="passed", steps=[])]))
    assert "never opens a browser" in offline


def test_a_skipped_check_shows_its_reason(html):
    assert "No unassigned store exists" in html


# ------------------------------------------------------------------ the document

def test_the_report_says_what_it_covered(html):
    assert "OpenWallet portal" in html


def test_a_self_check_run_says_it_is_not_about_the_product():
    page = render_report(dict(
        RUN, suite="self_checks", suite_label="Framework self-checks",
        suite_note="Nothing here touches OpenWallet, so these counts are not product coverage.",
        tests=[_check(nodeid="tests_unit/test_x.py::test_y")]))
    assert "does not test the OpenWallet portal" in page


def test_an_old_report_without_a_suite_field_is_still_labelled():
    """The history that already exists is the history that was misleading."""
    old = {k: v for k, v in RUN.items() if k not in ("suite", "suite_label", "suite_note")}
    page = render_report(old)
    assert "OpenWallet portal" in page, "a report predating the field shows an empty Covers chip"


def test_an_empty_run_does_not_render_a_broken_page():
    page = render_report(dict(RUN, tests=[], summary={"total": 0, "passed": 0}))
    assert "No checks were executed" in page
    assert "Nothing ran" in page
