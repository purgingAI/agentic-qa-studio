"""Fixtures for the Playwright engine.

The sign-in strategy, which is the whole point of this file:

  * the browser is launched once per run
  * a saved session is restored into the context, costing no sign-in at all
  * the restored session must PROVE it works before it is used
  * only if it cannot is the login form used, and the fresh session is saved for next time
  * whatever session is alive at the END of the run is the one written to disk

So a run of five tests or five hundred asks the portal to sign in at most once, and often
not at all -- the previous run's session is still good. That matters because this portal
allows one session per user and throttles repeated attempts: a suite that signs in per test
does not merely run slowly, it eventually stops being let in.
"""
from __future__ import annotations

import pytest
from playwright.sync_api import sync_playwright

from framework.config import settings
from framework.pw import browser as pw_browser
from framework.pw import recording as pw_recording
from framework.pw.base_page import BasePage
from framework.pw.pages.login_page import LoginPage


class SignInLedger:
    """Counts what the portal was asked for, so the run can report it honestly.

    Worth a class rather than a counter because the number it holds is the headline health
    metric for this suite. What matters is not the total but how much of it is accounted
    for: a renewal is arithmetic, a repair means a test damaged the run, the login test
    signs in because that is what it tests, and one more is fair when no saved session could
    be reused. A sign-in none of those explains means a session was invalidated mid-run, and
    that is the one worth chasing.
    """

    def __init__(self) -> None:
        self.sign_ins = 0
        self.reused = False
        #: Sign-ins the run made deliberately to stay alive, as opposed to ones it
        #: needed because something went wrong. Counted apart so the headline can tell
        #: the two situations apart instead of alarming about both.
        self.renewals = 0
        #: Sign-ins made to repair a session something else had broken. Worth counting
        #: separately from renewals: a renewal is the suite outliving a 15-minute token,
        #: which is arithmetic, while a repair means a test damaged the run and the number
        #: of them is the number of times that happened.
        self.repairs = 0
        self.notes: list[str] = []
        #: Sign-ins made as somebody other than the Admin, to find out what that role
        #: may reach. Deliberate, and a different USER -- so they cost the portal a login
        #: but do not touch the shared session. Counted so the alarm below is not raised by
        #: the one suite that is supposed to do this.
        self.roles = 0
        #: Set when a test signed in from its own context and handed that session over.
        #: Once that has happened the shared session is dead by the portal's own rule, and
        #: the donated one is the only live session in the building.
        self.donated = False

    def note(self, message: str) -> None:
        self.notes.append(message)

    def lines(self) -> list[str]:
        # Three kinds of sign-in are expected, and each is named so the alarm below is
        # left counting only what none of them explains.
        plural = lambda n, word: f"{n} {word}" + ("" if n == 1 else "s")
        parts = []
        if self.renewals:
            parts.append(f"{plural(self.renewals, 'planned renewal')} as the token ran out")
        if self.repairs:
            parts.append(f"{plural(self.repairs, 'repair')} after something broke the "
                         "session")
        if self.roles:
            parts.append(f"{plural(self.roles, 'sign-in')} as another role, to check what "
                         "that role may reach")
        if self.donated:
            parts.append("1 by the login test, which signs in on purpose")
        accounted = (self.renewals + self.repairs + self.roles
                     + (1 if self.donated else 0))
        # One more is fair for starting the run -- but only if the run had to start by
        # signing in. Allowing it unconditionally would absorb a real takeover on any run
        # that reused a saved session, which is most of them.
        if not self.reused and self.sign_ins > accounted:
            # Spell out the one that is implied by the arithmetic rather than leaving the
            # reader to subtract: this is the sign-in that started the run.
            parts.insert(0, "1 to start the run, no saved session being reusable")
        expected = accounted + (0 if self.reused else 1)
        count = f"{self.sign_ins} sign-in" + ("" if self.sign_ins == 1 else "s")

        if self.reused and not self.sign_ins:
            headline = "Authentication cost this run: 0 sign-ins, the saved session was reused."
        elif self.sign_ins == 0:
            headline = "Authentication cost this run: no sign-in was needed or attempted."
        elif self.sign_ins == 1 and not parts:
            headline = "Authentication cost this run: 1 sign-in."
        elif self.sign_ins <= expected:
            headline = (f"Authentication cost this run: {count}, all expected -- "
                        f"{' and '.join(parts)}.")
        else:
            unexplained = self.sign_ins - expected
            headline = (f"Authentication cost this run: {count}, {unexplained} of which "
                        "nothing accounts for. An unexplained sign-in means a session was "
                        "invalidated mid-run, which is worth investigating rather than "
                        "absorbing."
                        + (f" The rest: {' and '.join(parts)}." if parts else ""))
        return [headline] + [f"  {note}" for note in self.notes]


