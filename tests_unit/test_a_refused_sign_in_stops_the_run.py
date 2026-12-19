"""One refused sign-in must not be reported as hundreds of product failures.

A full run produced this:

    8 failed, 44 passed, 13 skipped, 201 errors
    unexpected: 185        pass rate: 16.5%

Every one of the 201 errors was the same sentence -- "Sign-in did not complete within 60s"
-- and the run took seven minutes, not 201 x 60 seconds. That arithmetic is the whole
story: ``signed_in_context`` is session-scoped, so ONE refusal was cached by pytest and
re-reported as a setup error against every check that needed it.

Three things were wrong and only the first is cosmetic:

  * the number is a lie. Nothing failed 201 times.
  * errors count as unexpected failures, so the summary blamed the product for a throttled
    login.
  * the cause was in the traceback of all 201 and named in none of them.

There was a guard against exactly this. It lived in the root conftest, applied to the whole
run, and was deleted with the Selenium suite because it imported a Selenium module:

    if login_page.LOGIN_FAILURES >= 2:
        pytest.skip("the portal has refused N logins this run ...")

The Playwright side never had an equivalent, and PORTAL_DOWN does not cover it: that keys
on the portal LOOKING unavailable -- a 503, a maintenance page -- and a throttled sign-in
looks like nothing at all. The login page renders perfectly and the submission never
completes. Refusal has to be counted, not recognised.

These checks are structural and offline. What they pin is that the paths exist and the
reasons say something; whether the portal is throttling today is not a thing a unit test
can know.
"""
import ast
import inspect
from pathlib import Path

import pytest
from _pytest.outcomes import Skipped

from framework.pw import conftest as pw_conftest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "framework" / "pw" / "conftest.py").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _clean_counter():
    """Each check starts from no refusals, and leaves none behind."""
    before = dict(pw_conftest.SIGN_IN_REFUSALS)
    pw_conftest.note_sign_in_worked()
    yield
    pw_conftest.SIGN_IN_REFUSALS.update(before)


def test_a_refusal_is_counted():
    pw_conftest.note_sign_in_refused("TimeoutError: Sign-in did not complete within 60s")
    assert pw_conftest.SIGN_IN_REFUSALS["count"] == 1
    assert "60s" in pw_conftest.SIGN_IN_REFUSALS["last"]


def test_one_refusal_does_not_stop_the_run():
    """A slow network, or a session that expired at an awkward moment, is survivable."""
    pw_conftest.note_sign_in_refused("one bad moment")
    pw_conftest.stop_if_the_portal_keeps_refusing()      # must not raise


def test_two_refusals_in_a_row_stop_it():
    pw_conftest.note_sign_in_refused("TimeoutError: Sign-in did not complete within 60s")
    pw_conftest.note_sign_in_refused("TimeoutError: Sign-in did not complete within 60s")

    # Skipped, not Exception. pytest's Skipped inherits from BaseException, so
    # pytest.raises(Exception) does not catch it -- the skip propagated and this check was
    # itself reported as skipped, proving nothing while looking deliberate. The same
    # inheritance is why as_role catches BaseException to avoid leaking browser windows.
    with pytest.raises(Skipped) as caught:
        pw_conftest.stop_if_the_portal_keeps_refusing()

    reason = str(caught.value)
    assert "refused 2 sign-ins" in reason, reason
    assert "not a result about the product" in reason.lower() or \
           "nothing here is a result" in reason.lower(), reason
    assert "wait" in reason.lower(), "the message does not say what to do about it"
    assert "60s" in reason, "the message does not say what actually happened"


def test_a_success_clears_the_count():
    """Otherwise two unlucky moments an hour apart would stop a healthy run."""
    pw_conftest.note_sign_in_refused("one")
    pw_conftest.note_sign_in_worked()
    pw_conftest.note_sign_in_refused("two")
    pw_conftest.stop_if_the_portal_keeps_refusing()      # must not raise


def test_every_sign_in_path_is_guarded():
    """Three places sign in, and all three must count what happens.

    Read from the source because the alternative is driving a browser. What matters is
    structural: each call site is wrapped in the counting.
    """
    assert SOURCE.count("note_sign_in_worked()") >= 3, (
        "a sign-in path does not reset the refusal count on success, so one bad moment "
        "early in a run would stop everything after it"
    )
    assert SOURCE.count("note_sign_in_refused(") >= 3, (
        "a sign-in path does not count its refusals, so the run will keep asking"
    )
    assert SOURCE.count("stop_if_the_portal_keeps_refusing()") >= 2, (
        "a sign-in path does not check the count before trying again"
    )


def test_the_shared_session_skips_rather_than_errors():
    """The specific regression: a session-scoped failure is reported once per test.

    Raising from signed_in_context turned one refusal into 201 setup errors, of which 185
    were counted as unexpected failures. Skipping propagates as a skip, which is what it
    is.
    """
    source = inspect.getsource(pw_conftest.signed_in_context)
    assert "pytest.skip(" in source, (
        "signed_in_context no longer skips when sign-in is refused; it will raise, and "
        "pytest will re-report that as a setup ERROR against every check in the run"
    )
    assert "a result about the" in source, (
        "the skip no longer says that nothing in the run is about the product"
    )
    assert "throttl" in source.lower(), (
        "the skip no longer names the usual cause, which is what a reader needs"
    )

    tree = ast.parse(source.lstrip())
    raises = [n for n in ast.walk(tree)
              if isinstance(n, ast.Raise) and n.exc is None]
    assert not raises, (
        "signed_in_context still re-raises a refused sign-in somewhere, which brings the "
        "201 errors back"
    )
