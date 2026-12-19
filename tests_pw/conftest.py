"""Fixtures for the Playwright suite.

Note the ``app`` override. The repository root defines an ``app`` fixture for the Selenium
engine, and a conftest closer to the tests wins over a plugin, so without this every test
here would quietly receive a Selenium App and fail with a confusing error about sidebar
labels. Overriding it here keeps converted tests reading exactly like their originals.

That same name is worth pausing on, because it caused the worst bug of this migration. On
Selenium ``app`` means the shared browser SIGNED OUT; here it means the signed-in facade.
The root conftest ordered tests by that name, so every test in this folder was moved to run
after the fresh-sign-in test, whose sign-in invalidates the shared session. Three Store List
tests then failed in a full run and passed in isolation, which reads like flakiness and is
nothing of the kind. Both ordering hooks now decide by location instead of by fixture name.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HERE = Path(__file__).resolve().parent

pytest_plugins = ["framework.pw.conftest"]


@pytest.fixture(scope="function")
def app(page):
    """A signed-in app on its own tab, backed by Playwright."""
    from framework.pw.app import App

    return App(page)


def _is_playwright_test(item) -> bool:
    try:
        raw = getattr(item, "path", None) or getattr(item, "fspath", None)
        return HERE in Path(str(raw)).parents
    except Exception:
        return False


def pytest_collection_modifyitems(session, config, items):
    """Run tests that sign in separately LAST.

    Playwright contexts are isolated from each other, but the portal's one-session-per-user
    rule is enforced on the server, and no amount of client isolation changes it: a second
    sign-in still invalidates the first. Running the fresh-sign-in test early therefore
    kills the shared session, and every test after it finds a page that never loads its
    data.

    Only this folder's tests are touched. The Selenium suite has its own hook with its own
    idea of which tests are dangerous, and the two must not reorder each other's work.

    Three groups, in this order:

      1. the engine health check, because a dead shared session should be reported once at
         the top of the run rather than twenty times as twenty different product defects
      2. everything else
      3. anything that signs in on its own
    """
    health, rest, fresh, other_engine = [], [], [], []
    for item in items:
        if not _is_playwright_test(item):
            other_engine.append(item)
            continue
        names = getattr(item, "fixturenames", ())
        if "signed_out_page" in names:
            fresh.append(item)
        elif item.module.__name__.endswith("test_engine_ready"):
            health.append(item)
        else:
            rest.append(item)
    items[:] = other_engine + health + rest + fresh
