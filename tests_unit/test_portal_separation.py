"""The two portals stay separate, checked from the source in milliseconds.

``uatmerchant.example.com`` serves two different products. Merchant credentials give
transactions, stores, payouts and approvals; partner credentials give merchants,
commissions and a company profile, with no screen in common. Everything that keeps them
apart -- which folder a case lives in, which marker it carries, which module the Studio
files it under, which page objects it may touch -- is currently a convention somebody has
to remember.

Conventions get forgotten, and each of these gets forgotten in a way that is silent:

  * a partner case written without ``@pytest.mark.partner`` runs inside a MERCHANT build.
    It would sign in as a partner halfway through, and because the portal allows one
    session per user the failures would land on whatever ran next;
  * a partner case filed under the wrong module shows a Merchant badge in the Studio and
    is run by "Merchant portal" there, while ``-m partner`` in the pipeline leaves it out.
    The app and the build would disagree about what was covered;
  * a partner test importing a merchant page object compiles perfectly and fails in a
    browser, because the merchant Sidebar raises ``ValueError: Unknown sidebar item
    'Merchant Overview'`` the moment a partner asks it to navigate.

None of those needs a browser to catch. They are all true or false from the source, so
they are checked here, and a new case that breaks one is told immediately rather than at
the end of a thirteen-minute run.

This is what makes the area safe to grow. Adding partner cases should be a matter of
writing checks, not of remembering four separate rules.
"""
import ast
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

#: Where the Partner portal lives, and what the Studio files it under. The two must agree,
#: because one drives the pipeline's -m partner and the other drives the app's portal view.
PARTNER_DIR = ROOT / "tests_pw" / "partner"
PARTNER_MODULE = "Partner"
PARTNER_MARKER = "partner"

#: Modules that belong to the merchant portal. Anything a partner test imports from here
#: is a screen a partner does not have.
MERCHANT_PAGES = ("framework.pw.app", "framework.pw.pages", "framework.pw.components")


def _test_files(directory: Path) -> list[Path]:
    return sorted(directory.rglob("test_*.py")) if directory.is_dir() else []


def _all_playwright_tests() -> list[Path]:
    return sorted((ROOT / "tests_pw").rglob("test_*.py"))


def _markers_on_module(path: Path) -> set[str]:
    """Every marker in this file's module-level ``pytestmark``.

    Read from the source rather than by importing, so a file that cannot import is still
    checked -- and because importing a test module runs its decorators, which is not
    something a checker should be doing.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()
    found = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            continue
        for element in ast.walk(node.value):
            if isinstance(element, ast.Attribute):
                found.add(element.attr)
    return found


def _imports(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def _fixtures_used(path: Path) -> set[str]:
    """Every fixture name any test or fixture in this file asks for."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return set()
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            used.update(a.arg for a in node.args.args)
    return used


# --------------------------------------------------------------- the marker

def test_every_partner_test_carries_the_partner_marker():
    """Without it, a partner check runs inside a merchant build.

    That is not merely untidy. It would sign in as a partner part-way through a merchant
    run, and the portal allows one session per user -- so the damage lands on whatever ran
    next, and the failure names the wrong test entirely.
    """
    unmarked = [
        f.relative_to(ROOT).as_posix()
        for f in _test_files(PARTNER_DIR)
        if PARTNER_MARKER not in _markers_on_module(f)
    ]
    assert not unmarked, (
        "These partner tests do not carry @pytest.mark.partner, so `-m \"not partner\"` "
        "will run them inside a merchant build:\n  " + "\n  ".join(unmarked)
        + "\n\nAdd it to the module's pytestmark:\n"
        "    pytestmark = [pytest.mark.partner, pytest.mark.P1]"
    )


