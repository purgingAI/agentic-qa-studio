"""Root fixtures: the few things every suite shares.

This file was 570 lines, and almost all of it belonged to the Selenium engine -- the
driver, the shared signed-in session, the ``app`` and ``authed_app`` facades, the overlay
cleanup, and two hooks whose first act was to check whether the test was a Selenium one and
return if it was not.

Selenium was retired once Playwright covered every case it had: 65 cases and 269 checks
against 27 and 27, every Selenium case present, and the only engine with the partner portal
at all. What was left here afterwards was this.

The Playwright suite keeps its own fixtures in ``framework/pw/conftest.py``, which
``tests_pw/conftest.py`` registers as a plugin. Nothing here is engine-specific any more.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from framework.config import settings              # noqa: E402


def pytest_report_header(config):
    """What was run, and against what, at the top of every run."""
    return [
        f"OpenWallet Test Studio  |  env={settings.env_name}  target={settings.base_url}",
        f"browser={settings.browser} headless={settings.headless} slow_mo={settings.slow_mo_ms}ms",
    ]


@pytest.fixture(autouse=True)
def _fail_fast_on_missing_credentials(request):
    """Give a clear message instead of a confusing UI timeout.

    Marked ``nocreds`` exempts a test: the offline checks need no account, and skipping
    them on a machine without one would hide the suite's own problems behind a
    configuration message.
    """
    if request.node.get_closest_marker("nocreds"):
        return
    if not settings.username or not settings.password:
        pytest.skip(
            "P10_USER / P10_PASS are not configured. Copy .env.example to .env and fill them in."
        )