#: Renew the session when less than this is left on the token.
#:
#: The longest single test in this suite takes a little under a minute, so three minutes
#: leaves room for one to start, run and finish without the token dying underneath it.
#: Larger would mean renewing more often than necessary, and every renewal is a sign-in
#: the portal counts towards its throttle.
SESSION_FLOOR_SECONDS = 180

#: Words that mean the PORTAL is unavailable, as opposed to anything we did. Matched on
#: what is actually on screen when a sign-in fails.
#:
#: Deliberately narrow. A wrong password, a slow page or a selector that stopped matching
#: are all OUR problem and must keep failing loudly -- only evidence that the server itself
#: is not serving should stop the run.
PORTAL_DOWN_SIGNS = (
    "503", "502", "504", "service temporarily unavailable", "bad gateway",
    "gateway timeout", "under maintenance", "temporarily unavailable",
)

#: Set once the portal has said it is down, and never unset. Everything that would sign in
#: checks it first and skips instead.
#:
#: The partner suite is 45 checks; when the portal answered 503 the run tried to sign in 45
#: times, each waiting 45 seconds for a login form that was never coming. Ten minutes to
#: report what was knowable in thirty seconds, and 45 requests at a server that had just
#: said it was struggling.
PORTAL_DOWN: dict = {"reason": None}

#: Sign-ins the portal has refused in a row, and what it said the last time.
#:
#: PORTAL_DOWN is not enough on its own: it keys on the portal LOOKING unavailable, and a
#: throttled sign-in looks like nothing at all -- the login page renders perfectly and the
#: submission simply never completes. One run spent 201 checks discovering that
#: independently, sixty seconds each, and reported 185 of them as product failures.
#:
#: Reset on every success, so a single bad moment mid-run costs one check rather than the
#: rest of the suite.
SIGN_IN_REFUSALS: dict = {"count": 0, "last": None}

#: One refusal can be a slow network or a session that expired at an awkward moment, and a
#: run should survive that. Two in a row is the portal saying no.
REFUSALS_BEFORE_STOPPING = 2


def note_sign_in_refused(detail: str) -> None:
    SIGN_IN_REFUSALS["count"] += 1
    SIGN_IN_REFUSALS["last"] = detail


def note_sign_in_worked() -> None:
    SIGN_IN_REFUSALS["count"] = 0
    SIGN_IN_REFUSALS["last"] = None


def stop_if_the_portal_keeps_refusing() -> None:
    """Skip, rather than spend another sixty seconds learning the same thing.

    Called before every sign-in attempt. The message says what to do about it, because the
    answer is almost always "wait" -- this portal allows roughly a dozen sign-ins an hour
    and a burst of runs uses them up.
    """
    if SIGN_IN_REFUSALS["count"] < REFUSALS_BEFORE_STOPPING:
        return
    pytest.skip(
        f"The portal has refused {SIGN_IN_REFUSALS['count']} sign-ins in a row this run, "
        "so this check was not attempted. Every remaining check would fail for that reason "
        "alone and the report would blame them on the product.\n"
        f"  Last attempt: {SIGN_IN_REFUSALS['last']}\n"
        "  This portal allows roughly a dozen sign-ins an hour and throttles beyond that. "
        "Wait a few minutes and re-run; nothing here is a result about the product."
    )


def portal_looks_down(page) -> str | None:
    """What the screen says, if what it says is that the portal is unavailable.

    Returns the evidence rather than True, so the skip can quote it -- "the portal answered
    503 Service Temporarily Unavailable" is actionable, "the portal is down" is not.
    """
    try:
        shown = (page.evaluate(
            "() => document.body.innerText.replace(/\\s+/g, ' ').trim()") or "")[:300]
    except Exception:
        return None
    lowered = shown.lower()
    for sign in PORTAL_DOWN_SIGNS:
        if sign in lowered:
            return shown
    return None


def note_portal_is_down(evidence: str) -> None:
    """Record, once, that the portal said it is unavailable, and what it said.

    Deliberately only RECORDS. Deciding what to do is the caller's, because the caller has
    a browser window to close first and a closed page has nothing left to read -- so the
    evidence is taken off the page, the window is shut, and only then does anybody skip.
    An earlier version read and skipped in one step, which meant the window could not be
    closed on the way past and a dozen of them piled up.
    """
    if PORTAL_DOWN["reason"] is None:
        PORTAL_DOWN["reason"] = evidence
        LEDGER.note(
            f"The portal reported itself unavailable: {evidence!r}. No further sign-in "
            "was attempted -- every check after this one skipped rather than asking a "
            "struggling server dozens more times.")


