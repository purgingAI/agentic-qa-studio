"""The coverage figure, checked against the only authority on it: pytest.

The Studio and both reports now say how many individual checks the suite runs, not just how
many test cases hold them -- 85 checks in 42 cases, where the screen used to say 42 and
people quoted 42. That figure is read from the source with ast, which means it can silently
drift from what pytest actually collects, and a coverage number that quietly stops being
true is worse than having none: it gets quoted in exactly the places nobody re-checks.

So the first test here collects the real suite and compares, in both directions:

  * collected but not read -- the figure understates, which is the bug being fixed
  * read but not collected -- the figure overstates, which is worse

The rest cover the parts that are pure functions and can be stated exactly: how a function
name becomes a readable sentence, how the product's own spellings are preserved, and what
happens with a parametrised scenario whose cases are computed rather than written out.

No browser, no portal, no app. Runs in well under a second as part of the pipeline
preflight, which is where a drifting number should be caught.
"""
from pathlib import Path

import pytest

from framework.reporting.scenarios import (
    GLOSSARY, SCENARIO_MARKERS, humanise, scenarios_in,
)
from studio.testcase import scenarios_for

ROOT = Path(__file__).resolve().parents[1]
#: The suite. Selenium was retired once Playwright covered every case it had.
SUITES = ["tests_pw"]


def _case_folders() -> list[Path]:
    """Every <suite>/<module>/<case>/ folder, which is what the Studio counts as a case."""
    found = []
    for suite in SUITES:
        root = ROOT / suite
        if not root.is_dir():
            continue
        for module in sorted(root.iterdir()):
            if not module.is_dir() or module.name.startswith((".", "__")):
                continue
            for case in sorted(module.iterdir()):
                if case.is_dir() and (case / "testcase.yaml").exists():
                    found.append(case)
    return found


# --------------------------------------------------------------- the figure is true

def test_every_collected_test_is_a_scenario_somebody_can_read():
    """The reader and pytest must agree about what exists, in both directions.

    Under-reporting is the bug this feature fixes: a case holding eight checks shown as one
    row. Over-reporting is worse -- a figure that counts scenarios which never run.

    Collected with pytest's own machinery rather than a second parser, because the whole
    point is to compare against the authority rather than against another guess. Read from
    the suite's own ``##STUDIO## collected`` event rather than from the printed tree, which
    is a display format and has changed shape before.
    """
    import json
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-m", "pytest", *SUITES, "--collect-only", "-q",
         "-p", "no:cacheprovider"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert result.returncode == 0, (
        f"The suite could not even be collected, so the coverage figure cannot be "
        f"checked.\n{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
    )

    event = next(
        (json.loads(line.partition("##STUDIO##")[2])
         for line in result.stdout.splitlines()
         if "##STUDIO##" in line and '"collected"' in line),
        None,
    )
    assert event and event.get("tests"), (
        "The collection event carrying the test ids was not emitted, so this test would "
        f"otherwise pass for the wrong reason.\n{result.stdout[-2000:]}"
    )

    collected: dict[str, set[str]] = {}
    for nodeid in event["tests"]:
        path, _, func = nodeid.partition("::")
        folder = Path(path).parent
        if len(folder.parts) < 3:
            continue                      # the engine readiness check: nobody's case
        collected.setdefault(folder.as_posix(), set()).add(func.split("[")[0])

    assert collected, (
        f"No test id looked like a case folder. Collected: {event['tests'][:5]}"
    )

    problems = []
    for folder, functions in sorted(collected.items()):
        read = {s["function"] for s in scenarios_in_folder(Path(folder))}
        for missing in sorted(functions - read):
            problems.append(f"  {folder}: pytest runs {missing}, the reader does not see it")
        for invented in sorted(read - functions):
            problems.append(f"  {folder}: the reader reports {invented}, pytest does not "
                            "run it")

    assert not problems, (
        "The coverage figure shown in the Studio and in both reports disagrees with what "
        "pytest actually collects, so it is wrong wherever it appears:\n"
        + "\n".join(problems)
    )


def scenarios_in_folder(folder: Path) -> list[dict]:
    """Every scenario in every test file of one case folder."""
    out = []
    for code_file in sorted((ROOT / folder).glob("test_*.py")):
        out.extend(scenarios_in(code_file))
    return out


def test_every_case_with_code_reports_at_least_one_scenario():
    """A case showing "0 checks" is indistinguishable from one nobody has written yet."""
    silent = [
        f.relative_to(ROOT).as_posix()
        for f in _case_folders()
        if list(f.glob("test_*.py")) and not scenarios_in_folder(f.relative_to(ROOT))
    ]
    assert not silent, (
        "These cases have a test file but report no checks, so the Studio shows them as "
        "covering nothing:\n  " + "\n  ".join(silent)
    )


