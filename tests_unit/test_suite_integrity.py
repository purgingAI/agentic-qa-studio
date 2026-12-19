"""The suite checking itself: every reference resolves, every case is properly declared.

No browser, no portal. These run in a second and catch the class of mistake that otherwise
costs a whole run to discover -- a test that calls a page-object method which does not
exist fails forty seconds into a browser session, and only if that line is reached.

Written after making exactly that mistake three times in one day: calling
``enabled_methods()`` when the method is ``enabled_auth_methods()``, ``platform_options()``
when it is ``platforms()``, and ``sidebar.entries()`` when it is ``sidebar.items()``. Two of
those survived until something happened to run. On a day when the portal is down, nothing
would have caught them at all.

The checks are deliberately about things that are TRUE OR FALSE without a browser:

  * every ``app.<screen>.<method>(...)`` in a test resolves to a real method
  * every test case folder has a testcase.yaml, and its id matches its folder
  * every marker a test uses is declared in pytest.ini, so --strict-markers cannot bite
  * no test case folder is missing its test file

What they deliberately do NOT check is whether a SELECTOR matches anything, which needs the
site. The point is to spend no browser time on mistakes that are visible from the source.
"""
import ast
import re
from pathlib import Path

import pytest
import yaml

from tests_unit._ids import case_id

ROOT = Path(__file__).resolve().parents[1]
SUITES = [ROOT / "tests", ROOT / "tests_pw"]

#: Each engine, with the facade that defines app.<screen> and the folders holding the
#: classes behind those names. Kept apart on purpose: the two engines have DIFFERENT
#: classes behind the same screen names, so resolving a Selenium test against Playwright
#: page objects would produce confident nonsense in both directions.
ENGINES = {
    "playwright": {
        "suite": ROOT / "tests_pw",
        "facade": ROOT / "framework" / "pw" / "app.py",
        "sources": [ROOT / "framework" / "pw" / "pages",
                    ROOT / "framework" / "pw" / "components",
                    ROOT / "framework" / "pw" / "base_page.py"],
    },
    "selenium": {
        "suite": ROOT / "tests",
        "facade": ROOT / "framework" / "app.py",
        "sources": [ROOT / "framework" / "pages",
                    ROOT / "framework" / "components",
                    ROOT / "framework" / "base_page.py"],
    },
}


def case_folders() -> list[Path]:
    """Every test case directory across both suites."""
    found = []
    for suite in SUITES:
        if suite.exists():
            found.extend(sorted(p for p in suite.rglob("TC_*") if p.is_dir()))
    return found


def test_cases_exist_to_check():
    assert case_folders(), "No test case folders were found, so these checks prove nothing."


# ------------------------------------------------------- declarations


@pytest.mark.parametrize("folder", case_folders(), ids=case_id)
def test_every_case_has_a_test_file(folder):
    code = list(folder.glob("test_*.py"))
    assert code, (
        f"{folder.relative_to(ROOT)} has no test_*.py, so the Studio lists a case that "
        "cannot be run."
    )


@pytest.mark.parametrize("folder", case_folders(), ids=case_id)
def test_every_case_declares_itself(folder):
    """A case with no testcase.yaml is invisible to the Studio."""
    meta = folder / "testcase.yaml"
    assert meta.exists(), (
        f"{folder.relative_to(ROOT)} has no testcase.yaml, so it runs from the command line "
        "and does not appear in the app at all."
    )
    try:
        raw = yaml.safe_load(meta.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        pytest.fail(
            f"{folder.name}/testcase.yaml is not valid YAML, so the Studio cannot list "
            f"this case at all.\n  {exc}\n"
            "  The usual cause is a colon followed by a space inside an unquoted "
            "description or prompt. Wrap the value in >- or quote it."
        )
    for field in ("id", "name", "module", "priority"):
        assert raw.get(field), (
            f"{folder.name}/testcase.yaml has no {field!r}, so the app cannot list it "
            "properly."
        )


@pytest.mark.parametrize("folder", case_folders(), ids=case_id)
def test_the_declared_id_matches_the_folder(folder):
    """A mismatch makes a case impossible to find by the name people call it."""
    meta = folder / "testcase.yaml"
    if not meta.exists():
        pytest.skip("covered by test_every_case_declares_itself")
    try:
        raw = yaml.safe_load(meta.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        pytest.skip("covered by test_every_case_declares_itself")
    declared = str(raw.get("id", ""))
    expected = folder.name.split("_")[0] + "_" + folder.name.split("_")[1]
    assert declared == expected, (
        f"{folder.name} declares id {declared!r}. The folder says {expected!r}, and the "
        "two are used interchangeably when anyone talks about a case."
    )


def test_no_two_cases_claim_the_same_id():
    """Within a suite. The same id across both engines is the point -- it is one case."""
    for suite in SUITES:
        if not suite.exists():
            continue
        seen = {}
        for folder in sorted(p for p in suite.rglob("TC_*") if p.is_dir()):
            case_id = "_".join(folder.name.split("_")[:2])
            if case_id in seen:
                pytest.fail(
                    f"{suite.name} has two cases claiming {case_id}: "
                    f"{seen[case_id].name} and {folder.name}. Whichever the app lists, the "
                    "other is unreachable."
                )
            seen[case_id] = folder


# ------------------------------------------------------------- markers


def declared_markers() -> set:
    ini = (ROOT / "pytest.ini").read_text(encoding="utf-8")
    block = ini.split("markers =", 1)[1].split("filterwarnings", 1)[0]
    return {line.strip().split(":")[0].strip()
            for line in block.splitlines() if line.strip()}


def markers_used_in(path: Path) -> set:
    """Every pytest.mark.X named in a file, however it is written."""
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r"pytest\.mark\.([a-zA-Z_][a-zA-Z0-9_]*)", text))