#: One ledger per process. A module-level singleton rather than a fixture value, because the
#: terminal-summary hook that prints it is not in a position to ask for fixtures.
LEDGER = SignInLedger()

#: The test that finished most recently, so a session repair can name what broke the
#: session instead of blaming "something earlier". Kept here rather than on the ledger
#: because the hook that sets it runs for every test, repair or not.
LAST_TEST = {"nodeid": None}


@pytest.hookimpl(trylast=True)
def pytest_runtest_logreport(report):
    """Remember which test just ran, for the benefit of the next one's session check."""
    if report.when == "call":
        LAST_TEST["nodeid"] = report.nodeid


def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:
    """Print the sign-in cost where it can actually be seen.

    Fixtures print into pytest's captured output, which is shown only when something fails.
    That put the run's headline health metric exactly where it could not be read on a green
    run, which is the run where a quiet regression from one sign-in to five would hide.
    """
    if not (LEDGER.sign_ins or LEDGER.reused or LEDGER.notes):
        return
    terminalreporter.write_sep("-", "portal session")
    for line in LEDGER.lines():
        terminalreporter.write_line(line)


@pytest.fixture(scope="session")
def ledger() -> SignInLedger:
    return LEDGER


@pytest.fixture(scope="session")
def playwright_engine():
    with sync_playwright() as engine:
        yield engine


@pytest.fixture(scope="session")
def browser(playwright_engine):
    instance = pw_browser.launch(playwright_engine)
    yield instance
    instance.close()


@pytest.fixture(scope="session")
def signed_in_context(browser, ledger):
    """One signed-in context for the whole run.

    Session-scoped deliberately. A context per test would be cleaner in isolation terms and
    catastrophic in practice: each would need its own sign-in, and the portal would start
    refusing them well before the suite finished.
    """
    settings.require_credentials()

    context = pw_browser.new_context(browser, use_saved_session=True)
    page = pw_browser.new_page(context)
    login = LoginPage(page)

    # Two gates, cheap one first. saved_session_is_worth_trying reads the token and declines
    # to spend a navigation on one that has already expired -- this portal issues fifteen
    # minute tokens and never refreshes them, so most saved sessions are dead on arrival.
    # is_working is then the expensive, authoritative check: only the portal can say whether
    # a token that LOOKS alive actually is.
    if pw_browser.saved_session_is_worth_trying() and login.is_working():
        ledger.reused = True
        ledger.note(f"Restored the saved session ({pw_browser.saved_session_age()}) and "
                    "proved it could still fetch data.")
    else:
        # Either nothing was saved, or what was saved is no longer accepted. Throw the stale
        # file away before signing in, so a dead session cannot be tried again next run and
        # waste the same twenty-five seconds discovering the same thing.
        if pw_browser.saved_session_exists():
            if pw_browser.saved_session_is_worth_trying():
                ledger.note("The saved token had not expired yet, but the portal would not "
                            "serve data with it, so it was discarded.")
            else:
                ledger.note(f"The saved session was {pw_browser.saved_session_age()}, so it "
                            "was discarded without asking the portal.")
        pw_browser.forget_session()
        page.close()
        context.close()

        context = pw_browser.new_context(browser, use_saved_session=False)
        page = pw_browser.new_page(context)
        login = LoginPage(page)
        try:
            login.sign_in()
            note_sign_in_worked()
        except BaseException as exc:
            # Close the window before giving up. This fixture yields its context and is
            # torn down at the end of the run, so a sign-in that raises BEFORE the yield
            # leaves a browser open that nothing will ever close -- and when the portal is
            # answering 503 that happens on every attempt.
            evidence = portal_looks_down(page)
            detail = f"{type(exc).__name__}: {str(exc).splitlines()[0][:200]}"
            note_sign_in_refused(detail)
            try:
                context.close()
            except Exception:
                pass
            if evidence is not None:
                note_portal_is_down(evidence)
                pytest.skip(
                    f"The portal is not serving. It answered: {evidence!r}\n"
                    "Nothing in this run is a result about the product."
                )

            # SKIP rather than raise. This fixture is session-scoped, so one refusal was
            # cached by pytest and re-reported as a setup ERROR against every check that
            # needed it: 201 errors from a single event, 185 of them counted as unexpected
            # failures, and the cause named in none of them. A skip propagates as a skip,
            # and the run reads as what it is.
            #
            # A genuinely broken sign-in is still caught: TC_001 drives the login form on
            # its own context through signed_out_page and fails properly when it should.
            pytest.skip(
                "The portal would not accept a sign-in, so no check that needs a signed-in "
                "session was attempted. Nothing in this run is a result about the "
                f"product.\n"
                f"  What happened: {detail}\n"
                "  The usual cause is throttling -- this portal allows roughly a dozen "
                "sign-ins an hour and refuses beyond that. Wait a few minutes and re-run. "
                "If it persists, check the credentials in .env and whether the portal is "
                "up."
            )
        ledger.sign_ins += 1
        pw_browser.save_session(context)
        ledger.note("Signed in through the form and saved the session for next time.")

    # Close the tab that established the session. It has done its job, and leaving it open
    # cost two things: a live Angular application polling for the whole run -- ninety-six
    # seconds into one, a background call came back unauthorised and the app cleared the
    # shared session, taking down the test that happened to be running -- and a window on
    # screen that looked like a leak and was not.
    #
    # The SESSION is not closed with it. A context keeps its localStorage with no pages
    # open, so this account stays signed in and the next new_page() finds the token where
    # it was. Nothing reads this tab again: ensure_session_usable reads the context.
    pw_browser.release(page)

    yield context

    # Leave the portal alone if a test has already donated a live session.
    #
    # Probing here once looked harmless: navigate the shared page to the dashboard, see
    # whether it still fetches, and save it if so. It is not harmless. By this point the
    # shared token is dead, because the donating sign-in killed it, and loading the app with
    # a dead token makes the app react to a 401. Measured across three runs, a session
    # donated at the end of one run was reliably dead by the start of the next, and this
    # navigation was the only thing that touched the portal in between. Not probing costs
    # nothing, because the file already holds the better session.
    if ledger.donated:
        ledger.note("The shared session was superseded during the run, so it was left alone "
                    "and the donated session stays on disk untouched.")
    else:
        # Prove before saving: writing a token this run has not just watched work would hand
        # the next run a corpse to discover slowly. If it is dead the file is left ALONE
        # rather than deleted, since it may already hold something better.
        try:
            if LoginPage(page).is_working(timeout=12.0):
                pw_browser.save_session(context)
            else:
                ledger.note("The shared session stopped working during the run, so it was "
                            "not saved.")
        except Exception:
            pass

    context.close()