def test_the_scenario_count_matches_the_scenarios_listed():
    """The number on the row and the list behind it come from the same place.

    Trivial to get wrong the moment a count is cached somewhere, and the kind of mistake
    that makes somebody stop believing both numbers.
    """
    from studio.store_fs import TestCaseStore

    for case in TestCaseStore().list():
        payload = case.to_dict()
        assert payload["scenario_count"] == len(payload["scenarios"]), (
            f"{case.id} says {payload['scenario_count']} checks and lists "
            f"{len(payload['scenarios'])}."
        )


# --------------------------------------------------------------- readable titles

@pytest.mark.parametrize("function_name, expected", [
    ("test_an_invited_user_is_left_inactive", "An invited user is left inactive"),
    ("test_zero_cannot_be_sent", "Zero cannot be sent"),
    # The product's own spellings, which a function name cannot hold.
    ("test_an_ecommerce_viewer_is_not_given_stores",
     "An e-commerce viewer is not given stores"),
    ("test_an_in_store_viewer_can_be_given_stores",
     "An in-store viewer can be given stores"),
    ("test_add_beneficiary_validates_the_iban", "Add beneficiary validates the IBAN"),
    ("test_the_biz_app_platform_shows_its_own_matrix",
     "The Biz App platform shows its own matrix"),
    ("test_a_multi_beneficiary_transfer_can_be_identified",
     "A multi-beneficiary transfer can be identified"),
])
def test_a_function_name_becomes_a_sentence(function_name, expected):
    assert humanise(function_name) == expected


def test_a_name_that_is_only_the_prefix_is_left_alone():
    """Rather than becoming an empty string, which would show as a blank row."""
    assert humanise("test_") == "test_"
    assert humanise("") == ""


def test_a_glossary_term_is_not_matched_inside_a_longer_word():
    """"pin" must not turn "spinning" into "sPINning"."""
    assert humanise("test_the_spinner_stops") == "The spinner stops"
    assert humanise("test_the_api_responds") == "The API responds"


# --------------------------------------------------------------- what a scenario carries

def test_a_scenario_carries_its_marker_in_plain_words():
    """A bug_guard scenario FAILS on purpose.

    A reader who does not know that reads a healthy suite as a broken one, so the marker is
    shown as "known defect" rather than as the marker's name.
    """
    scenarios = scenarios_for("user_management/TC_037_invite_store_manager_with_stores")
    guarded = [s for s in scenarios if "known defect" in s["notes"]]
    assert guarded, (
        "TC_037 pins a defect with @pytest.mark.bug_guard and no scenario reports it, so "
        "its deliberate failure will read as a real one."
    )
    assert all(m in SCENARIO_MARKERS for s in scenarios for m in s["markers"]), (
        "A scenario reports a marker that has no plain-words translation, which will show "
        "the raw marker name on screen."
    )


def test_a_parametrised_scenario_says_how_many_times_it_runs():
    """And says "once per role" rather than a number, where the cases are computed.

    TC_042 parametrises over lists built from what is configured. A static reader cannot
    count those without importing the module, and a number that is wrong the moment
    somebody adds a role is the thing this whole feature exists to stop producing.
    """
    scenarios = scenarios_for("cross_module/TC_042_role_scoped_access")
    assert scenarios, "TC_042 reported no scenarios at all."

    # Found by what they are rather than by name: naming the functions made this test fail
    # the moment one was renamed, which is noise rather than a finding.
    computed = [s for s in scenarios if s["varies_by"] and s["runs"] is None]
    literal = [s for s in scenarios if s["runs"] and s["runs"] > 1]
    plain = [s for s in scenarios if not s["varies_by"]]

    assert computed, (
        "TC_042 parametrises over lists built from MUST_REACH and MUST_NOT_REACH, which a "
        "static reader cannot count. None was reported as unknown, so the reader has put a "
        "number on a list it cannot see."
    )
    assert all(s["varies_by"] == ["role"] for s in computed), (
        f"Expected these to vary by role: "
        f"{[(s['function'], s['varies_by']) for s in computed]}"
    )

    assert literal, (
        "TC_042 also parametrises over a list that IS written out, and none was counted."
    )
    assert all(s["values"] == ["store_manager", "sub_admin"] for s in literal), (
        f"The written-out cases were misread: "
        f"{[(s['function'], s['values']) for s in literal]}"
    )

    assert plain, "TC_042 has unparametrised scenarios too, and none was reported as such."
    assert all(s["runs"] == 1 for s in plain)


def test_a_step_written_as_an_f_string_still_reads_as_a_sentence():
    """The interpolated part becomes an ellipsis, not a hole.

    Without this, ``step(f"Verify {ROLE!r} is offered")`` was shown as "Verify  is offered"
    -- a sentence with a gap in the middle, which reads as a broken tool rather than as a
    value decided at run time.
    """
    steps = [s for sc in scenarios_for("user_management/TC_037_invite_store_manager_with_stores")
             for s in sc["steps"]]
    assert steps, "TC_037 narrates its steps; none were read."
    assert not any("  " in s for s in steps), (
        f"A step has a gap where an interpolated value was dropped: "
        f"{[s for s in steps if '  ' in s]}"
    )
    assert not any(s.startswith(" ") or s.endswith(" ") for s in steps)


