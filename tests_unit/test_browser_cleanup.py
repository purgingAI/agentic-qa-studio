"""Every browser this suite opens gets closed, including the ones it opens and fails on.

A run against a portal answering 503 left a dozen browser windows sitting on the login page
with nothing to close them. The cause was narrow and easy to repeat: a context is only ever
closed because it reached the place that remembers it, and a sign-in that RAISES never gets
there. So each failed attempt leaked one, and the portal being down meant every attempt
failed.

The shape of the mistake matters more than the instance. It is:

    context = new_context(...)          <- created
    page = new_page(context)
    sign_in(page)                       <- can raise
    REMEMBERED[role] = context          <- never reached, so never closed

and it will be made again by anybody adding a second kind of session -- a third portal, a
different role, an API client -- because the happy path reads perfectly.

So this checks the structure rather than the behaviour: every ``new_context`` in the
fixtures must sit inside a ``try`` whose handler closes it. That is true or false from the
source, it costs a millisecond, and it does not need a browser or a portal to say so.

It deliberately does NOT check that the close succeeds, or that the browser really went
away. Those need a live browser and belong in a run, not in a preflight.
"""
import ast
from pathlib import Path

import pytest

from tests_unit._ids import case_id

ROOT = Path(__file__).resolve().parents[1]

#: Where sessions are made. Any file that opens a browser context belongs here, and a new
#: one appearing elsewhere is itself worth knowing about.
SESSION_FILES = [
    ROOT / "framework" / "pw" / "conftest.py",
]

#: The call that opens a browser window.
OPENS_A_BROWSER = "new_context"


def _function_containing(tree: ast.AST, target: ast.AST):
    """The function a node sits inside, so a failure can name it."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for child in ast.walk(node):
                if child is target:
                    return node
    return None


def _closes_a_context(handler: ast.AST) -> bool:
    """Whether this except/finally block closes something."""
    for node in ast.walk(handler):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "close"):
            return True
    return False


def _reports_the_portal_down(handler: ast.AST) -> bool:
    """Whether this handler trips the breaker instead of closing a window.

    The correct response to a failed sign-in depends on who owns the browser. One that
    opened its own context must close it; one signing in on a tab belonging to a
    session-scoped context has nothing to close, and its duty is to stop the run from
    asking a struggling server once per remaining check.
    """
    for node in ast.walk(handler):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("note_portal_is_down", "portal_looks_down")):
            return True
    return False


def _tidies_up(handler: ast.AST) -> bool:
    return _closes_a_context(handler) or _reports_the_portal_down(handler)


def _guarded_by_a_closing_handler(tree: ast.AST, call: ast.AST) -> bool:
    """Is this call inside a try whose handler tidies up after a failure?

    Tidying up means one of two things, and which one is right depends on who owns the
    browser: close the context you opened, or trip the breaker when the tab is somebody
    else's and the portal has said it is unavailable.
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        # The call has to be in the try's BODY -- a context opened inside the handler
        # itself is not protected by that handler.
        if not any(call is child for stmt in node.body for child in ast.walk(stmt)):
            continue
        if any(_tidies_up(h) for h in node.handlers):
            return True
        if node.finalbody and _tidies_up(ast.Module(body=node.finalbody,
                                                    type_ignores=[])):
            return True
    return False