def sign_in_or_stop(tab) -> None:
    """Sign in on an existing tab, and stop the whole run if the portal is not serving.

    Used where the tab belongs to a session-scoped context, so there is no window to close
    -- but there is still everything to gain by not trying again. Without this, a portal
    that goes down mid-run is asked to sign in once per remaining check, each waiting the
    full 45 seconds, and the run takes ten minutes to report what it knew in thirty
    seconds.
    """
    if PORTAL_DOWN["reason"] is not None:
        pytest.skip(
            "The portal reported itself unavailable earlier in this run: "
            f"{PORTAL_DOWN['reason']!r}"
        )
    stop_if_the_portal_keeps_refusing()
    try:
        LoginPage(tab).sign_in()
        note_sign_in_worked()
    except BaseException as exc:
        note_sign_in_refused(f"{type(exc).__name__}: {str(exc).splitlines()[0][:160]}")
        evidence = portal_looks_down(tab)
        if evidence is not None:
            note_portal_is_down(evidence)
            pytest.skip(
                f"The portal is not serving. It answered: {evidence!r}. "
                "Nothing here is a result about the product; re-run when it is back."
            )
        raise


def ensure_session_usable(context, ledger) -> bool:
    """Make sure the shared session will survive the next test. Returns whether it acted.

    Two situations, and only one of them is predictable.

    RENEWAL. The portal issues 15-minute access tokens and its own app never uses the
    refresh token it stores, so any suite that runs longer than that outlives its session.
    Signing in before the token runs out costs one sign-in per quarter of an hour and keeps
    every test after it honest.

    REPAIR. A single test can leave the portal having cleaned its storage, which the app
    does whenever a request comes back 401. Without this, every test after that one fails
    too, each reporting a session error rather than anything about what it was checking.
    One run lost fifteen tests that way to one failure, and the fifteen said nothing.

    Both are done on a tab of the SHARED context, which is what makes them work at all:
    every tab in a context shares localStorage for an origin, so one sign-in there fixes
    the session for the whole run instead of creating a second one the portal would treat
    as a takeover.

    Called between tests, never during one. A session that dies mid-test cannot be rescued
    without rewinding the test, and pytest has no clean way to do that.
    """
    # Read the token from the CONTEXT. There may be no page at all -- the tab that
    # established this session is closed once it has done its job -- and the context holds
    # the storage whether or not a window is showing it.
    left = pw_browser.seconds_left_in_context(context)

    if left is None:
        # No readable token. Either nothing is stored or what is stored is not a token, and
        # both mean the next test would start signed out.
        _renew_on_a_window_of_its_own(context)
        ledger.sign_ins += 1
        ledger.repairs += 1
        blamed = LAST_TEST["nodeid"]
        if blamed is None:
            # Nothing in this run can be responsible: no test had run yet. The saved
            # session was already dead on arrival, which is what happens when another run
            # signed in between the two - the portal allows one session per user.
            ledger.note(
                "The saved session was already gone before the first test, so the run "
                "signed in to repair it. Nothing in this run caused that: something "
                "signed in as the same user between this run and the last one, and the "
                "portal allows a single session per user. No action needed here.")
        else:
            ledger.note(
                "The shared session was gone before this test, so the run signed in again "
                f"to repair it. The test that ran immediately before was {blamed}, and it "
                "is the likely cause: the portal's own app clears localStorage whenever a "
                "request comes back 401, which is what it gets once a sign-in elsewhere "
                "has retired this session under the one-session-per-user rule. That test "
                "failed or passed on its own merits; the ones after it did not have to "
                "suffer for it.")
        return True

    if left > SESSION_FLOOR_SECONDS:
        return False

    _renew_on_a_window_of_its_own(context)
    ledger.sign_ins += 1
    ledger.renewals += 1
    ledger.note(f"The token had {max(left, 0) / 60:.1f} minutes left, so the run signed "
                "in again to carry on. This portal issues 15-minute tokens and never "
                "refreshes them, so a suite that runs longer than that must renew.")
    return True


