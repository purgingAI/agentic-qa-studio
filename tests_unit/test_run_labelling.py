"""A run must say what it covered, and a check must be nameable by a person.

Both of these came from one report screenshot. It showed

    RESULT  1015 passed      PASS RATE  93.1%

against runs that touched the OpenWallet portal zero times -- they were runs of this very
directory, the framework checking itself. Read beside a product the suite is supposed to
cover, that number says the coverage is a thousand checks. It is 269, across 65 cases.

The second half of the same screenshot:

    Every check contains a verdict (test_tc_002_sidebar_navigation.py0)
    Uncategorised

Every case exists twice, once per engine, with the same folder name -- so pytest could not
tell the two parameters apart and appended an index. The "0" means "the first of two things
I could not distinguish", which is not a fact about anything the reader can see.

Neither is a bug in the sense of a crash, and that is why they are pinned here: a report
nobody can read fails quietly, by being believed.
"""
import pytest

from framework.reporting.plugin import SUITE_LABEL, SUITE_NOTE, suite_of
from tests_unit._ids import case_id


# ------------------------------------------------------------------ which suite ran

@pytest.mark.parametrize("label,nodeids,expected", [
    ("playwright portal", ["tests_pw/a/test_a.py::test_x"], "portal"),
    ("selenium portal", ["tests/a/test_a.py::test_x"], "portal"),
    ("both engines are still the portal",
     ["tests_pw/a/test_a.py::test_x", "tests/a/test_a.py::test_y"], "portal"),
    ("the framework checking itself", ["tests_unit/test_x.py::test_y"], "self_checks"),
    ("one run holding both",
     ["tests_pw/a/test_a.py::test_x", "tests_unit/test_x.py::test_y"], "mixed"),
    ("nothing recognisable", ["somewhere/else/test_x.py::test_y"], "unknown"),
    ("nothing at all", [], "unknown"),
], ids=lambda v: v if isinstance(v, str) else "")
def test_a_run_knows_which_body_of_tests_it_covered(label, nodeids, expected):
    assert suite_of(nodeids) == expected, (
        f"{label!r} was classified as {suite_of(nodeids)!r}, expected {expected!r}. The "
        "Reports table prints this beside the pass count, and a self-check run labelled as "
        "the portal reads as product coverage it is not."
    )


def test_windows_path_separators_are_understood():
    """Reports are written on Windows and the nodeids can arrive backslashed."""
    assert suite_of([r"tests_unit\test_x.py::test_y"]) == "self_checks"
    assert suite_of([r"tests_pw\a\test_a.py::test_x"]) == "portal"


def test_every_suite_has_a_label_and_an_explanation():
    """The label goes in the table; the note is what somebody hovers to understand it."""
    for suite in ("portal", "self_checks", "mixed"):
        assert SUITE_LABEL.get(suite), f"{suite} has no label for the Reports table"
        assert SUITE_NOTE.get(suite), f"{suite} has no explanation behind its label"

    assert "not product coverage" in SUITE_NOTE["self_checks"], (
        "the self-check note no longer says the thing it exists to say -- that these "
        f"counts are not OpenWallet coverage: {SUITE_NOTE['self_checks']!r}"
    )


# ------------------------------------------------------------------ readable names

@pytest.mark.parametrize("path,expected", [
    ("tests_pw/user_management/TC_044_role_table_filter/test_tc_044.py",
     "pw/TC_044_role_table_filter"),
    ("tests_pw/partner/TC_P05_portal_separation", "pw/TC_P05_portal_separation"),
    ("tests_unit/test_browser_cleanup.py", "offline/test_browser_cleanup"),
])
def test_a_check_is_named_by_engine_and_case(path, expected):
    assert case_id(path) == expected


def test_a_name_never_ends_in_a_disambiguating_digit():
    """The shape of the original defect, which outlived the engine that caused it.

    Two engines once held a folder called TC_002_sidebar_navigation, and naming a check by
    folder alone gave pytest two parameters it could not tell apart, so it appended 0 and
    1. Selenium is retired and that particular collision is gone -- but the failure mode is
    not about Selenium. It is about a name that does not identify what it names, and the
    next one will come from somewhere else.
    """
    name = case_id("tests_pw/TC_002_sidebar_navigation/test_tc_002_sidebar_navigation.py")

    assert name == "pw/TC_002_sidebar_navigation"
    assert not name[-1].isdigit(), (
        f"a name ends in a digit: {name!r}. pytest appends one when two parameters share "
        "an id, and the digit means 'the first of several I could not distinguish' -- "
        "which is not a fact about anything the reader can see."
    )


def test_a_path_outside_any_suite_still_gets_a_name():
    """The fallback. It is used for page objects and framework files."""
    assert case_id("framework/pw/conftest.py") == "conftest"
    assert case_id("some/folder") == "folder"


def test_naming_does_not_depend_on_the_file_existing():
    """Ids are built during collection, for paths that may be reasoned about not read.

    An earlier version asked the filesystem whether the path was a file, so the same input
    produced different names depending on where it ran -- which would have made this a
    machine-dependent report.
    """
    assert case_id("tests_pw/no_such_case/test_nothing.py") == "pw/no_such_case"