@pytest.mark.parametrize(
    "test_file",
    [f for suite in SUITES if suite.exists() for f in sorted(suite.rglob("test_*.py"))],
    ids=case_id)
def test_every_marker_used_is_declared(test_file):
    """pytest runs with --strict-markers, so an undeclared marker aborts collection.

    Aborting collection does not fail one test: it stops the whole suite from running, which
    in a pipeline looks like a broken build rather than a typo.
    """
    known = declared_markers() | {"parametrize", "skip", "skipif", "xfail", "usefixtures"}
    used = markers_used_in(test_file)
    unknown = sorted(used - known)
    assert not unknown, (
        f"{test_file.name} uses markers that pytest.ini does not declare: {unknown}\n"
        "With --strict-markers this aborts collection for the WHOLE suite, not just this "
        "file. Declare them in pytest.ini."
    )


# ------------------------------------------------- references resolve


def _python_files(paths) -> list:
    """Every .py under these paths, whether each is a folder or a single file."""
    found = []
    for path in paths:
        if path.is_dir():
            found.extend(sorted(path.glob("*.py")))
        elif path.exists():
            found.append(path)
    return found


def _members_of(node: ast.ClassDef) -> set:
    """Everything callable or assignable that this class body defines itself."""
    return {
        n.name for n in node.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    } | {
        n.target.id for n in node.body
        if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name)
    } | {
        t.id for n in node.body if isinstance(n, ast.Assign)
        for t in n.targets if isinstance(t, ast.Name)
    }


def page_object_methods(engine: str) -> dict:
    """Every page class in this engine and everything it has, INCLUDING what it inherits.

    Parsed rather than imported, so it says what is written in the files and needs no
    browser anywhere near it.

    Inheritance is resolved because the first version did not, and reported three correct
    tests as broken: is_visible and current_route live on BasePage. A checker that cries
    wolf teaches people to skip its output, taking the real findings with it.
    """
    own, bases = {}, {}
    for path in _python_files(ENGINES[engine]["sources"]):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                own[node.name] = _members_of(node)
                bases[node.name] = [b.id for b in node.bases if isinstance(b, ast.Name)]

    def resolved(name: str, seen=None) -> set:
        seen = seen or set()
        if name in seen or name not in own:
            return set()
        seen.add(name)
        members = set(own[name])
        for base in bases.get(name, []):
            members |= resolved(base, seen)
        return members

    return {name: resolved(name) for name in own}


def app_screens(engine: str) -> dict:
    """What ``app.<name>`` resolves to, read from this engine's App facade."""
    facade = ENGINES[engine]["facade"]
    if not facade.exists():
        return {}
    tree = ast.parse(facade.read_text(encoding="utf-8"))
    screens = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.returns is not None:
            if isinstance(node.returns, ast.Name):
                screens[node.name] = node.returns.id
            elif isinstance(node.returns, ast.Constant) and isinstance(node.returns.value, str):
                screens[node.name] = node.returns.value
    return screens


#: app.<screen>.<method>( -- the shape almost every test uses.
_CALL = re.compile(r"\bapp\.([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\s*\(")