#: One signed-in context per role, kept for the whole run. Signing in again for every
#: role-scoped test would spend the portal's sign-in quota on nothing: it throttles them.
def _partner_session_is_live(page, timeout: float) -> bool:
    """A partner dashboard that has actually been given its figures.

    "Total Merchants" is a label the shell would render either way, so this waits for the
    KPI card's VALUE -- which only arrives once a call has been answered. Same rule as the
    merchant's wallet balance, different portal.
    """
    try:
        page.wait_for_selector("div.kpi-card .kpi-card__value",
                               timeout=int(timeout * 1000), state="visible")
        return bool((page.inner_text("div.kpi-card .kpi-card__value") or "").strip())
    except Exception:
        return False


#: How each kind of account proves its session is alive: where it lands, and what only a
#: real answer puts on that screen. Anything not listed uses the merchant's.
SESSION_EVIDENCE = {
    "partner": ("/partner/dashboard", _partner_session_is_live),
}


_ROLE_CONTEXTS: dict = {}


def _window_on(context):
    """A usable page in this context, opening one if every window has been closed.

    Closing the last window does not cost the session -- a context keeps its localStorage
    with no pages open -- so this suite closes windows freely and reopens them here.
    """
    for existing in context.pages:
        if not existing.is_closed():
            return existing
    page = pw_browser.new_page(context)
    pw_recording.attach(page)
    return page


def _renew_on_a_window_of_its_own(context) -> None:
    """Sign in again on this context, in a window opened and closed for the purpose.

    Its own window for a reason that only appeared once the session holder started being
    closed: ``context.pages[0]`` was then the RUNNING TEST'S tab, so renewing would sign in
    on top of whatever screen that test had navigated to and leave it looking at the
    dashboard. Renewal happens between tests, but the tab it would have borrowed belongs to
    the module and outlives them.
    """
    tab = pw_browser.new_page(context)
    try:
        sign_in_or_stop(tab)
        pw_browser.save_session(context)
    finally:
        pw_browser.release(tab)


#: nodeid -> position in the run, and role -> the last position that needs it. Both are
#: filled at collection, which is the only moment the whole run is known.
_ITEM_ORDER: dict = {}
_ROLE_LAST_NEEDED: dict = {}

#: The last test that picks its role in its own body rather than through a parameter.
#: Nothing may be closed before it has run, because it could ask for any of them.
_ROLE_FLOOR: dict = {"index": -1}


def _fixtures_asked_for_directly(item) -> set:
    """What the test FUNCTION asks for, as opposed to its whole fixture closure.

    The closure includes everything the fixtures themselves depend on, and that difference
    matters here: the ``partner`` fixture is built on ``as_role``, so reading the closure
    made every partner test look like one that picks its role at runtime.
    """
    names = getattr(getattr(item, "_fixtureinfo", None), "argnames", None)
    if names is not None:
        return set(names)
    # _fixtureinfo is private, so fall back to the signature if pytest ever moves it.
    code = getattr(getattr(item, "function", None), "__code__", None)
    if code is None:
        return set(getattr(item, "fixturenames", ()) or ())
    return set(code.co_varnames[:code.co_argcount])