def test_no_merchant_test_claims_to_be_a_partner_test():
    """The marker decides what a partner build runs, so a stray one costs coverage.

    A merchant test wearing it would be excluded from every merchant build and run in the
    partner one, where its fixtures do not apply.
    """
    strays = [
        f.relative_to(ROOT).as_posix()
        for f in _all_playwright_tests()
        if PARTNER_DIR not in f.parents and PARTNER_MARKER in _markers_on_module(f)
    ]
    assert not strays, (
        "These tests carry @pytest.mark.partner and do not live in tests_pw/partner/:\n  "
        + "\n  ".join(strays)
        + "\n\nEither move them, or drop the marker."
    )


# --------------------------------------------------------------- the module

def test_every_partner_case_is_filed_under_the_partner_module():
    """The Studio's portal view and the pipeline's marker must agree about what is partner.

    They are driven by different things -- the module in the Studio, the marker in pytest
    -- so a case filed wrongly is run by one and left out by the other, and nobody can
    tell which number is right.
    """
    wrong = []
    for yaml_file in sorted(PARTNER_DIR.rglob("testcase.yaml")):
        try:
            meta = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            wrong.append(f"{yaml_file.relative_to(ROOT).as_posix()}: unreadable ({exc})")
            continue
        if (meta.get("module") or "").strip() != PARTNER_MODULE:
            wrong.append(
                f"{yaml_file.relative_to(ROOT).as_posix()}: module is "
                f"{meta.get('module')!r}, should be {PARTNER_MODULE!r}")
    assert not wrong, (
        "These partner cases are not filed under the Partner module, so the Studio shows "
        "them as merchant cases:\n  " + "\n  ".join(wrong)
    )


def test_no_case_outside_the_partner_folder_claims_the_partner_module():
    """The inverse, and the one that would put a Partner badge on a merchant case."""
    strays = []
    for suite in ("tests_pw",):
        root = ROOT / suite
        if not root.is_dir():
            continue
        for yaml_file in sorted(root.rglob("testcase.yaml")):
            if PARTNER_DIR in yaml_file.parents:
                continue
            try:
                meta = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError:
                continue
            if (meta.get("module") or "").strip() == PARTNER_MODULE:
                strays.append(yaml_file.relative_to(ROOT).as_posix())
    assert not strays, (
        f"These cases claim the {PARTNER_MODULE!r} module and do not live in "
        f"tests_pw/partner/:\n  " + "\n  ".join(strays)
    )


def test_the_partner_module_is_one_the_studio_knows():
    """A module the Studio has never heard of files its cases nowhere."""
    from studio.testcase import MODULES

    assert PARTNER_MODULE in MODULES, (
        f"{PARTNER_MODULE!r} is not in studio/testcase.py MODULES, so the Studio cannot "
        f"file a partner case. It knows: {MODULES}"
    )


# --------------------------------------------------------------- the page objects

def test_no_partner_test_reaches_for_a_merchant_page_object():
    """A partner has none of those screens, and the merchant navigation refuses them.

    Measured rather than assumed: asked to take a partner to Merchant Overview, the
    merchant portal's Sidebar raises ``ValueError: Unknown sidebar item 'Merchant
    Overview'``, because it carries the merchant's modules as a fixed list.

    An import like that compiles perfectly and fails forty seconds into a browser session,
    so it is worth catching here.
    """
    offenders = []
    for path in _test_files(PARTNER_DIR):
        bad = [m for m in _imports(path)
               if any(m == p or m.startswith(p + ".") for p in MERCHANT_PAGES)]
        if bad:
            offenders.append(f"{path.relative_to(ROOT).as_posix()}: {bad}")
    assert not offenders, (
        "These partner tests import merchant page objects:\n  " + "\n  ".join(offenders)
        + "\n\nThe partner portal has its own: framework/pw/partner/pages.py, reached "
        "through the `partner` fixture."
    )