def _context_calls(path: Path):
    """Every ``new_context(...)`` in a file, with the tree it came from."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == OPENS_A_BROWSER
    ]
    return tree, calls


@pytest.mark.parametrize("path", SESSION_FILES, ids=case_id)
def test_a_browser_is_opened_somewhere_this_can_see(path):
    """If nothing matches, the rest of this file would pass by checking nothing."""
    _, calls = _context_calls(path)
    assert calls, (
        f"{path.name} opens no browser context, so the checks below would pass for the "
        f"wrong reason. Has {OPENS_A_BROWSER}() been renamed?"
    )


@pytest.mark.parametrize("path", SESSION_FILES, ids=case_id)
def test_every_sign_in_tidies_up_after_itself_when_it_fails(path):
    """A sign-in that raises must not leave the window it was signing into open.

    This is the check that would have caught the dozen windows. The sign-in sits between
    opening the context and remembering it, so anything that raises in between orphans the
    browser -- and when the portal is down, that is every single attempt.

    The invariant is about the SIGN-IN, not about where the context was opened. The
    context is created first and the try wraps the call that can fail, which is the right
    way round: it is the only part that can leave things half-done.
    """
    tree, _ = _context_calls(path)

    unguarded = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "sign_in"):
            continue
        if not _guarded_by_a_closing_handler(tree, node):
            owner = _function_containing(tree, node)
            unguarded.append(
                f"{owner.name if owner else '?'}() at line {node.lineno}")

    assert not unguarded, (
        f"{path.name} signs in without closing the browser if the sign-in fails:\n  "
        + "\n  ".join(unguarded)
        + "\n\nA context is only closed because something remembers it, and a sign-in "
        "that raises never gets that far. Against a portal answering 503 this left a "
        "dozen browser windows open on the login page.\n\n"
        "The shape that works:\n"
        "    try:\n"
        "        LoginPage(page).sign_in(...)\n"
        "    except BaseException:\n"
        "        evidence = portal_looks_down(page)   # read BEFORE closing\n"
        "        try:\n"
        "            context.close()\n"
        "        except Exception:\n"
        "            pass\n"
        "        ...\n"
        "        raise\n\n"
        "BaseException rather than Exception, because pytest's Skipped does not inherit "
        "from Exception -- catching only Exception tidies up after an ordinary failure "
        "and leaks on the one that repeats."
    )


def test_a_failed_sign_in_is_caught_widely_enough_to_tidy_up():
    """``except Exception`` is not enough, and the difference is the leaking case.

    ``pytest.skip`` raises ``Skipped``, which inherits from ``BaseException`` and not from
    ``Exception``. A handler written for Exception therefore closes the window on a
    straightforward failure and leaks it on the skip -- which is the path taken every time
    the portal is down, so the one that matters.
    """
    source = (ROOT / "framework" / "pw" / "conftest.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    signing_in_handlers = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        signs_in = any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "sign_in"
            for stmt in node.body for n in ast.walk(stmt)
        )
        if not signs_in:
            continue
        for handler in node.handlers:
            if _closes_a_context(handler):
                caught = handler.type
                name = caught.id if isinstance(caught, ast.Name) else None
                signing_in_handlers.append((handler.lineno, name))

    assert signing_in_handlers, (
        "No handler around a sign_in() closes a browser context, so a failed sign-in "
        "leaves its window open."
    )
    too_narrow = [line for line, name in signing_in_handlers if name == "Exception"]
    assert not too_narrow, (
        f"The handler(s) at line(s) {too_narrow} catch only Exception. pytest's Skipped "
        "does not inherit from it, so the window leaks on exactly the path that repeats "
        "-- the portal being unavailable. Catch BaseException."
    )


# --------------------------------------------------------------------------------------
# When each role's window closes
#
# Role contexts are cached on purpose: signing in per test is what got this suite
# throttled, and the portal allows roughly a dozen sign-ins an hour. But the cache had no
# end other than the run's, so a window TC_042 finished with at minute four sat on the
# portal until minute twenty-eight -- long enough for one of them to be photographed
# showing the portal's own "you will be logged out due to inactivity" dialog.
#
# Closing too early is the worse failure of the two and it is invisible in a green run:
# it breaks one test in one module, which reads like flakiness. So the arithmetic is
# checked here, offline, against the real functions.
# --------------------------------------------------------------------------------------

class _FakeItem:
    """Just enough of a pytest item: what it asks for, and what it was given.

    It carries BOTH lists, because an item does and the difference is where the first
    version of this went wrong. ``fixturenames`` is the whole closure -- everything the
    fixtures themselves pull in -- while ``_fixtureinfo.argnames`` is what the test
    function names. ``direct`` defaults to the closure, which is the simple case.
    """

    def __init__(self, nodeid, fixtures=(), params=None, direct=None):
        self.nodeid = nodeid
        self.fixturenames = tuple(fixtures)
        argnames = tuple(fixtures if direct is None else direct)
        self._fixtureinfo = type("_Info", (), {"argnames": argnames})()
        if params is not None:
            self.callspec = type("_Spec", (), {"params": params})()


@pytest.fixture
def roles():
    """The bookkeeping from the live conftest, with its module state reset."""
    from framework.pw import conftest as mod

    mod._ITEM_ORDER.clear()
    mod._ROLE_LAST_NEEDED.clear()
    mod._ROLE_FLOOR["index"] = -1
    return mod


def test_a_partner_test_is_recognised_by_the_fixture_it_asks_for(roles):
    needed = roles._roles_an_item_needs(_FakeItem("TC_P01::x", ["partner", "ledger"]))
    assert needed == {"partner"}


def test_a_parametrised_role_is_read_from_the_parameters(roles):
    needed = roles._roles_an_item_needs(
        _FakeItem("TC_042::x", ["as_role"], {"role": "store_manager"}))
    assert needed == {"store_manager"}


def test_a_role_chosen_in_the_test_body_means_any_of_them(roles):
    """TC_042 has two checks that pick the role inside the body.

    There is no honest answer from the outside, so the answer is None -- "could be any" --
    and nothing may be closed until that test has run. Returning an empty set here would
    close a window the test is about to use.
    """
    assert roles._roles_an_item_needs(_FakeItem("TC_042::y", ["as_role"])) is None
    assert roles._roles_an_item_needs(
        _FakeItem("TC_042::z", ["as_role"], {"route": "/payouts"})) is None


def test_a_test_that_needs_no_role_needs_no_window(roles):
    assert roles._roles_an_item_needs(_FakeItem("TC_001::x", ["app", "page"])) == set()


def test_a_window_closes_after_the_last_test_that_needs_it(roles):
    """Three partner tests then two merchant ones: partner closes at the third."""
    items = [
        _FakeItem("TC_P01::a", ["partner"]),
        _FakeItem("TC_P01::b", ["partner"]),
        _FakeItem("TC_P02::a", ["partner"]),
        _FakeItem("TC_001::a", ["app"]),
        _FakeItem("TC_002::a", ["app"]),
    ]
    roles.pytest_collection_modifyitems(None, None, items)

    assert roles._ROLE_LAST_NEEDED == {"partner": 2}
    assert not roles._finished_with("partner", 0), "closed before its second test"
    assert not roles._finished_with("partner", 1), "closed before its third test"
    assert roles._finished_with("partner", 2), "held open past its last test"


def test_two_roles_close_independently(roles):
    items = [
        _FakeItem("TC_042::a", ["as_role"], {"role": "store_manager"}),
        _FakeItem("TC_042::b", ["as_role"], {"role": "sub_admin"}),
        _FakeItem("TC_042::c", ["as_role"], {"role": "sub_admin"}),
        _FakeItem("TC_P01::a", ["partner"]),
    ]
    roles.pytest_collection_modifyitems(None, None, items)

    assert roles._finished_with("store_manager", 0)
    assert not roles._finished_with("sub_admin", 0)
    assert roles._finished_with("sub_admin", 2)
    assert roles._finished_with("partner", 3)


def test_a_test_that_picks_its_own_role_keeps_every_window_open(roles):
    """The floor, and the reason it exists.

    Item 3 asks for as_role without saying which, so it could want store_manager. If the
    window had closed at item 0 -- its last NAMED use -- that test would sign in again,
    which is the throttle this caching exists to avoid, or fail.
    """
    items = [
        _FakeItem("TC_042::a", ["as_role"], {"role": "store_manager"}),
        _FakeItem("TC_001::a", ["app"]),
        _FakeItem("TC_002::a", ["app"]),
        _FakeItem("TC_042::body", ["as_role"]),
        _FakeItem("TC_003::a", ["app"]),
    ]
    roles.pytest_collection_modifyitems(None, None, items)

    assert roles._ROLE_FLOOR["index"] == 3
    assert not roles._finished_with("store_manager", 0), (
        "store_manager closed at its last named use, but a later test picks its role in "
        "the body and could ask for it"
    )
    assert roles._finished_with("store_manager", 3)


def test_teardown_closes_every_window_and_keeps_the_context_still_needed(roles, monkeypatch):
    """The hook itself, with fake contexts that record what was done to them.

    Two different closes, and the difference is the point. A role the run has finished with
    loses its CONTEXT, which signs it out. A role needed later loses only its WINDOW: the
    context stays, so the account stays signed in and the next test using it pays for a
    page creation rather than a sign-in.
    """
    closed, released = [], []

    class _Ctx:
        def __init__(self, name):
            self.name = name

        def close(self):
            closed.append(self.name)

    items = [
        _FakeItem("TC_042::a", ["as_role"], {"role": "store_manager"}),
        _FakeItem("TC_P01::a", ["partner"]),
    ]
    roles.pytest_collection_modifyitems(None, None, items)

    roles._ROLE_CONTEXTS.clear()
    roles._ROLE_CONTEXTS["store_manager"] = (_Ctx("store_manager"), "sm_page")
    roles._ROLE_CONTEXTS["partner"] = (_Ctx("partner"), "partner_page")
    monkeypatch.setattr(roles.pw_browser, "release", released.append)

    try:
        roles.pytest_runtest_teardown(items[0], items[1])

        assert closed == ["store_manager"], (
            f"after the last store_manager test, closed={closed}"
        )
        assert "store_manager" not in roles._ROLE_CONTEXTS
        assert released == ["partner_page"], (
            "the partner window is needed by a later test, so its WINDOW should close "
            f"while its context stays signed in -- released={released}"
        )
        assert "partner" in roles._ROLE_CONTEXTS, (
            "closing the window dropped the context too, which signs the partner out and "
            "costs a sign-in the next time -- the throttle this cache exists to avoid"
        )

        roles.pytest_runtest_teardown(items[1], None)
        assert closed == ["store_manager", "partner"]
        assert not roles._ROLE_CONTEXTS, "a window survived the last test that needed it"
    finally:
        roles._ROLE_CONTEXTS.clear()


def test_a_window_that_refuses_to_close_does_not_fail_the_test(roles):
    """Tidying up is not worth failing a passing test over."""
    class _Stubborn:
        def close(self):
            raise RuntimeError("target page, context or browser has been closed")

    items = [_FakeItem("TC_042::a", ["as_role"], {"role": "store_manager"})]
    roles.pytest_collection_modifyitems(None, None, items)
    roles._ROLE_CONTEXTS.clear()
    roles._ROLE_CONTEXTS["store_manager"] = (_Stubborn(), None)
    try:
        roles.pytest_runtest_teardown(items[0], None)
        assert "store_manager" not in roles._ROLE_CONTEXTS, (
            "a context that raised on close was left in the cache, so the next test would "
            "try to reuse a dead window"
        )
    finally:
        roles._ROLE_CONTEXTS.clear()


def test_an_uncollected_item_is_left_alone(roles):
    """A node the collection pass never saw says nothing about what is finished."""
    roles._ROLE_CONTEXTS.clear()
    roles._ROLE_CONTEXTS["partner"] = (object(), None)
    try:
        roles.pytest_runtest_teardown(_FakeItem("never_collected::x"), None)
        assert "partner" in roles._ROLE_CONTEXTS, (
            "an unknown nodeid closed a window on the strength of knowing nothing"
        )
    finally:
        roles._ROLE_CONTEXTS.clear()


def test_a_partner_test_is_not_mistaken_for_one_that_picks_its_own_role(roles):
    """The fault the hand-written fakes could not see, measured on the real suite.

    TC_P04 asks for a local ``profile`` fixture; that asks for ``partner``; that asks for
    ``as_role``. So "as_role" is in the CLOSURE of every partner test without any partner
    test naming it -- and reading the closure meant:

        last needed at : {'store_manager': 29, 'sub_admin': 30}     <- no partner at all
        floor          : 127 of 269        <- two windows held for a hundred extra items

    The partner fixture calls as_role("partner") with a literal, so the role is known. What
    makes a role unknowable is the TEST FUNCTION asking for as_role itself.
    """
    item = _FakeItem(
        "TC_P04::test_the_profile_loads_at_all",
        fixtures=["profile", "partner", "as_role", "browser", "ledger"],
        direct=["profile"],
    )
    needed = roles._roles_an_item_needs(item)

    assert needed is not None, (
        "a partner test was read as one that picks its role at runtime, which drags the "
        "floor to the end of the partner suite and holds every other window open with it"
    )
    assert needed == {"partner"}


def test_the_floor_is_set_only_by_a_test_that_names_as_role_itself(roles):
    """The whole-suite consequence, in miniature."""
    items = [
        _FakeItem("TC_042::named", ["as_role"], {"role": "store_manager"}),
        _FakeItem("TC_042::body", ["as_role"]),
        _FakeItem("TC_P01::a", ["partner", "as_role"], direct=["partner"]),
        _FakeItem("TC_P04::a", ["profile", "partner", "as_role"], direct=["profile"]),
    ]
    roles.pytest_collection_modifyitems(None, None, items)

    assert roles._ROLE_FLOOR["index"] == 1, (
        "the floor should be the last test that names as_role itself (item 1), not the "
        f"last partner test -- it is {roles._ROLE_FLOOR['index']}"
    )
    assert roles._ROLE_LAST_NEEDED.get("partner") == 3
    assert roles._finished_with("store_manager", 1), (
        "store_manager is held past the floor, so it would stay open for the whole "
        "partner suite"
    )
    assert not roles._finished_with("partner", 2)


def test_the_role_table_is_read_from_a_real_item_shape(roles):
    """A guard on the fallback, for the day pytest moves _fixtureinfo.

    Without argnames the code reads the function signature instead. If both ever fail it
    falls back to the closure, which is the old, wrong answer -- so this pins that the
    signature path works, since that is the one that would quietly take over.
    """
    def a_test(profile):
        pass

    item = _FakeItem("TC_P04::x", ["profile", "partner", "as_role"], direct=["profile"])
    del item._fixtureinfo
    item.function = a_test

    assert roles._fixtures_asked_for_directly(item) == {"profile"}
    assert roles._roles_an_item_needs(item) == {"partner"}


def test_a_context_keeps_its_session_when_every_window_is_closed():
    """The measured fact the whole window count rests on.

    I argued one window was impossible: the portal allows one session per user,
    localStorage is per context, so each account needs its own context -- therefore its own
    window. The last step does not follow, and this is where that is checked rather than
    reasoned about.

    If a future Playwright or Chromium ever drops context storage when the last page
    closes, every signed-in role would be silently signed out between tests and the suite
    would start signing in per test -- straight back into the portal's throttle, with the
    cause three layers from the symptom. So it is pinned here, against a real browser, with
    no portal involved.
    """
    playwright = pytest.importorskip("playwright.sync_api")

    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            context = browser.new_context()
            first = context.new_page()
            first.goto("about:blank")
            # A real origin is needed for localStorage; data: and about: have none.
            first.goto("https://example.com", wait_until="commit")
            first.evaluate("() => localStorage.setItem('token', 'kept')")

            first.close()
            assert context.pages == [], "the page did not close"

            second = context.new_page()
            second.goto("https://example.com", wait_until="commit")
            assert second.evaluate("() => localStorage.getItem('token')") == "kept", (
                "a context lost its localStorage when its last window closed. Every "
                "signed-in role in this suite would now be signed out between tests, and "
                "the suite would sign in again for each one -- which is what the portal "
                "throttles. framework/pw/browser.py release() is built on this."
            )
        finally:
            browser.close()


def test_fixtures_finish_before_the_window_closing_hook_runs(tmp_path):
    """pytest_runtest_teardown must run AFTER a test's fixtures have torn down.

    The hook closes each role's browser window. The partner fixture restores its window to
    /partner/dashboard when it tears down. If pytest ever ran them the other way round,
    that restore would happen on a closed page and every partner test would end in a
    teardown error -- a failure that would look like the portal and would not be.

    Run in a subprocess, because what is being measured is pytest's own ordering and the
    process running these checks is already inside the thing being asked about.
    """
    import subprocess
    import sys

    (tmp_path / "conftest.py").write_text(
        "import pytest\n"
        "ORDER = []\n"
        "@pytest.hookimpl(trylast=True)\n"
        "def pytest_runtest_teardown(item, nextitem):\n"
        "    ORDER.append('hook')\n"
        "@pytest.fixture(autouse=True)\n"
        "def a_fixture():\n"
        "    yield\n"
        "    ORDER.append('fixture')\n"
        "def pytest_terminal_summary(terminalreporter, exitstatus, config):\n"
        "    terminalreporter.write_line('ORDER=' + ','.join(ORDER))\n",
        encoding="utf-8",
    )
    (tmp_path / "test_x.py").write_text("def test_x():\n    pass\n", encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--no-header", "-q"],
        cwd=tmp_path, capture_output=True, text=True, timeout=120,
    )
    line = next((ln for ln in result.stdout.splitlines() if ln.startswith("ORDER=")), None)
    assert line, f"the probe did not report an order:\n{result.stdout}\n{result.stderr}"

    assert line == "ORDER=fixture,hook", (
        f"pytest teardown order changed: {line!r}, expected 'ORDER=fixture,hook'.\n"
        "framework/pw/conftest.py closes each role's browser window from "
        "pytest_runtest_teardown, and fixtures that clean up on that window -- the partner "
        "fixture restores it to /partner/dashboard -- must have finished by then. With the "
        "order reversed they would run against a closed page, and every partner test would "
        "end in a teardown error that looked like the portal and was not."
    )