def _roles_an_item_needs(item) -> set | None:
    """Which signed-in accounts this test will open a browser window for.

    Read from the fixtures it requests and the parameters it was given -- never from its
    source, which would start lying the first time somebody renamed a variable.

    Returns None, meaning "any of them", when the test itself asks for ``as_role`` and the
    role cannot be read from its parameters: TC_042 has two checks that choose the role
    inside the body, and guessing there would close a window a test is about to use.
    """
    needed = set()
    if "partner" in getattr(item, "fixturenames", ()):
        # Known, not ambiguous: the partner fixture calls as_role("partner") with a
        # literal. Taken from the closure on purpose -- most partner tests reach it
        # through a local fixture of their own rather than naming it.
        needed.add("partner")

    # DIRECTLY, not through the closure. The partner fixture depends on as_role, and
    # reading that as "could want any role" put the floor at item 127 of 269 and held two
    # windows open for a hundred items after the last test that wanted them.
    if "as_role" not in _fixtures_asked_for_directly(item):
        return needed

    params = getattr(getattr(item, "callspec", None), "params", None) or {}
    role = params.get("role")
    if isinstance(role, str) and role.strip():
        needed.add(role)
        return needed
    return None


def pytest_collection_modifyitems(session, config, items) -> None:
    """Record where in the run each role is last needed, so its window can be closed.

    Nothing here changes what runs or in what order.
    """
    _ITEM_ORDER.clear()
    _ROLE_LAST_NEEDED.clear()
    _ROLE_FLOOR["index"] = -1

    for index, item in enumerate(items):
        _ITEM_ORDER[item.nodeid] = index
        needed = _roles_an_item_needs(item)
        if needed is None:
            _ROLE_FLOOR["index"] = index
            continue
        for role in needed:
            _ROLE_LAST_NEEDED[role] = index


def _close_role(role: str) -> None:
    entry = _ROLE_CONTEXTS.pop(role, None)
    if entry is None:
        return
    context, _ = entry
    try:
        context.close()
    except Exception:
        pass                      # a context that has already gone needs no closing


def _finished_with(role: str, position: int) -> bool:
    """Whether the run has run its last test needing ``role``."""
    last = _ROLE_LAST_NEEDED.get(role, -1)
    return position >= max(last, _ROLE_FLOOR["index"])


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item, nextitem) -> None:
    """Close the windows this test was the last to need, and park the rest.

    Runs after the test's own fixtures have torn down, so nothing is still reading the
    page. Every branch is guarded: a browser window that will not close is untidy, and
    failing the test that happened to be last would be worse.
    """
    position = _ITEM_ORDER.get(item.nodeid)
    if position is None:
        return                    # not a collected test -- nothing to reason about

    for role in list(_ROLE_CONTEXTS):
        if _finished_with(role, position):
            _close_role(role)
            continue
        # Needed again later, so the CONTEXT stays -- signing in per test is what got this
        # suite throttled. The WINDOW does not. Closing it keeps the account signed in, and
        # the next test using this role pays for a page creation rather than a sign-in.
        #
        # It also stops the tab polling. An idle tab showing the portal is not idle, which
        # is how one of these came to be displaying the portal's own inactivity warning,
        # and one unauthorised reply to a background call clears the session for every
        # window on this origin.
        entry = _ROLE_CONTEXTS.get(role)
        if entry is None:
            continue
        pw_browser.release(entry[1])


