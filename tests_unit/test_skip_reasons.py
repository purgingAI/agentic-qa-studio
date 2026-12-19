"""A skip has to say why, and the report has to carry it.

A skipped check is the easiest thing in a suite to stop reading. It is not a failure, so it
does not demand attention, and if it says nothing it becomes a check that quietly does not
run -- which is indistinguishable from a check that does not work.

In this suite a skip is almost always a statement about the DATA on a shared UAT
environment rather than about the product:

    No user on this page carries the 'auto' marker, so there is nobody this suite is
    entitled to change. UAT is shared and the accounts beside ours belong to colleagues.
    TC_037 creates one; run it first, or raise the page size so an older one is on screen.

That is the standard: what was missing, why it matters, and what would make the check run.
Someone reading it can act on it. "Nothing to check" cannot be acted on at all, and over a
few months it is how a suite's coverage quietly shrinks.

These checks are deliberately loose about wording and strict about substance. Prescribing
phrasing would make them a style guide; what they enforce is that a reason exists and says
something.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUITE = ROOT / "tests_pw"

#: Below this, a reason cannot be carrying why-and-what-would-fix-it. Set from the suite's
#: own shortest acceptable reasons rather than picked out of the air.
MINIMUM = 30


def _literal(node) -> str | None:
    """The text of a skip's first argument, when it can be read statically.

    Returns None when it cannot -- a name, a call, a lookup. Those are not failures: the
    best reason in this suite is a module constant, and resolving every one would mean
    importing test modules that want a browser.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str)
                       else "{}" for v in node.values)
    return None


def _skips() -> list[tuple[Path, int, str | None]]:
    found = []
    for path in sorted(SUITE.rglob("test_*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "skip"):
                arg = node.args[0] if node.args else None
                found.append((path, node.lineno, _literal(arg) if arg is not None else ""))
    return found


SKIPS = _skips()
READABLE = [(p, n, t) for p, n, t in SKIPS if t is not None]


def test_there_are_skips_to_check():
    """A scan that found none would pass for the wrong reason."""
    assert len(SKIPS) > 50, f"only {len(SKIPS)} skip() calls found; the scan is wrong"


@pytest.mark.parametrize(
    "path,line,text", READABLE,
    ids=[f"{p.parent.name}:{n}" for p, n, _ in READABLE])
def test_every_skip_says_why(path, line, text):
    """No bare ``pytest.skip()``, and nothing so short it cannot be a reason."""
    relative = path.relative_to(ROOT)
    assert text.strip(), (
        f"{relative}:{line} skips with no reason at all. The report will list a check "
        "that did not run and be unable to say why."
    )
    assert len(text.strip()) >= MINIMUM, (
        f"{relative}:{line} skips with {text.strip()!r}, which is too short to act on.\n"
        "  A reason should say what was missing, and what would make the check run -- "
        "most skips here are about the data on a shared UAT, so somebody can go and "
        "create the condition."
    )


def test_a_reason_is_a_sentence_not_a_label():
    """Measured across the suite rather than enforced one by one.

    A handful of terse reasons is fine; a suite where most of them are labels has stopped
    explaining itself. Asserting the proportion catches that drift without turning every
    individual wording into an argument.
    """
    explained = [t for _, _, t in READABLE if len(t.strip()) >= 60]
    share = len(explained) / len(READABLE) if READABLE else 0
    assert share >= 0.5, (
        f"only {len(explained)} of {len(READABLE)} skip reasons ({share:.0%}) are long "
        "enough to explain themselves. A skip that says 'nothing to check' cannot be "
        "acted on, and a suite of them is how coverage quietly shrinks."
    )


def test_the_reason_reaches_the_report():
    """The capture that was missing entirely.

    ``if report.failed and report.longrepr`` never held for a skipped report, so every
    reason went in the bin: one run reported 48 skipped checks and could not say why about
    a single one.
    """
    from framework.reporting.plugin import _skip_reason

    class _Report:
        skipped = True
        longrepr = ("tests_pw/x/test_x.py", 55,
                    "Skipped: The Store List is empty, so there is nothing to compare.")

    assert _skip_reason(_Report()) == (
        "The Store List is empty, so there is nothing to compare."), (
        "the reason is not being unwrapped from pytest's (path, line, text) tuple"
    )


def test_the_report_shows_a_skip_reason():
    """And says what a skip is, because "skipped" alone reads as "ignored"."""
    from framework.reporting.html_report import render_report

    page = render_report({
        "run_id": "x", "summary": {"total": 1, "passed": 0, "skipped": 1},
        "environment": {}, "suite": "portal",
        "tests": [{
            "nodeid": "tests_pw/a/test_a.py::test_x", "scenario": "A check",
            "module": "Store List", "case_name": "A case", "id": "TC_001",
            "outcome": "skipped", "duration": 0.1, "steps": [],
            "skip_reason": "Every Active store already has a manager, so there is no "
                           "unassigned store to open the picker from.",
        }],
    })
    assert "Every Active store already has a manager" in page
    assert "Did not run" in page
    assert "A skip is not a pass and not a failure" in page