def test_partner_tests_use_the_partner_fixture_rather_than_app():
    """``app`` is the merchant facade. A partner test using it would be on the wrong portal.

    It would also sign in as the merchant Admin, which is a different user and a different
    session -- so the test would pass while checking entirely the wrong product.
    """
    offenders = [
        f.relative_to(ROOT).as_posix()
        for f in _test_files(PARTNER_DIR)
        if "app" in _fixtures_used(f)
    ]
    assert not offenders, (
        "These partner tests ask for the `app` fixture, which is the MERCHANT facade "
        "signed in as the merchant Admin:\n  " + "\n  ".join(offenders)
        + "\n\nUse the `partner` fixture instead."
    )


def test_no_merchant_test_asks_for_the_partner_fixture():
    """It would sign a partner in mid-run, and the portal allows one session per user."""
    offenders = [
        f.relative_to(ROOT).as_posix()
        for f in _all_playwright_tests()
        if PARTNER_DIR not in f.parents and "partner" in _fixtures_used(f)
    ]
    assert not offenders, (
        "These merchant tests ask for the `partner` fixture:\n  " + "\n  ".join(offenders)
        + "\n\nIf they are about the partner portal they belong in tests_pw/partner/."
    )


# --------------------------------------------------------------- it can be run

def test_both_portals_can_be_selected_on_their_own():
    """`-m partner` and `-m "not partner"` must each select something, and not each other.

    This is what the pipeline's -Portal switch and the Studio's portal view both rest on.
    If either selected nothing, a build would report success having run no checks at all.
    """
    partner_files = _test_files(PARTNER_DIR)
    assert partner_files, (
        "There are no partner tests at all, so `-Portal partner` would run nothing and "
        "report success."
    )

    merchant_files = [f for f in _all_playwright_tests() if PARTNER_DIR not in f.parents]
    assert merchant_files, "There are no merchant tests."

    overlap = set(partner_files) & set(merchant_files)
    assert not overlap, f"These files are in both selections: {overlap}"


def test_the_partner_marker_is_declared():
    """--strict-markers is on, so an undeclared marker fails the whole run at collection."""
    ini = (ROOT / "pytest.ini").read_text(encoding="utf-8")
    assert f"{PARTNER_MARKER}:" in ini, (
        f"The {PARTNER_MARKER!r} marker is not declared in pytest.ini. The suite runs with "
        "--strict-markers, so every test using it fails at collection."
    )


def test_the_pipeline_can_build_either_portal():
    """The -Portal switch exists and maps to the marker, or the build definition is a lie."""
    script = (ROOT / "pipeline.ps1").read_text(encoding="utf-8")
    assert "$Portal" in script, (
        "pipeline.ps1 has no -Portal switch, so neither portal can be built on its own."
    )
    for expected in ('"partner"', '"not partner"'):
        assert expected in script, (
            f"pipeline.ps1 never maps -Portal to {expected}, so the switch cannot do what "
            "it says."
        )


@pytest.mark.parametrize("folder", sorted(
    p.name for p in PARTNER_DIR.iterdir() if p.is_dir() and not p.name.startswith((".", "_"))
) if PARTNER_DIR.is_dir() else [])
def test_every_partner_case_is_runnable_from_the_studio(folder):
    """The Studio runs a case by its folder key, so the key has to resolve to real code.

    A case the app lists and cannot run is worse than one it does not list: somebody
    selects it, presses Run, and gets a failure about a path.
    """
    from studio.store_fs import TestCaseStore

    key = f"partner/{folder}"
    store = TestCaseStore()
    case = store.get(key)
    assert case is not None, (
        f"The Studio cannot load {key!r}, so it cannot list or run it."
    )
    assert case.has_code, f"{case.id} has no test file, so the Studio cannot run it."
    assert "playwright" in case.engines, (
        f"{case.id} reports engines {case.engines}. The partner portal is Playwright-only, "
        "and a case with no engine cannot be selected in the app."
    )
    assert store.path_of(key).is_dir(), f"{key!r} does not resolve to a folder on disk."