@pytest.fixture(scope="session")
def as_role(browser, ledger):
    """Hand back an App signed in as a named role: ``as_role("store_manager")``.

    Skips with the reason when that role has no account configured, so a machine without
    the credentials reports "not configured" rather than a login failure.

    Each role gets its OWN context. localStorage is per-origin per-context, so signing a
    second user into the shared one would overwrite the Admin's token and every later test
    would quietly be running as somebody else.
    """
    from framework.config import settings
    from framework.pw.app import App

    def sign_in_as(role: str):
        if not settings.has_account_for(role):
            pytest.skip(
                f"No account is configured for {role!r}. Set its keys in .env -- "
                f"configured roles on this machine: {settings.configured_roles() or 'none'}"
            )

        if role in _ROLE_CONTEXTS:
            context, _ = _ROLE_CONTEXTS[role]
            # There may be no window: this role's last test closed it, keeping the context
            # and therefore the session. Reopening costs a page creation, not a sign-in.
            page = _window_on(context)
            _ROLE_CONTEXTS[role] = (context, page)
            home, evidence = SESSION_EVIDENCE.get(role, ("/dashboard", None))
            if LoginPage(page).is_working(home=home, evidence=evidence):
                return App(page)
            # The session died; drop it and sign in again below.
            try:
                context.close()
            except Exception:
                pass
            _ROLE_CONTEXTS.pop(role, None)

        if PORTAL_DOWN["reason"] is not None:
            pytest.skip(
                f"The portal reported itself unavailable earlier in this run: "
                f"{PORTAL_DOWN['reason']!r}. Not signing in as {role!r} on top of that."
            )

        stop_if_the_portal_keeps_refusing()

        username, password = settings.account_for(role)
        context = pw_browser.new_context(browser, use_saved_session=False)
        page = pw_browser.new_page(context)
        pw_recording.attach(page)
        try:
            LoginPage(page).sign_in(username=username, password=password)
            note_sign_in_worked()
        except BaseException as exc:
            note_sign_in_refused(
                f"{role}: {type(exc).__name__}: {str(exc).splitlines()[0][:150]}")
            # Read the screen BEFORE closing anything -- the evidence lives on the page,
            # and a closed context has no page to ask.
            evidence = portal_looks_down(page)

            # Then CLOSE IT. A context is only ever closed because it reached
            # _ROLE_CONTEXTS below, and a sign-in that raises never gets there -- so every
            # failed attempt used to leave a browser window open for the rest of the run.
            # Forty-five checks against a portal answering 503 left a dozen windows sitting
            # on the login page with nothing to close them.
            #
            # BaseException rather than Exception: the skip raised below is pytest's
            # Skipped, which does not inherit from Exception, so catching only Exception
            # would tidy up after an ordinary failure and leak on the one that happens
            # forty-five times in a row.
            try:
                context.close()
            except Exception:
                pass

            if evidence is not None:
                note_portal_is_down(evidence)
                pytest.skip(
                    f"The portal is not serving. It answered: {evidence!r}\n"
                    "Nothing here is a result about the product. Re-run when it is back."
                )
            raise
        ledger.sign_ins += 1
        ledger.roles += 1
        ledger.note(f"Signed in as {role} to check what that role may do. This is a "
                    "different user from the Admin, so it does not disturb the shared "
                    "session.")
        _ROLE_CONTEXTS[role] = (context, page)
        return App(page)

    yield sign_in_as

    # A backstop, not the main path. pytest_runtest_teardown closes each role's window as
    # soon as the run's last test needing it has finished, so by here there is usually
    # nothing left. What reaches this point is a role opened by something the collection
    # pass could not see -- a test run outside the collected set, or a crash between the
    # two -- and leaving one open would put a stray window on somebody's desktop.
    for role in list(_ROLE_CONTEXTS):
        _close_role(role)
    _ROLE_CONTEXTS.clear()


@pytest.fixture(scope="function")
def app(page):
    """The facade almost every test wants: a signed-in app on its own tab."""
    from framework.pw.app import App

    return App(page)


@pytest.fixture(scope="module")
def module_tab(signed_in_context):
    """ONE tab for a whole test file.

    It used to be one tab per check, which meant the tab vanished and came back between
    every check and the screen reloaded each time -- 122 of those in a full run. Nobody
    testing by hand closes the browser between two checks on the same screen, and watching
    it do so is how this was noticed.

    The file is the right unit. A test file is one feature area and its checks are about
    one set of screens, so they share a tab the way a person would; two files do not, and
    a file that leaves something behind cannot reach the next one.
    """
    ensure_session_usable(signed_in_context, LEDGER)
    tab = pw_browser.new_page(signed_in_context)
    yield tab
    try:
        tab.close()
    except Exception:
        pass


def reset_tab(tab) -> list[str]:
    """Put the tab back into a state the next check can start from, and say what it did.

    This is what the per-check tab used to buy by being thrown away: a screen with nothing
    left over it. Cleaning is better than discarding, because it can SAY what it cleaned --
    a check that leaves a dialog open is a real fact about that check, and a fresh tab hid
    it completely.

    Only overlays are cleared. The route is left alone on purpose: the next check navigates
    where it wants to be, and blanking the tab between checks is exactly the reloading this
    was meant to stop.
    """
    cleaned = []
    page_object = BasePage(tab)
    for _ in range(3):                      # dialogs can stack -- an alert over a form
        dialog = page_object.blocking_dialog()
        if dialog is None:
            break
        cleaned.append(dialog["text"][:90])
        buttons = ".cdk-overlay-pane button, [role='dialog'] button, .alert-dialog-panel button"
        try:
            if page_object.is_visible(buttons, timeout=400):
                tab.locator(buttons).first.click(timeout=3_000)
            else:
                tab.keyboard.press("Escape")
        except Exception:
            tab.keyboard.press("Escape")
        tab.wait_for_timeout(250)
    return cleaned


