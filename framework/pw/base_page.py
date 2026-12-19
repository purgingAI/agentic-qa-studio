"""BasePage for the Playwright engine -- the only layer that talks to Playwright.

Compare this with the Selenium ``framework/base_page.py`` it replaces: that file is about
400 lines, of which roughly half exists to make waiting reliable. A click there scrolls the
element into view, waits for the scroll to land, retries on three different exceptions, and
is followed by a settle that polls the network, the spinners and a MutationObserver.

Here a click is a click. Playwright waits for the element to be attached, visible, stable,
enabled and actually hit-testable before it acts, and retries until the timeout. Every bug
this project hit in its hand-written waiting -- the fixed sleep that was secretly a render
wait, the quiet-period reuse that skipped rendering, the scroll that leaked into the next
step -- is gone because the code that held them is gone.

What remains here is the part Playwright does not have an opinion about: naming things for
humans, narrating a step on screen so a run can be watched, and -- the reason this file is
not simply a thin shim -- explaining a failure. A wait that ends in "element not visible"
is the least useful sentence a test can produce, because the three things it might mean
have three different owners: the session died (ours), the screen is still loading (ours),
or the data genuinely is not there (the product's). :meth:`explain` tells them apart.
"""
from __future__ import annotations

import time

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeout

from framework.config import settings


class SessionExpired(RuntimeError):
    """Raised when the portal bounces us back to the login screen mid-test.

    Kept from the Selenium engine because the failure it names is a property of the portal,
    not of the driver: an idle timeout surfaces as a baffling "element not found" unless
    something notices the redirect and says what really happened.
    """


def visible(selector: str, page) -> "Locator":
    """The elements matching this selector that are actually on screen.

    Through Playwright's own filter rather than by editing the selector string. The
    string-editing version appended ":visible" to whatever it was given, which is right
    for a single CSS selector and wrong for everything else:

      * a selector LIST -- "a, b" became "any a, or a visible b", so the first
        alternative silently stopped being filtered
      * an engine selector -- "text=Assign a Store Manager" became a search for the
        literal words "Assign a Store Manager:visible", which match nothing. That is not
        hypothetical: it is why clicking the assign control timed out for thirty seconds
        against a control the same test had just proved was present and enabled.

    filter(visible=True) has neither problem, because it filters matches rather than
    rewriting the query.
    """
    return page.locator(selector).filter(visible=True)

