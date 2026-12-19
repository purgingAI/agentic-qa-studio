"""Browser and context management for the Playwright engine.

Why a second engine rather than a rewrite in place
--------------------------------------------------
The Selenium suite works and finds real defects. Replacing it in one step would mean
having neither a working suite nor a finished new one, with a delivery deadline in the
same week. So this package grows alongside it, page object by page object, and each one is
proven green on Playwright before the old path stops being used.

What Playwright changes, concretely
-----------------------------------
Most of ``framework/waits.py`` stops being necessary. Playwright waits for an element to be
attached, visible, stable and enabled before acting on it, which is the thing the Selenium
layer had to be taught by hand -- network-idle probes, a MutationObserver for rendering,
element-stability polling. Roughly half the bugs found in this framework so far lived in
that hand-rolled waiting, and none of them can recur here because the code is gone.

Two other wins matter for this project specifically:

* the browser is bundled and version-matched, so a Chrome auto-update can no longer strand
  the suite behind a mismatched driver, which happened twice
* ``storage_state`` is a first-class way to save and restore a signed-in session, replacing
  the localStorage replay written by hand -- including the trap that a replayed token can
  be accepted locally while the server has already discarded it
"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path

from playwright.sync_api import Browser, BrowserContext, Page, Playwright

from framework.config import settings

ROOT = Path(__file__).resolve().parent.parent.parent

#: Where a signed-in session is kept between runs. Playwright writes cookies and origin
#: storage here, which is the whole session for this portal -- it uses no auth cookies, so
#: everything that matters lives in localStorage.
STATE_FILE = ROOT / ".auth" / "portal.json"

#: The one localStorage key that IS the session. If this is absent, the state file may be
#: perfectly valid JSON and still describe a signed-out browser.
SESSION_KEY = "logged-user"


def _holds_a_session(state: dict) -> bool:
    """Whether a storage state actually contains a portal session.

    Worth its own function because "the file exists" and "the file holds a session" are
    different questions, and treating them as the same one cost a full day of confusing
    runs. Playwright happily writes ``{"cookies": [], "origins": []}`` for a context that
    never signed in: thirty valid bytes describing nothing. Restoring that produces a
    signed-out browser which then spends twenty seconds proving it cannot reach the
    dashboard, and the run pays for a fresh sign-in while reporting that it reused a
    session.
    """
    return _session_token(state) is not None


def _session_token(state: dict) -> str | None:
    """The access token inside a storage state, if there is one."""
    for origin in state.get("origins") or []:
        for item in origin.get("localStorage") or []:
            if item.get("name") != SESSION_KEY or not item.get("value"):
                continue
            try:
                payload = json.loads(item["value"])
            except (TypeError, ValueError):
                return None
            return payload.get("accessToken") or payload.get("access_token") or None
    return None


def _expiry_of(token: str) -> float | None:
    """When a JWT stops being accepted, as a Unix timestamp, or None if it will not say.

    Read rather than verified. Nothing here trusts the token; the claim is used only to
    decide whether it is worth ASKING the portal about it, and the portal remains the only
    authority on the answer.
    """
    try:
        body = token.split(".")[1]
        body += "=" * (-len(body) % 4)
        return float(json.loads(base64.urlsafe_b64decode(body))["exp"])
    except Exception:
        return None


def saved_session_age() -> str:
    """How much life the saved token has left, phrased for a run report."""
    expiry = saved_session_expires_at()
    if expiry is None:
        return "with no stated expiry"
    remaining = expiry - time.time()
    if remaining <= 0:
        return f"expired {abs(remaining) / 60:.0f} minutes ago"
    if remaining < 90:
        return "within a minute or so of expiring"
    return f"good for another {remaining / 60:.0f} minutes"


def launch(playwright: Playwright) -> Browser:
    """Start the browser this run will use.

    Headed by default, because watching the run is a feature here rather than a debugging
    aid: it is demonstrated to people, and a step that cannot be seen cannot be explained.
    """
    return playwright.chromium.launch(
        headless=settings.headless,
        args=["--start-maximized"] if not settings.headless else [],
        # slow_mo is Playwright's own pacing, and it applies to every action without the
        # framework having to sprinkle sleeps through the page objects.
        slow_mo=settings.action_pause_ms if not settings.headless else 0,
    )


def new_context(browser: Browser, *, use_saved_session: bool = True) -> BrowserContext:
    """Open an isolated context, reusing a saved sign-in when one is available.

    A context is Playwright's equivalent of a separate browser profile: its own cookies,
    its own storage, its own session. That matters for where this suite is going -- Admin Console
    and the Merchant Portal will each need their own sign-in, and contexts give that
    without launching a second browser or fighting the portal's one-session-per-user rule.
    """
    # Match the real window rather than forcing a viewport.
    #
    # Setting viewport={"width": 1920, "height": 1080} makes Playwright size the PAGE to
    # that regardless of the display, so on a smaller screen the window is larger than the
    # monitor and has to be scrolled to be seen. no_viewport hands sizing back to the
    # window, which --start-maximized has already matched to the screen. Headless has no
    # window to match, so it keeps an explicit size.
    width, height = settings.window_size
    context = browser.new_context(
        no_viewport=not settings.headless,
        viewport={"width": width, "height": height} if settings.headless else None,
        storage_state=str(STATE_FILE)
        if use_saved_session and saved_session_exists()
        else None,
        ignore_https_errors=True,
    )
    context.set_default_timeout(settings.timeout * 1000)
    context.set_default_navigation_timeout(60_000)
    return context


def _saved_state() -> dict | None:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def saved_session_expires_at() -> float | None:
    """When the saved token stops being accepted, or None if that cannot be read."""
    state = _saved_state()
    token = _session_token(state) if state else None
    return _expiry_of(token) if token else None


def saved_session_is_worth_trying(margin_seconds: float = 30.0) -> bool:
    """Whether the saved session is worth asking the portal about.

    Three separate questions hide behind "is there a saved session", and answering them as
    one is expensive. There must be a file; it must hold a token; and the token must not
    have expired already.

    The last of those is the one that pays. This portal issues access tokens that live
    fifteen minutes and its app never uses the refresh token it stores alongside them, so a
    session saved by a run half an hour ago is certainly dead. Asking the portal anyway
    costs a navigation and twenty-five seconds of watching a dashboard that will never
    populate, every single run, to learn what the token itself already said. The margin
    exists because a token with ten seconds left will expire mid-test.
    """
    state = _saved_state()
    if state is None or not _holds_a_session(state):
        return False
    expiry = saved_session_expires_at()
    if expiry is None:
        return True          # unreadable expiry is not evidence of death; ask the portal
    return expiry - time.time() > margin_seconds


def saved_session_exists() -> bool:
    """Whether the state file holds a session at all, expired or not."""
    try:
        return _holds_a_session(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError, AttributeError):
        return False


def save_session(context: BrowserContext) -> bool:
    """Write the signed-in session to disk, and refuse to write one that is empty.

    The refusal is the important half. This used to save whatever the context happened to
    hold, including nothing, and one empty write poisons every run that follows: the file
    exists, so it gets restored, and restoring nothing hands the suite a signed-out
    browser. Never overwriting a good session with an absent one makes that impossible
    rather than merely unlikely.

    Returns whether anything was written, so a caller can say so honestly.
    """
    state = context.storage_state()
    if not _holds_a_session(state):
        print("  Not saving the session: this browser holds no portal token. "
              "Any previously saved session has been left untouched.", flush=True)
        return False
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state), encoding="utf-8")
    return True


def forget_session() -> None:
    """Throw away the saved session.

    Called when a restored session turns out to be dead. Leaving a known-bad state file in
    place would make every later run try it first and fail the same way.
    """
    try:
        STATE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def seconds_left_in_session(page: Page) -> float | None:
    """How long the token this browser is holding has left, or None if it will not say.

    Read from the live browser rather than from the saved file, because the two diverge the
    moment anything signs in again.
    """
    try:
        raw = page.evaluate(f"() => localStorage.getItem({SESSION_KEY!r})")
    except Exception:
        return None
    if not raw:
        return None
    try:
        payload = json.loads(raw)
        token = payload.get("accessToken") or payload.get("access_token") or ""
    except (TypeError, ValueError):
        return None
    expiry = _expiry_of(token) if token else None
    return None if expiry is None else expiry - time.time()


def seconds_left_in_context(context: BrowserContext) -> float | None:
    """How long the token this CONTEXT holds has left, without needing a page on the origin.

    The distinction matters more than it sounds. Reading localStorage requires a page loaded
    on the portal, which meant keeping one open for the whole run -- and a page loaded on the
    portal is a running Angular application that polls, and which signs the whole context out
    when one of its background calls comes back unauthorised. It did exactly that, twice, and
    the tests running at the time reported it as missing functionality.

    storage_state() reads the same data out of the context itself, so the tab can sit on
    about:blank where it can do no harm.
    """
    try:
        state = context.storage_state()
    except Exception:
        return None
    token = _session_token(state)
    if not token:
        return None
    expiry = _expiry_of(token)
    return None if expiry is None else expiry - time.time()


def release(page: Page) -> None:
    """Close a window the suite is finished with, keeping its session.

    For pages kept for their CONTEXT rather than for what is on them -- the tab that
    established the shared session, a role's tab between the tests that need it.

    Closing is safe, and that is the measured fact this suite's window count rests on: a
    BrowserContext keeps its localStorage with no pages open, so the account stays signed
    in and a later new_page() finds the token where it was. tests_unit pins it.

    It replaced parking the tab on about:blank, which solved the real problem -- an idle
    tab showing the portal is an Angular application that keeps polling, and one
    unauthorised reply clears the session for every window on the origin -- but left the
    window on screen. Closing it solves that one too, and the one that was asked about.
    """
    try:
        page.close()
    except Exception:
        pass                      # a window that has already gone needs no closing


def new_page(context: BrowserContext) -> Page:
    page = context.new_page()
    page.set_default_timeout(settings.timeout * 1000)
    # set_default_timeout also becomes the navigation budget unless a navigation budget
    # is set explicitly, which silently cut the context 60 second allowance back to 30
    # and produced a navigation timeout on a merely slow load.
    page.set_default_navigation_timeout(60_000)
    return page