@pytest.fixture(scope="function")
def page(module_tab, signed_in_context):
    """The file's tab, with a live session and a clean screen, for one check.

    Still function-scoped, because two things genuinely have to happen per check and
    neither of them needs a new tab:

      * the session is verified -- a 15-minute token can die in the middle of a file;
      * the recorder is re-pointed and its framing cleared, so a screenshot is not aimed
        at whatever the previous check happened to touch last.
    """
    renewed = ensure_session_usable(signed_in_context, LEDGER)
    if renewed:
        # A renewal signs in on a DIFFERENT tab and writes a new token to localStorage.
        # This tab has been showing the portal across the whole file, and the Angular app
        # read its token into memory when it loaded -- so it carries on presenting the old
        # one, gets a 401, and the app clears storage for every tab on the origin. That is
        # how a run that renewed cleanly still lost the check it was in the middle of.
        #
        # Reloading is what makes it pick the new token up. It costs one page load per
        # quarter of an hour, which is the renewal rate.
        try:
            module_tab.reload(wait_until="domcontentloaded", timeout=30_000)
        except Exception:
            pass

    left_behind = reset_tab(module_tab)
    if left_behind:
        # Said out loud rather than tidied away. The previous check finished with a dialog
        # over the screen, which it should have closed itself, and a fresh tab used to hide
        # that completely.
        LEDGER.note("A dialog was left open by the previous check and had to be closed "
                    f"before this one could start: {left_behind}")

    # Hand the reporting layer something Playwright-shaped, so a converted test produces
    # the same framed, ringed, secret-masked evidence the Selenium suite does. Without this
    # a Playwright test runs perfectly and reports nothing, which is worse than failing.
    pw_recording.attach(module_tab)
    yield module_tab


@pytest.fixture
def partner(as_role):
    """A PartnerApp signed in as the partner, on its own browser context.

    Built on as_role, which is exactly the right mechanism and needed no new one: a partner
    is a different USER, so the portal's one-session-per-user rule means signing in as them
    leaves the merchant's session alone. That is what lets the partner suite run on its own
    (`-m partner`) or alongside everything else without the two interfering.

    It skips rather than fails when no partner account is configured, so a machine with only
    the merchant credentials still runs the rest of the suite.
    """
    if not settings.has_account_for("partner"):
        pytest.skip(
            "No partner account is configured, so the Partner portal cannot be reached. "
            "Set P10_PARTNER_USER and P10_PARTNER_PASS in .env."
        )
    from framework.pw.partner import PartnerApp

    app = PartnerApp(as_role("partner").page)
    yield app

    # Bring the partner home AFTERWARDS. The most valuable check in this area deliberately
    # asks for a merchant route, and the portal leaves the tab stranded on a dead screen
    # that says "Signing in" for ever. as_role then finds the cached session unusable and
    # signs in again -- six checks cost six sign-ins that way, on a portal that throttles
    # them at about a dozen an hour.
    #
    # It has to be on the way OUT rather than the way in: as_role tests the session before
    # this fixture body runs at all, so repairing it here first would already be too late.
    try:
        if not app.landed_on().startswith("/partner/"):
            app.goto("/partner/dashboard")
    except Exception:
        pass            # a tidy-up that fails must not fail the check that just passed


@pytest.fixture(scope="module")
def module_app(module_tab):
    """The App facade on the file's tab, held across every check in the file.

    The difference from ``app`` is not the tab -- both are on the same one now -- it is
    that this is built ONCE, so a case can open a screen in its fixture and have every
    check work on it. TC_034 checks eight amounts against one Create Payout form and does
    not reopen it between them, which is how a person checks eight amounts.

    What it gives up: a check sees whatever the one before it left in the form. For TC_034
    that is nothing, because every check types its own amount over the last one.
    """
    from framework.pw.app import App

    return App(module_tab)


@pytest.fixture(scope="function")
def signed_out_page(browser, ledger):
    """A tab that is deliberately NOT signed in, for testing sign-in itself.

    Its own context, so the sign-in form can be exercised without the shared session's
    token being in the way. Note what this does NOT buy: the portal enforces one session
    per user on the SERVER, so signing in here still invalidates the shared session. Client
    isolation cannot change that, and pretending otherwise was the first wrong diagnosis of
    this suite's flakiness.

    What follows from that is the save on the way out. If this context signed in, its
    session is now the live one and the shared context's is dead -- so this is the session
    the next run should start from. Donating it here turns "every run containing a login
    test pays for a sign-in" into "no run pays for one". A context that did not sign in has
    no token, and save_session declines to write those.
    """
    context = pw_browser.new_context(browser, use_saved_session=False)
    tab = pw_browser.new_page(context)
    pw_recording.attach(tab)
    try:
        yield tab
    finally:
        try:
            if pw_browser.save_session(context):
                ledger.sign_ins += 1
                ledger.donated = True
                ledger.note("A test signed in separately; that session, being the live one, "
                            "was saved for next time.")
        except Exception:
            pass
        try:
            tab.close()
            context.close()
        except Exception:
            pass