#: What the page actually is right now, gathered in one round trip for a failure message.
_PAGE_FACTS = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => {
    const r = e.getBoundingClientRect();
    return !!(r.width && r.height) && getComputedStyle(e).visibility !== 'hidden';
  };
  let token = 'absent';
  try {
    const raw = localStorage.getItem('logged-user');
    if (raw) {
      const parsed = JSON.parse(raw);
      token = (parsed.accessToken || parsed.access_token) ? 'present' : 'stored-but-no-token';
    }
  } catch (e) { token = 'unreadable'; }
  const table = document.querySelector('table');
  const spinners = Array.from(document.querySelectorAll(
    '.spinner, .loader, .loading, mat-spinner, .ngx-spinner, [class*="skeleton"]'))
    .filter(vis).length;
  const body = t(document.body ? document.body.innerText : '');
  return {
    token: token,
    rows: table ? table.querySelectorAll('tbody tr').length : -1,
    spinners: spinners,
    login_form: !!document.querySelector("input[formcontrolname='password']"),
    empty_state: /no\s+(records?|data|results?|rows?)\b/i.test(body),
    text: body.slice(0, 260),
  };
}
"""


def _size_of(answer) -> int:
    """How big an answer is, for deciding whether a read has stopped growing."""
    try:
        return len(answer)
    except TypeError:
        return 0 if answer is None else 1


class BasePage:
    #: Overridden by subclasses; used in error messages so a failure names a screen.
    name: str = "page"
    route: str | None = None

    def __init__(self, page: Page) -> None:
        self.page = page

    # --------------------------------------------------------------- finding

    def locator(self, selector: str) -> Locator:
        return self.page.locator(selector)

    def first_visible(self, selector: str) -> Locator:
        """The first matching element that is actually on screen.

        Playwright's ``.first`` takes the first in the DOM, which is not the same thing:
        the portal renders hidden duplicates of several controls, and acting on one of
        those fails in a way that reads like the control is missing.
        """
        return visible(selector, self.page).first

    def exists(self, selector: str, timeout: float = 3_000) -> bool:
        try:
            self.page.locator(selector).first.wait_for(state="attached", timeout=timeout)
            return True
        except PlaywrightTimeout:
            return False

    def is_visible(self, selector: str, timeout: float = 3_000) -> bool:
        try:
            visible(selector, self.page).first.wait_for(
                state="visible", timeout=timeout)
            return True
        except PlaywrightTimeout:
            return False

    def text_of(self, selector: str, timeout: float | None = None) -> str:
        target = visible(selector, self.page).first
        target.wait_for(state="visible", timeout=timeout or settings.timeout * 1000)
        # The thing being read IS what the step is about. Without this, a check that
        # only reads got a photograph of the whole screen.
        self.focus(selector)
        return (target.inner_text() or "").strip()

    def texts_of(self, selector: str) -> list[str]:
        # Several elements, so the first stands for them: a picture centred on the
        # first row of a grid shows the grid, which is what the step is about.
        self.focus(selector)
        return [t.strip()
                for t in visible(selector, self.page).all_inner_texts()]

    # --------------------------------------------------- framing the picture

    def focus(self, selector: str | Locator) -> None:
        """Declare what the next screenshot is about.

        The reporting layer centres, settles and rings whatever is declared here. the QA lead's
        complaint about the Selenium engine was precisely this: a step captured the page
        rather than the thing the step was about, and a reader could not tell what had been
        checked. Every acting method below declares its own target, so a converted test gets
        correctly aimed evidence without a single extra line in the test.
        """
        try:
            from framework.reporting import recorder as rec

            target = selector if isinstance(selector, Locator) else self.first_visible(selector)
            handle = target.element_handle(timeout=2_000)
            if handle is not None:
                rec.set_focus(handle)
        except Exception:
            # Framing must never be the reason a test fails. A step with no subject simply
            # gets an unframed screenshot, and the recorder notes why.
            pass

    # ---------------------------------------------------------------- acting

    #: A backdrop that actually blocks the page. The transparent one a dropdown puts up
    #: does not -- it exists to catch an outside click, and treating it as blocking would
    #: break every custom select on the site.
    BLOCKING_BACKDROP = (".cdk-overlay-backdrop-showing:not(.cdk-overlay-transparent-backdrop)")

    #: The panes a dialog's own contents live in. Clicking inside one is how a person
    #: closes the dialog, so it is always allowed.
    OVERLAY_PANE = ".cdk-overlay-pane, [role='dialog'], .mat-mdc-dialog-container"

    def blocking_dialog(self) -> dict | None:
        """The dialog covering the page, if there is one: ``{'text', 'buttons'}``.

        None when the page is usable. What it reports is deliberately what a person would
        see -- the words on the dialog and the buttons it offers -- because that is what
        tells somebody reading a failure what to do about it.
        """
        found = self.page.evaluate(
            r"""(sel) => {
              const backdrop = document.querySelector(sel.backdrop);
              if (!backdrop) return null;
              // A backdrop ON ITS OWN is not a dialog. One is left behind while an overlay
              // animates away, and ngb dropdowns put one up with nothing of their own
              // behind it. Treating those as blocking produced four "a dialog was left
              // open by the previous check" notes in one run, each naming "(a dialog with
              // no text)" three times over because there was nothing there to close --
              // and, far worse, it would have refused perfectly good clicks.
              //
              // So the pane has to be real: on screen, and with something in it.
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const pane = [...document.querySelectorAll(sel.pane)].find(p => {
                const box = p.getBoundingClientRect();
                return box.height > 0 && box.width > 0 && t(p.innerText).length > 0;
              });
              if (!pane) return null;
              return {
                text: t(pane.innerText).slice(0, 220),
                buttons: [...pane.querySelectorAll('button')]
                  .map(b => t(b.innerText)).filter(Boolean),
              };
            }""",
            {"backdrop": self.BLOCKING_BACKDROP, "pane": self.OVERLAY_PANE},
        )
        return found or None

    def _refuse_through_a_dialog(self, target: Locator) -> None:
        """Fail now, naming the dialog, rather than in thirty seconds naming nothing.

        A modal greys the page out and a person cannot reach past it. Trying anyway means
        the failure surfaces wherever the test happened to go next: an invitation that
        succeeded was reported as an invitation that failed, because the step that broke
        was the one after it.
        """
        dialog = self.blocking_dialog()
        if dialog is None:
            return
        try:
            # .first because a caller may hand over a locator matching several elements,
            # and evaluate() is strict. Whether the click is inside the dialog is the same
            # answer for any of them.
            inside = target.first.evaluate(
                "(el, sel) => !!el.closest(sel)", self.OVERLAY_PANE)
        except Exception:
            # If the target cannot be examined, say nothing and let the click report its
            # own problem. A guard that turns one failure into a different one is worse
            # than no guard.
            return
        if inside:
            return                      # clicking inside it is how a person closes it
        buttons = ", ".join(repr(b) for b in dialog["buttons"]) or "none"
        raise AssertionError(
            "A dialog is covering the page, so this click could not have been made by "
            "anybody looking at this screen.\n"
            f"  the dialog says : {dialog['text']!r}\n"
            f"  its buttons     : {buttons}\n"
            "  Close it first. Whatever opened it is responsible for dismissing it -- "
            "see dismiss_alert()."
        )

    def click(self, selector: str | Locator, timeout: float | None = None) -> None:
        """A real click.

        No retry loop, no scroll_into_view, no highlight-then-click dance. Playwright scrolls
        the element into view, waits for it to stop moving, checks it is enabled and that
        the click would actually land on it rather than on something covering it, and
        retries all of that until the timeout. A click that fails here would have failed
        for a person too, which is the behaviour the Selenium engine was hand-built to get.

        With one addition: if a modal is up and this click is not inside it, it is refused
        at once rather than waited on. Playwright would have refused it too, thirty seconds
        later, in a message that named the element instead of the dialog -- and a run that
        kept going through an open "Invitation Sent" dialog reported the invitation as
        having failed when it had worked.
        """
        target = selector if isinstance(selector, Locator) else self.first_visible(selector)
        self._refuse_through_a_dialog(target)
        self.focus(target)
        target.click(timeout=timeout or settings.timeout * 1000)

    def double_click(self, selector: str | Locator, timeout: float | None = None) -> None:
        target = selector if isinstance(selector, Locator) else self.first_visible(selector)
        self.focus(target)
        target.dblclick(timeout=timeout or settings.timeout * 1000)

    def type_text(self, selector: str | Locator, text: str, *, delay: float | None = None) -> None:
        """Type character by character, the way a person does.

        Angular reactive forms validate on individual input events, so a pasted value can
        leave a form in a state no real user produces. Clearing with fill first is both
        faster and safer than the backspace loop the Selenium engine needed -- it removes
        the bug where a half-cleared field sent the portal an IBAN that was the tail of one
        value spliced onto the head of another.
        """
        target = selector if isinstance(selector, Locator) else self.first_visible(selector)
        self.focus(target)
        target.fill("")
        target.type(text, delay=delay if delay is not None else self._typing_delay())

    def fill(self, selector: str | Locator, text: str) -> None:
        """Set a value in one step, for fields where realism does not matter."""
        target = selector if isinstance(selector, Locator) else self.first_visible(selector)
        self.focus(target)
        target.fill(text)

    def press(self, key: str) -> None:
        self.page.keyboard.press(key)

    #: The smallest gap between keystrokes this portal's forms will tolerate.
    #:
    #: Correctness, not presentation, which is why it does not come from the pacing. These
    #: are Angular reactive forms that reformat their own value on every input event, and a
    #: keystroke arriving before the previous one has been handled is simply lost. Measured
    #: here: typing an IBAN with no delay left 'A37544' of 'AE070331234567890123456'.
    #:
    #: It only ever showed up in a pipeline, because the pacing is zero there and the
    #: keystroke delay used to be derived from it. At a desk the pacing happened to produce
    #: about 21ms and the bug was invisible.
    MIN_TYPING_DELAY_MS = 25

    @staticmethod
    def _typing_delay() -> float:
        """How long to wait between keystrokes.

        Never below MIN_TYPING_DELAY_MS, whatever the pacing says. A watchable run types
        more slowly than that; a build types at the floor.
        """
        pause = settings.action_pause_ms
        return max(pause / 12.0, BasePage.MIN_TYPING_DELAY_MS)

    # -------------------------------------------------------------- waiting

    def wait_visible(self, selector: str, *, timeout: float | None = None,
                     what: str | None = None) -> Locator:
        """Wait for something to appear, and explain the page when it does not.

        Every readiness wait in this framework should come through here. A bare wait_for
        that times out reports "element not visible", which cannot tell an expired session
        from a still-loading screen from a genuinely empty table -- and those have different
        owners. Guessing wrong in exactly that situation is how seven framework timeouts
        were once written up as product defects.
        """
        target = self.page.locator(selector).first
        try:
            target.wait_for(state="visible", timeout=timeout or settings.timeout * 1000)
            self.focus(target)
        except PlaywrightTimeout as exc:
            # Raises SessionExpired when the portal has bounced us to login. That is the
            # commonest single cause and deserves its own name rather than a paragraph.
            self.guard_session()
            raise AssertionError(self.explain(what or selector)) from exc
        return target

    def wait_for(self, probe, timeout: float | None = None, poll: float = 150,
                 what: str | None = None):
        """Poll a READ until it answers, and hand back the first answer it gives.

        The counterpart to wait_visible. Playwright waits for elements, but a question asked
        in JavaScript is answered once, with whatever happens to be true at that instant --
        and this portal's screens are read that way because their markup needs it. So a read
        taken immediately after a readiness wait can still catch a half-rendered screen.

        ``probe`` is called repeatedly and the first truthy result is returned. An empty
        list, a zero and a None all mean "not yet", which suits every read here: none of
        them has a meaningful falsy answer. An exception inside the probe is treated the same
        way, because a DOM that is still assembling raises as readily as it returns nothing.

        Returns None on timeout rather than raising. A caller that needs an answer says so
        by passing ``what``, which turns the timeout into an explained failure; a caller for
        whom "nothing there" is a legitimate result -- a grid with no page-size control, say
        -- just gets None.
        """
        deadline = time.monotonic() + (timeout or settings.timeout * 1000) / 1000.0
        while True:
            try:
                answer = probe()
                if answer:
                    return answer
            except Exception:
                pass                    # still assembling; the next pass will find it
            if time.monotonic() >= deadline:
                break
            self.page.wait_for_timeout(poll)

        if what:
            self.guard_session()
            raise AssertionError(self.explain(what))
        return None

    def wait_for_stable(self, read, timeout: float | None = None, poll: float = 250,
                        agreements: int = 2, by=None):
        """Read until the same answer comes back twice, and return it.

        The companion to wait_for, for a read that is not merely late but still growing. A
        grid re-renders in batches after its page size changes, so the first read that
        returns anything returns a prefix of the answer.

        Compared by length BY DEFAULT, because length is what grows and because comparing
        whole row dictionaries would restart the count every time a cell reformats itself.

        ``by`` overrides that, and there are cases where it must. Length only detects a
        change if the answer changes SIZE -- so for anything that swaps its contents while
        keeping its shape, the default declares stability instantly and returns the previous
        contents. Switching the approvals grid between two tabs that both show ten rows did
        exactly that, and the stale rows were reported as a defect in the product. Pass
        ``by=str`` there, or any function of the answer that changes when the answer does.

        ``agreements`` is how many consecutive reads must agree; two is enough for the grids
        here and each extra one costs a poll interval.

        Returns the last answer read, whatever it is. A grid that is genuinely empty settles
        at empty, and that is an answer rather than a failure -- the caller decides what it
        means.
        """
        compare = by or _size_of
        deadline = time.monotonic() + (timeout or settings.timeout * 1000) / 1000.0
        answer = read()
        same = 1
        while time.monotonic() < deadline:
            self.page.wait_for_timeout(poll)
            again = read()
            if compare(again) == compare(answer):
                same += 1
                if same >= agreements:
                    return again
            else:
                same = 1
            answer = again
        return answer

    def settle(self, timeout: float | None = None) -> "BasePage":
        """Wait for the app to stop fetching.

        Far smaller than its Selenium counterpart, which had to install an XHR probe, poll a
        counter, enforce a quiet period and separately watch a MutationObserver for
        rendering. Playwright already waits for rendering before every action, so all that
        is left is the genuinely app-specific question: has Angular finished loading data?
        """
        try:
            self.page.wait_for_load_state("networkidle",
                                          timeout=timeout or settings.timeout * 1000)
        except PlaywrightTimeout:
            # A page that polls never goes idle. That is information, not a failure: the
            # actions that follow do their own waiting.
            pass
        self.guard_session()
        return self

    #: What the browser still holds when the portal has bounced us to login. Read at the
    #: moment of failure, because the three causes are indistinguishable afterwards.
    _SESSION_FACTS = r"""
    () => {
      let held = 'absent', expires = null, now = Math.floor(Date.now() / 1000);
      try {
        const raw = localStorage.getItem('logged-user');
        if (raw) {
          const token = (JSON.parse(raw).accessToken || JSON.parse(raw).access_token || '');
          held = token ? 'present' : 'stored-without-a-token';
          if (token.split('.').length === 3) {
            const body = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
            expires = JSON.parse(atob(body)).exp || null;
          }
        }
      } catch (e) { held = 'unreadable'; }
      return {held: held, expires: expires, now: now,
              keys: Object.keys(localStorage || {}).length};
    }
    """

    def guard_session(self) -> None:
        """Raise when the portal has bounced us to login, saying WHICH thing went wrong.

        Three different failures land here and they have three different answers, so the
        message names the evidence rather than listing possibilities:

        * the token is gone       -- something signed out, or cleared storage
        * the token is expired    -- the run outlived it; this portal issues 15 minutes and
                                     never refreshes, so a long suite must re-authenticate
        * the token is live       -- the SERVER rejected it, which on this portal means
                                     another sign-in took the session over

        The old message said "expired or was taken over by another sign-in", which is the
        two most interesting cases joined by "or" and sent 25 failures to be diagnosed by
        hand.
        """
        if self.route == "/auth/login":
            return                      # this screen is meant to have no session

        on_login = "/auth/login" in (self.page.url or "")

        try:
            facts = self.page.evaluate(self._SESSION_FACTS) or {}
        except Exception:
            facts = {}

        held = facts.get("held", "unknown")

        # Not being redirected proves nothing. The portal's app clears localStorage when a
        # request comes back 401 and stays on whatever route it was on, so a dead session
        # looks like a screen with no data on a perfectly ordinary URL -- and a test reading
        # that screen reports the missing data as a product defect. A tab holding no token
        # cannot be showing anything the portal served, so there is nothing to read.
        if not on_login and held != "absent":
            return
        expires, now = facts.get("expires"), facts.get("now")
        if held == "absent":
            cause = ("the browser holds no token at all, so something signed out or cleared "
                     f"storage ({facts.get('keys')} localStorage keys remain)")
        elif expires and now and expires <= now:
            cause = (f"the token expired {(now - expires) / 60:.1f} minutes ago. This portal "
                     "issues 15-minute tokens and never uses the refresh token it stores, so "
                     "a suite that runs longer than that has to sign in again part way")
        elif expires and now:
            cause = (f"the token is still valid for another {(expires - now) / 60:.1f} "
                     "minutes, so the SERVER rejected it. On this portal that means another "
                     "sign-in took the session over: only one is allowed per user")
        else:
            cause = f"the token could not be read (held={held!r})"

        where = ("The portal redirected to the login page mid-test"
                 if on_login else
                 f"The session died mid-test while the tab stayed on {self.page.url!r}, "
                 "which is what a 401 looks like here: the app clears storage and does not "
                 "navigate, so the screen keeps its layout and loses its data")
        raise SessionExpired(f"{where}, and {cause}.")

    def require_live_session(self, claim: str) -> None:
        """Check the session is alive before asserting that the product lacks something.

        For the assertions that make a negative claim -- this button is absent, this popup
        did not open, this list is empty. Every one of them is also what a dead session looks
        like, and the difference is not visible in the DOM: a signed-out tab renders the same
        layout with no data in it.

        So the claim gets checked for standing before it is made. Costs one localStorage read
        on a path that is already failing.
        """
        try:
            self.guard_session()
        except SessionExpired as exc:
            raise SessionExpired(
                f"{exc}\n  The test was about to report: {claim}\n  That report has been "
                "withheld, because a tab with no working session shows an empty screen "
                "whatever the product does, so it is not evidence of anything."
            ) from exc

    def explain(self, what: str) -> str:
        """Why something is not on screen, phrased in terms of who needs to act.

        Reads the page once and turns what it finds into a verdict. It states the
        observations as well as the conclusion on purpose, so a wrong conclusion can be
        spotted and argued with rather than believed.
        """
        try:
            facts = self.page.evaluate(_PAGE_FACTS) or {}
        except Exception as exc:                      # the page may be gone entirely
            return (f"{what} never appeared on the {self.name} screen, and the page could "
                    f"not be inspected to say why ({exc.__class__.__name__}: {exc}).")

        rows = facts.get("rows", -1)
        if facts.get("login_form"):
            verdict = ("FRAMEWORK -- the login form is on screen, so the session was lost "
                       "before this wait began. Nothing about the product was measured.")
        elif facts.get("token") != "present":
            verdict = (f"FRAMEWORK -- no usable session token in this browser "
                       f"(token={facts.get('token')!r}), so no data was ever going to load.")
        elif facts.get("spinners"):
            verdict = (f"TIMING -- {facts['spinners']} loading indicator(s) are still on "
                       "screen, so the page had not finished loading when time ran out. "
                       "Either the wait is too short or the portal is slow right now.")
        elif facts.get("empty_state"):
            verdict = ("PRODUCT/DATA -- the screen is showing an empty state. The page "
                       "worked; there is simply nothing for it to show.")
        elif rows == 0:
            verdict = ("PRODUCT/DATA -- the table rendered with zero rows. The session is "
                       "alive and the screen loaded, so this is about the data, not us.")
        elif rows > 0:
            verdict = (f"SELECTOR -- the table holds {rows} row(s), so the data arrived and "
                       "the thing being waited for is described wrongly.")
        else:
            verdict = ("UNRESOLVED -- the session looks alive and nothing is loading, but "
                       "the screen does not hold what was expected.")

        return (
            f"{what} never appeared on the {self.name} screen within the time allowed.\n"
            f"  verdict  : {verdict}\n"
            f"  url      : {self.page.url}\n"
            f"  token    : {facts.get('token')}    spinners: {facts.get('spinners')}    "
            f"table rows: {rows if rows >= 0 else 'no table on the page'}\n"
            f"  on screen: {facts.get('text', '')!r}"
        )

    # ------------------------------------------------------- human behaviour

    def narrate(self, message: str) -> None:
        """Show a caption in the browser naming what is happening.

        Kept from the Selenium engine because it is what makes a run watchable, which is a
        requirement here rather than a nicety.
        """
        if settings.headless:
            return
        try:
            self.page.evaluate(
                """(msg) => {
                    let el = document.getElementById('__p10_narration');
                    if (!el) {
                      el = document.createElement('div');
                      el.id = '__p10_narration';
                      el.style.cssText = [
                        'position:fixed','left:50%','bottom:28px','transform:translateX(-50%)',
                        'z-index:2147483647','max-width:78vw','padding:11px 20px',
                        'background:linear-gradient(90deg,#ffbb07 0%,#ea5e22 45%,#ef1a23 100%)',
                        'color:#fff','font:500 14px/1.35 Outfit,Helvetica Neue,Arial,sans-serif',
                        'border-radius:9999px','box-shadow:0 6px 22px rgba(0,0,0,.28)',
                        'pointer-events:none','letter-spacing:.2px','text-align:center'
                      ].join(';');
                      document.body.appendChild(el);
                    }
                    el.textContent = msg;
                }""",
                message,
            )
        except Exception:
            pass

    def navigate(self, url: str) -> None:
        """Go to a URL and return as soon as the navigation is committed.

        Measured against this portal, cold, from a context with an empty cache:

            navigation committed          1.4s
            DOMContentLoaded              8.7s  (32.4s on the same machine headless)
            the login field is visible   +0.2s
            window load                   +0.0s

        DOMContentLoaded is the expensive one and it buys nothing. The app ships as a
        3.2 MB deferred module bundle, so the document is not considered loaded until
        that has downloaded and parsed -- and every fresh browser context pays it again
        with a cold cache. Waiting for it made a first sign-in take anywhere between
        nine and sixty-plus seconds, and when it lost that race the failure said the
        login page had not loaded. It had; it was 200 milliseconds away.

        So this waits for the navigation to commit and hands straight back. Everything
        that follows waits for the element or the data it actually needs, with a budget
        of its own and an error that names the thing that is missing.
        """
        self.page.goto(url, wait_until="commit")

    def goto(self, hash_route: str) -> "BasePage":
        """Go to a route, and actually arrive there even if we are already on it.

        This portal uses hash routing, so ``page.goto`` to the URL the browser is already
        showing changes nothing at all -- no navigation, no re-render, and whatever the
        last caller left on screen stays. A filter, a page size, an open panel.

        That used to be hidden, because every check ran on a brand-new tab and so was never
        already anywhere. Sharing one tab across a file made it visible immediately: a
        check opened the Sub Admin list, found it still filtered by the previous check, and
        read the wrong row.

        So arriving at the route we are on means reloading. It is the only thing that
        re-renders an Angular component under hash routing, and it is what somebody
        pressing the browser's reload button would get.
        """
        target = settings.route(hash_route)
        here = (self.page.url or "")
        if here == target or here.split("#")[-1] == target.split("#")[-1]:
            self.page.reload(wait_until="commit")
        else:
            self.navigate(target)
        return self.settle()

    def current_route(self) -> str:
        url = self.page.url or ""
        return url.split("#", 1)[1] if "#" in url else url

    # ---------------------------------------------------------------- reading a screen
    #
    # These live here, on the base, because they did not and it cost seven errors at forty
    # seconds each. The partner pages had _body(); the rest of the suite had body_text();
    # a page object written against one and a test written against the other missed, and
    # the AttributeError was swallowed by wait_for() and reported as a timeout.

    def body_text(self) -> str:
        """Everything the page is currently showing, whitespace collapsed.

        The coarsest read there is, and the right one for "does the screen say X" -- it
        does not care which element says it, so it does not break when the markup moves.
        """
        return self.page.evaluate(
            "() => document.body.innerText.replace(/\\s+/g, ' ').trim()") or ""

    def says(self, phrase: str) -> bool:
        """Whether that phrase appears anywhere on screen, ignoring case."""
        return phrase.lower() in self.body_text().lower()

    def headings(self) -> list[str]:
        """What the screen calls its own sections, in order, without repeats.

        Long strings are dropped: an element matching [class*=title] is sometimes a whole
        paragraph, and a paragraph is not a heading.
        """
        return [t for t in self.page.evaluate(
            r"""() => [...document.querySelectorAll('h1,h2,h3,h4,[class*=title]')]
                 .map(e => (e.innerText || '').replace(/\s+/g, ' ').trim())
                 .filter(t => t && t.length < 70)
                 .filter((s, i, a) => a.indexOf(s) === i)""") or [] if t]

    def breadcrumb(self) -> list[str]:
        """The trail the portal renders, e.g. ``['Settings', 'User Management', 'Profile']``.

        Here rather than on one page object because it is a portal-wide component and every
        screen that sits more than one level deep has one -- the role list and a user's
        profile both do, and a test comparing the two should not need to know which class
        happens to own the reader.
        """
        return [t.strip() for t in self.page.evaluate(
            """() => [...document.querySelectorAll('[class*=breadcrumb] *')]
                 .map(e => (e.innerText || '').trim())
                 .filter(t => t && !t.includes('\\n'))"""
        ) or [] if t.strip()]
