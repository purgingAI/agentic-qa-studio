"""TC_001 -- A valid sign-in lands on the Dashboard.

This is the test that used to endanger the whole run on the Selenium engine. It signed the
shared browser out, so a single refused sign-in cascaded into fourteen unrelated failures.

Here it gets its own browser context, which removes the client-side half of that problem.
The server-side half does not go away and should not be assumed away: the portal allows one
session per user, so signing in here still invalidates the shared session that every other
test is using. That is why this runs last, and why the fixture donates the session it
creates to the next run instead of throwing it away.
"""
import pytest

from framework.pw.pages.login_page import LoginPage
from framework.reporting.recorder import step

pytestmark = [pytest.mark.smoke, pytest.mark.P1]


def test_signing_in_from_scratch_works(signed_out_page):
    login = LoginPage(signed_out_page)

    with step("Open the sign-in page in a browser with no session"):
        login.open()
        assert login.is_loaded(), "The login form did not render"
        assert not login.looks_signed_in(), "This context was supposed to start signed out"

    with step("Sign in with valid credentials"):
        login.sign_in()

    with step("Verify a real access token was issued"):
        token = login.access_token()
        assert token, "No access token was stored after signing in"
        # A length check rather than a decode: the point is to catch a placeholder or an
        # error string being stored where a token belongs, which has happened.
        assert len(token) > 100, f"The access token looks too short to be real ({len(token)})"

    with step("Verify the Dashboard is reached and can actually fetch data"):
        assert "/dashboard" in signed_out_page.url, (
            f"Signing in should land on the Dashboard, got {signed_out_page.url!r}"
        )
        assert login.wait_for_wallet_balance(), (
            "The Dashboard rendered but its wallet balance never arrived. Landing on the "
            "right route is not the same as having a session that works."
        )