def fixtures_returning_a_screen(tree: ast.Module, screens: dict) -> dict:
    """Fixtures in this file that hand back ``app.<screen>``, as {fixture: class name}.

    Five fixtures in this suite do exactly this -- ``return app.user_management`` -- and
    every call a test makes on one of them was invisible to the checker below. That is not
    a theoretical gap: TC_040 shipped a call to ``assigned_stores_on_form()``, which does
    not exist, and the suite was green.

    Strict on purpose. A fixture qualifies only when EVERY return in it is exactly
    ``app.<screen>`` and they all agree. A fixture that returns a dict, a tuple, or one of
    two different screens depending on a branch is left unresolved, because the point is to
    read what the source says rather than to guess -- and a checker that cries wolf teaches
    people to skip its output.
    """
    found = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        is_fixture = any(
            (d.func if isinstance(d, ast.Call) else d).attr == "fixture"
            for d in node.decorator_list
            if isinstance((d.func if isinstance(d, ast.Call) else d), ast.Attribute)
        )
        if not is_fixture:
            continue

        returned = set()
        for child in ast.walk(node):
            if not isinstance(child, ast.Return) or child.value is None:
                continue
            value = child.value
            if (isinstance(value, ast.Attribute)
                    and isinstance(value.value, ast.Name)
                    and value.value.id == "app"):
                returned.add(value.attr)
            else:
                returned.add(None)          # something else: do not resolve this fixture

        if len(returned) == 1:
            screen = returned.pop()
            if screen and screen in screens:
                found[node.name] = screens[screen]
    return found


def _every_test_file() -> list:
    """(engine, path) for every test file in both suites."""
    out = []
    for engine, spec in ENGINES.items():
        suite = spec["suite"]
        if suite.exists():
            out.extend((engine, f) for f in sorted(suite.rglob("test_*.py")))
    return out


@pytest.mark.parametrize("engine,test_file", _every_test_file(),
                         ids=lambda v: v.name if hasattr(v, "name") else str(v))
def test_every_page_object_call_resolves(engine, test_file):
    """``app.store_list.rows()`` must name a method that exists.

    This is the check that pays for the file. A call to a method that is not there fails
    deep inside a browser session, forty seconds in, and only if that line is reached at
    all -- so a typo in a rarely-taken branch can sit undetected for weeks. Here it is a
    millisecond.

    Only ``app.<screen>.<method>()`` is checked, because that is the shape with a knowable
    answer. Calls on a local variable are left alone: this would have to guess what the
    variable holds, and a wrong guess would be a false failure, which is worse than no check.
    """
    screens = app_screens(engine)
    classes = page_object_methods(engine)
    text = test_file.read_text(encoding="utf-8")

    broken = []
    for screen, method in _CALL.findall(text):
        class_name = screens.get(screen)
        if class_name is None or class_name not in classes:
            continue            # not a screen this checker can resolve; say nothing
        if method not in classes[class_name]:
            broken.append(f"app.{screen}.{method}()  --  {class_name} has no {method!r}")

    assert not broken, (
        f"{test_file.name} ({engine}) calls page-object methods that do not exist:\n  "
        + "\n  ".join(broken)
        + "\n\nThis fails deep in a browser session, if that line is reached at all. "
        "Check the method name against the page object."
    )


@pytest.mark.parametrize("engine,test_file", _every_test_file(),
                         ids=lambda v: v.name if hasattr(v, "name") else str(v))
def test_every_call_through_a_fixture_resolves(engine, test_file):
    """``viewer_form.assigned_stores()`` must exist, when viewer_form IS a page object.

    The check above covers ``app.<screen>.<method>()``. This covers the other shape the
    suite uses: a fixture that sets a screen up and hands it over, which five cases do.
    Without this the methods those tests call were never verified, and a wrong name sat in
    TC_040 through a full green run.
    """
    screens = app_screens(engine)
    classes = page_object_methods(engine)
    if not screens or not classes:
        pytest.skip(f"No App facade or page objects found for {engine}.")

    tree = ast.parse(test_file.read_text(encoding="utf-8"))
    handed_over = fixtures_returning_a_screen(tree, screens)
    if not handed_over:
        pytest.skip(f"{test_file.name} has no fixture that returns a page object.")

    broken = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
            continue
        # Which of this test's arguments are page objects, by name.
        bound = {a.arg: handed_over[a.arg] for a in node.args.args if a.arg in handed_over}
        if not bound:
            continue
        for call in ast.walk(node):
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                continue
            receiver = call.func.value
            if not isinstance(receiver, ast.Name) or receiver.id not in bound:
                continue
            class_name = bound[receiver.id]
            if class_name not in classes:
                continue
            if call.func.attr not in classes[class_name]:
                broken.append(
                    f"line {call.lineno}: {receiver.id}.{call.func.attr}()  --  "
                    f"{class_name} has no {call.func.attr!r}"
                )

    assert not broken, (
        f"{test_file.name} ({engine}) calls methods that do not exist on the page object "
        f"its fixture hands over:\n  " + "\n  ".join(broken)
        + "\n\nThe fixture returns app.<screen>, so the class is known. This fails deep "
        "in a browser session, if that line is reached at all."
    )
