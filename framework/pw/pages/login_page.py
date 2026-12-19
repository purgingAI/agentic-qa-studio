"""Sign-in, on the Playwright engine.

The portal allows one session per user and throttles repeated sign-ins, so the cheapest
correct thing this file can do is sign in as rarely as possible. Playwright's
``storage_state`` makes that straightforward: a session is saved to disk once and restored
into a fresh context afterwards, with no form to fill and no request to the login endpoint.

One hard-won rule is carried over from the Selenium engine. A restored session must PROVE
it works before it is trusted. A token can sit in localStorage, route the app normally, and
still be one the server discarded -- and the result is a browser that looks signed in and
renders nothing. That cost seven tests forty seconds each, all reported as product
failures. So ``is_working`` asks for data, not for a token.
"""
from __future__ import annotations

import json
import time

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from framework.config import settings
from framework.pw.base_page import BasePage, visible

#: The Biz Wallet balance, or None if it has not arrived.
#:
#: Two traps, both found the hard way and both still here because the markup has not
#: changed:
#:
#: * the label itself contains a number -- Open*10* Biz Wallet -- so the label text has to be
#:   removed before looking for a figure, or every check passes on the product name
#: * the amount lives in a sibling of the label rather than inside it, so this walks up
#:   until it finds an ancestor whose text holds a money-shaped value
_WALLET_FIGURE = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const leaf = Array.from(document.querySelectorAll('*'))
    .find(e => e.children.length === 0 && t(e.innerText) === 'OpenWallet Biz Wallet');
  if (!leaf) return null;
  let node = leaf;
  for (let i = 0; i < 6 && node.parentElement; i++) {
    node = node.parentElement;
    const text = t(node.innerText).split('OpenWallet Biz Wallet').join(' ');
    const money = text.match(/[\d,]+\.\d{2}/);
    if (money) return money[0];
  }
  return null;
}
"""


class LoginPage(BasePage):
    name = "Login"
    route = "/auth/login"

    #: The wallet caption. Used only for FRAMING a screenshot -- never as proof that a
    #: session works, because Angular renders this from its template whether or not the API
    #: answered. The proof is the figure beside it, which is read by _WALLET_FIGURE.
    WALLET = "text=OpenWallet Biz Wallet"

    USERNAME = "input[formcontrolname='username'], input[type='email']"
    PASSWORD = "input[formcontrolname='password'], input[type='password']"
    SUBMIT = "button:has-text('Log In')"

    def open(self) -> "LoginPage":
        """Put the login form on screen, or explain why the portal refused to show it.

        The explanation is worth the lines. A stored token makes Angular's route guard
        redirect away from the login route, so the username field simply never renders and
        the plain wait for it times out after forty-five seconds against a portal that is
        working perfectly. Saying so takes one URL check.
        """
        self.navigate(settings.login_url)
        if not self.is_visible(self.USERNAME, timeout=8_000) and self.looks_signed_in():
            raise AssertionError(
                "The login form cannot be shown because this tab is already signed in: the "
                f"portal redirected to {self.page.url!r} and there is a token in storage. "
                "Angular's route guard does that, so no wait will make the form appear. "
                "Call sign_in(), which clears the session first, or clear_session() to "
                "land here deliberately."
            )
        self.wait_visible(self.USERNAME, timeout=45_000, what="the username field")
        return self

    def clear_session(self) -> "LoginPage":
        """Drop this origin's stored session, so the portal treats the tab as a stranger.

        Needed before any deliberate re-authentication. localStorage is per-origin, so the
        tab has to be on the portal before it can be cleared, and the page is reloaded
        afterwards to let the route guard re-decide without a token.
        """
        if settings.base_url not in (self.page.url or ""):
            self.navigate(settings.login_url)
        self.page.evaluate(
            """() => { try { localStorage.clear(); sessionStorage.clear(); } catch (e) {} }""")
        return self

    def is_loaded(self) -> bool:
        return self.is_visible(self.USERNAME, timeout=5_000)

    def sign_in(self, username: str | None = None, password: str | None = None) -> "LoginPage":
        """The full happy path, ending only when the portal has actually let us in.

        Any session already on the tab is cleared first, and that is not a detail. A valid
        token makes the route guard redirect away from the login route, so without clearing,
        signing in while still signed in is impossible -- which is precisely what renewing a
        15-minute token means. Skipping the clear cost one run every test after the twelfth
        minute, each failing in setup on a portal that was fine.

        If the intent is to keep the existing session, the right call is not to sign in.
        """
        settings.require_credentials()
        self.clear_session()
        self.open()
        self.clear_blocking_dialog()
        self.narrate("Signing in")
        self.type_text(self.USERNAME, username or settings.username)
        self.type_text(self.PASSWORD, password or settings.password)
        self.click(self.SUBMIT)
        self.wait_until_signed_in()
        return self

    def clear_blocking_dialog(self) -> bool:
        """Dismiss anything covering the login page, and say whether there was something.

        In practice there is one thing: "Logout due to duplicated login from other devices",
        which the portal puts up when this user signed in somewhere else -- another browser,
        another machine, or a run that started before the last one released its session. It
        covers the login form, so signing in is impossible until it is dismissed.

        Pressing its button IS the correct response. It is the portal reporting that the
        session ended, and dismissing it and signing in again is exactly what a person does
        and exactly what this method was called to do.

        Narrated rather than silent: a run that quietly recovered from having its session
        taken over would hide something worth knowing about who else is on this account.
        """
        dialog = self.blocking_dialog()
        if dialog is None:
            return False
        self.narrate(f"The portal is showing a dialog over the login page: "
                     f"{dialog['text'][:120]!r}. Dismissing it and signing in.")
        for label in ("Ok", "OK", "Close", "Done"):
            selector = f".alert-dialog-panel button:has-text('{label}')"
            if self.is_visible(selector, timeout=500):
                self.page.locator(selector).first.click()
                break
        else:
            buttons = ".cdk-overlay-pane button, [role='dialog'] button"
            if self.is_visible(buttons, timeout=500):
                self.page.locator(buttons).first.click()
            else:
                self.press("Escape")

        self.wait_for(lambda: (self.blocking_dialog() is None) or None, timeout=10_000,
                      what="the dialog over the login page to close")
        return True

    def wait_until_signed_in(self, timeout: float = 60_000) -> None:
        try:
            self.page.wait_for_url(lambda url: "/auth/" not in url, timeout=timeout)
        except PlaywrightTimeout as exc:
            raise PlaywrightTimeout(
                f"Sign-in did not complete within {timeout / 1000:.0f}s. "
                f"URL={self.page.url!r} message={self.error_message()!r}. "
                "The portal throttles repeated sign-ins; if this repeats, wait before "
                "trying again rather than retrying immediately."
            ) from exc
        self.settle()

    def error_message(self) -> str:
        for selector in (".error", ".invalid-feedback", "mat-error", ".text-danger"):
            found = visible(selector, self.page)
            if found.count():
                return (found.first.inner_text() or "").strip()
        return ""

    # ------------------------------------------------------- session state

    def access_token(self) -> str | None:
        raw = self.page.evaluate("() => localStorage.getItem('logged-user')")
        if not raw:
            return None
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return payload.get("accessToken") or payload.get("access_token")

    def looks_signed_in(self) -> bool:
        """The cheap check: a token exists and we are not sitting on an auth route.

        Necessary but NOT sufficient -- see :meth:`is_working`. Kept separate so the
        difference between the two is visible at the call site rather than assumed.
        """
        return bool(self.access_token()) and "/auth/" not in (self.page.url or "")

    def wallet_balance(self) -> str | None:
        """The Biz Wallet figure as it is written on screen, or None if it has not come."""
        try:
            return self.page.evaluate(_WALLET_FIGURE)
        except Exception:
            return None

    def wait_for_wallet_balance(self, timeout: float = 20.0) -> str | None:
        """Wait for the balance to arrive, and hand it back, or None if it never does.

        A single read is a race and was written as one. Signing in returns as soon as the
        router leaves the auth route, which is earlier than the moment the dashboard has its
        figures: the API call is still in flight. A test that read the balance right then
        failed about as often as it passed, and it failed by accusing the product of not
        loading data it had simply not been given time to fetch.

        The loop also lets a bounce back to the login page answer immediately rather than
        burning the whole timeout on a page that is never going to show a balance.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if "/auth/" in (self.page.url or ""):
                return None
            found = self.wallet_balance()
            if found:
                # Frame the wallet, not the page. A screenshot proving a session works
                # should show the figure that proves it. Declared here rather than by the
                # caller because a navigation destroys any handle set beforehand, so the
                # only place that can frame this correctly is the code that waited for it.
                self.focus(self.WALLET)
                return found
            self.page.wait_for_timeout(400)
        return None

    def is_working(self, timeout: float = 25.0, *,
                   home: str = "/dashboard", evidence=None) -> bool:
        """Whether this session can actually FETCH data.

        The expensive check, and the one that matters after restoring a saved session.

        It waits for the wallet BALANCE, not for the words "OpenWallet Biz Wallet". That
        distinction is the whole point and it was got wrong once already: Angular renders
        the dashboard shell from its template, so the label appears whether or not the API
        answered. Waiting for the label therefore accepts exactly the session this method
        exists to reject -- one the server has discarded -- and the suite then runs on a
        browser that looks signed in and renders no data. The balance can only come from an
        API call, so it is evidence rather than decoration.

        ``home`` and ``evidence`` exist because that evidence is the MERCHANT's. A partner
        has no wallet and no /dashboard, so this answered False for every partner session
        and the suite signed in again for every single check -- 72 seconds of setup each, a
        browser window left open per attempt, and eventually "the portal throttles repeated
        sign-ins". One wrong assumption, four symptoms that each looked like a separate
        problem.

        A caller supplying its own passes the route that account lands on and a probe that
        returns something truthy only when an API has answered. The rule is unchanged: wait
        for data, never for a template.
        """
        try:
            self.navigate(settings.route(home))
        except Exception:
            return False
        if evidence is None:
            return bool(self.wait_for_wallet_balance(timeout))
        try:
            return bool(evidence(self.page, timeout))
        except Exception:
            return False

    def sign_out(self) -> "LoginPage":
        """Return to a signed-out state without touching the sign-out endpoint.

        The portal keeps its whole session in storage, so clearing it is enough. Navigating
        to the origin first is deliberate: storage is unavailable on about:blank, and
        clearing it there raises rather than doing nothing.
        """
        self.navigate(settings.login_url)
        self.page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
        return self
