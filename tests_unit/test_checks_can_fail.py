"""Every check must be able to fail. One that cannot is worse than no check at all.

A test with no assertion passes. It appears in the count, it is green in the report, and it
reports as coverage -- while proving nothing. That is worse than an empty space, because an
empty space is visible and this is not.

Fourteen cases were written in one evening while the portal was down and none of them was
run. That is exactly the circumstance that produces a check which cannot fail: nobody saw
it go red, so nobody noticed it never could.

Three shapes are caught, and all three are decidable from the source:

  * no assertion anywhere -- the test body does something and concludes nothing;
  * an assertion on a constant -- ``assert True``, ``assert [1]``, which is a sentence
    shaped like a check;
  * every path ends in a skip -- the test cannot reach an assertion at all, so it is a
    skip wearing a test's name.

What is deliberately NOT caught: a test whose assertion only runs when data allows, with a
skip for when it does not. That is the honest shape for a shared environment and most of
this suite uses it -- a skip that says why is a finding, not a gap.
"""
import ast
from pathlib import Path

import pytest

from tests_unit._ids import case_id

ROOT = Path(__file__).resolve().parents[1]

#: Functions that end a test with a verdict, so a body containing one can fail.
VERDICTS = {"fail", "xfail", "exit"}


def _test_files() -> list[Path]:
    found = []
    for suite in ("tests_pw",):
        root = ROOT / suite
        if root.is_dir():
            found.extend(sorted(root.rglob("test_*.py")))
    return found


def _tests_in(path: Path) -> list[tuple[str, ast.FunctionDef]]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    return [(node.name, node) for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")]


def _has_assert(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Assert) for n in ast.walk(node))


def _has_verdict_call(node: ast.AST) -> bool:
    """``pytest.fail(...)`` and friends, which end a test with a result."""
    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        func = call.func
        if isinstance(func, ast.Attribute) and func.attr in VERDICTS:
            return True
        if isinstance(func, ast.Name) and func.id in VERDICTS:
            return True
    return False


def _is_constant_truthy(node: ast.expr) -> bool:
    """Whether this assertion can only ever pass.

    ``assert True``, ``assert [1]``, ``assert "x"``. Each is a sentence shaped like a check
    and decided before the program runs.
    """
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return bool(node.elts)
    if isinstance(node, ast.Dict):
        return bool(node.keys)
    return False


def _skips_unconditionally(node: ast.FunctionDef) -> bool:
    """Whether every path through this test ends in a skip before any assertion.

    Only the simple, certain case: a skip at the top level of the body with nothing
    conditional about it, and no assertion before it. A skip inside an ``if`` is the honest
    shape and is left alone.
    """
    for statement in node.body:
        if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
            call = statement.value
            func = call.func
            if isinstance(func, ast.Attribute) and func.attr == "skip":
                return True
        if _has_assert(statement) or _has_verdict_call(statement):
            return False
    return False


def _always_fails(node: ast.FunctionDef) -> bool:
    """Whether this test fails no matter what the product does.

    Only when the ``pytest.fail`` cannot be avoided: nothing before it returns early,
    branches, skips or asserts. A fail at the END of a function whose earlier paths return
    is the ordinary "none of the acceptable outcomes happened" shape, and TC_062 uses it
    correctly -- an earlier version of this check called that unfinished work, which is the
    sort of false alarm that teaches people to ignore a checker.
    """
    def scan(statements) -> bool:
        for statement in statements:
            # Anything that can divert the flow means a later fail is conditional.
            if isinstance(statement, (ast.Return, ast.If, ast.For, ast.While, ast.Try)):
                return False
            if isinstance(statement, ast.Assert):
                return False
            call = None
            if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                call = statement.value
            if call is not None and isinstance(call.func, ast.Attribute):
                if call.func.attr == "skip":
                    return False
                if call.func.attr == "fail":
                    return True
            # A `with step(...)` block is narration, so look inside it.
            if isinstance(statement, ast.With):
                if scan(statement.body):
                    return True
        return False

    return scan(node.body)


@pytest.mark.parametrize("path", _test_files(), ids=case_id)
def test_every_check_contains_a_verdict(path):
    """A test that asserts nothing passes, counts as coverage, and proves nothing."""
    silent = [
        name for name, node in _tests_in(path)
        if not _has_assert(node) and not _has_verdict_call(node)
    ]
    assert not silent, (
        f"{path.name} contains check(s) that assert nothing:\n  " + "\n  ".join(silent)
        + "\n\nEach of these passes whatever the product does, appears in the count, and "
        "is green in the report. An empty space would be more honest, because an empty "
        "space is visible."
    )


@pytest.mark.parametrize("path", _test_files(), ids=case_id)
def test_no_check_asserts_a_constant(path):
    """``assert True`` is a sentence shaped like a check."""
    constants = []
    for name, node in _tests_in(path):
        for statement in ast.walk(node):
            if isinstance(statement, ast.Assert) and _is_constant_truthy(statement.test):
                constants.append(f"{name} (line {statement.lineno})")
    assert not constants, (
        f"{path.name} asserts something that is true before the program runs:\n  "
        + "\n  ".join(constants)
    )


@pytest.mark.parametrize("path", _test_files(), ids=case_id)
def test_no_check_skips_before_it_can_decide_anything(path):
    """A test that always skips is a skip wearing a test's name.

    Conditional skips are not caught and should not be: on a shared environment, "there is
    no data for this today" is an honest answer and most of this suite relies on it.
    """
    always = [name for name, node in _tests_in(path) if _skips_unconditionally(node)]
    assert not always, (
        f"{path.name} contains check(s) that always skip:\n  " + "\n  ".join(always)
        + "\n\nA skip that says why is a finding. A test that can only ever skip is a "
        "gap wearing a test's name -- mark it coverage_gap so it is reported as ours."
    )


def test_a_pinned_gap_is_marked_as_ours_rather_than_the_products():
    """Something that always fails must say WHOSE fault it is.

    Three checks in this suite fail every time on purpose, because the work behind them is
    not finished. Reported as bug guards, they read as three product defects and somebody
    takes them to engineering. The coverage_gap marker exists for exactly that, and this
    makes sure a new one cannot quietly borrow the wrong marker.
    """
    wrong = []
    for path in _test_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
                continue
            if not _always_fails(node):
                continue
            markers = {
                (d.func if isinstance(d, ast.Call) else d).attr
                for d in node.decorator_list
                if isinstance((d.func if isinstance(d, ast.Call) else d), ast.Attribute)
            }
            if "coverage_gap" not in markers:
                wrong.append(
                    f"{path.name}::{node.name} (marked {sorted(markers) or 'nothing'})")

    assert not wrong, (
        "These checks always fail and are not marked as OUR gap:\n  " + "\n  ".join(wrong)
        + "\n\nSomething that fails whatever the product does is unfinished work, not a "
        "product defect. Mark it @pytest.mark.coverage_gap so the report says so -- "
        "otherwise it is counted as a bug and taken to engineering."
    )