def test_every_scenario_says_which_engine_runs_it():
    """The field stays truthful now there is one engine to be truthful about.

    It existed to distinguish a case that had been converted to Playwright from one that
    had not. Selenium is retired, so every scenario should say playwright and none should
    claim an engine that no longer exists -- a stale "selenium" here would show in the
    Studio as a case nobody can run.
    """
    scenarios = scenarios_for("authentication/TC_001_login_valid")
    assert scenarios, "TC_001 reports no scenarios at all."

    engines = {e for s in scenarios for e in s["engines"]}
    assert engines == {"playwright"}, (
        f"TC_001 reports engines {sorted(engines)}. Selenium was retired; a scenario "
        "claiming it would be listed in the Studio as runnable and would not run."
    )


def test_a_scenario_is_never_counted_twice():
    """Or the coverage figure inflates, which it has done in this project before.

    This guarded the merge across two engines. The merge survived them: scenarios_for()
    still de-duplicates by function name across every test file in a case, and a case
    holding more than one file is ordinary. Measured on a real case rather than a
    constructed one, so it keeps testing the reader people actually use.
    """
    for folder in ("store_list/TC_003_store_list_filter",
                   "user_management/TC_045_user_row_actions",
                   "partner/TC_P05_portal_separation"):
        scenarios = scenarios_for(folder)
        assert scenarios, f"{folder} reports no scenarios at all."
        functions = [s["function"] for s in scenarios]
        duplicated = sorted({f for f in functions if functions.count(f) > 1})
        assert not duplicated, (
            f"{folder} counts {duplicated} more than once. Every repeat inflates the "
            "coverage figure the Studio and the report both print."
        )


# --------------------------------------------------------------- the reader is robust

def test_a_file_that_cannot_be_parsed_reports_nothing_rather_than_raising(tmp_path):
    """A broken test file must not take the whole Studio screen down with it."""
    broken = tmp_path / "test_broken.py"
    broken.write_text("def test_oops(:\n    pass\n", encoding="utf-8")
    assert scenarios_in(broken) == []

    assert scenarios_in(tmp_path / "test_does_not_exist.py") == []


def test_the_glossary_has_no_entry_that_undoes_another():
    """An entry whose replacement contains another key would be rewritten twice."""
    for term, replacement in GLOSSARY.items():
        for other in GLOSSARY:
            if other == term:
                continue
            assert other not in replacement.lower(), (
                f"{term!r} -> {replacement!r} contains {other!r}, which the next pass "
                "would replace again."
            )


# --------------------------------------------------------------------------------------
# How a report reads
#
# Both of these came from somebody opening a report and asking a question about it. Neither
# is a crash, and both made the document harder to act on than it needed to be -- which is
# the only way a report fails.
# --------------------------------------------------------------------------------------

@pytest.mark.parametrize("function,expected", [
    ("test_store_list_filter_narrows_and_restores",
     "Store List filter narrows and restores"),
    ("test_store_managers_resolve_in_user_management",
     "Store managers resolve in User Management"),
    ("test_the_partner_id_is_the_same_everywhere_it_appears",
     "The Partner ID is the same everywhere it appears"),
    ("test_the_business_overview_names_its_levels",
     "The Business Overview names its levels"),
])
def test_a_screen_is_named_the_way_the_portal_names_it(function, expected):
    """"Store list" is not what the portal calls that screen.

    Somebody in another region reads these titles with the UI open beside them. A name that
    is nearly right is harder to match against the screen than one that is obviously
    different, and every one of these is nearly right by accident -- the underscores in the
    function name simply disappeared.
    """
    assert humanise(function) == expected


def test_a_fixture_name_in_a_title_stays_code():
    """Otherwise it reads as English and means nothing.

    test_the_floor_is_set_only_by_a_test_that_names_as_role_itself came out as "...a test
    that names as role itself", which is not a sentence about anything. as_role is a
    fixture; showing it as code is both honest and readable.
    """
    assert "as_role" in humanise(
        "test_the_floor_is_set_only_by_a_test_that_names_as_role_itself")


def test_a_check_with_no_steps_says_which_kind_of_empty_it_is():
    """"No steps were recorded for this test" was accurate for two opposite situations.

    An offline check never opens a browser, so it has nothing to record and never did. A
    portal check with no steps drove a browser and recorded nothing, which means it failed
    before its first step or declares none -- worth noticing rather than reading past.

    One sentence for both told a reader nothing, and read as a fault for the half where
    nothing was wrong.
    """
    from framework.reporting.html_report import _steps_html

    offline = _steps_html([], offline=True)
    portal = _steps_html([], offline=False)

    assert offline != portal, (
        "an offline check and a portal check with no steps still read identically"
    )
    assert "never opens a browser" in offline, offline
    assert "failed before its first step" in portal, portal


def test_a_check_that_has_steps_still_shows_them():
    """The guard on the guard: the branch above must not swallow real steps."""
    from framework.reporting.html_report import _steps_html

    html = _steps_html([{"title": "Read the columns", "status": "passed"}], offline=True)
    assert "Read the columns" in html
    assert "never opens a browser" not in html
