"""Is the engine itself healthy? Deliberately the first thing that runs.

Not a product test case, which is why it has no testcase.yaml and no TC number. It answers
one question before any real test spends time on the portal: does the shared session this
whole suite depends on actually work?

That question is worth asking on its own because of how it fails otherwise. A dead shared
session does not announce itself; it produces a screen that renders its shell, never loads
its data, and times out forty seconds later with "element not visible". Twenty tests each
report that separately and every one of them looks like a product defect. This test turns
that into a single honest sentence at the top of the run.
"""
import pytest

from framework.pw.pages.login_page import LoginPage
from framework.reporting.recorder import step

pytestmark = [pytest.mark.smoke]


def test_the_shared_session_can_fetch_data(page):
    login = LoginPage(page)

    with step("Load the Dashboard on the shared session"):
        working = login.is_working()

    with step("Verify it returned real data, not just the right route"):
        assert working, (
            "The shared session could not render the Dashboard's wallet balance, which is "
            "fetched from the API. Either the sign-in failed or the restored session is one "
            "the server has already discarded. Every test after this one would fail for "
            "that reason alone."
        )
        assert "/dashboard" in page.url, f"Expected the Dashboard, got {page.url!r}"
