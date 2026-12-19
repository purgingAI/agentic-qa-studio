"""User Profile (``#/user-profile``), on the Playwright engine.

The part that matters for testing is **Transaction Settings -> Refunds**, which holds the
merchant's preferred refund authentication methods. Whatever is enabled here is what the
refund authentication popup is supposed to offer, so this page is one half of a
cross-screen consistency check.

There is no scrolling code in this file, and that absence is the clearest single thing
this migration bought
-------------------------------------------------------------------------------------
The Selenium page object needed none either, on paper. What it needed was a driver that
told the truth. This chromedriver reports ``is_displayed() == False`` for an element that
is fully rendered but below the fold, and the Transaction Settings heading sits at y=971
against a 665px viewport -- so every wait on this screen asked "is it displayed yet" about
content that was present, correct, and merely further down the page. The fix lived in
``find_visible``, which now scrolls to each candidate before judging it. Getting there cost
six tests forty seconds each in one run, and every one of those was written up as the
product failing to render its own settings.

Playwright does not have the problem at all. An element is visible when it has a non-empty
bounding box, wherever the page happens to be scrolled, and Playwright scrolls to an element
as part of acting on it. So this file waits for the heading and reads the card, and the
665px viewport never comes into it.

What the compiled front end settles about this screen
-----------------------------------------------------
* The card is **genuinely conditional**. ``showTransactionSettingsCard`` is
  ``showTransactionSettings && !isViewerRole``, and ``showTransactionSettings`` is set from
  the token as ``!["RESELLER", "PARTNER"].includes(userType)``. So it is missing for exactly
  three roles and renders for a Merchant Admin. Its absence is an entitlement fact, not a
  broken selector, which is why :meth:`wait_ready` says so in as many words instead of
  letting a bare timeout imply the page is broken.
* Each option is ``div.up-refund-option`` holding a ``span.up-refund-label`` and a
  ``label.up-toggle`` that wraps ``input[type=checkbox]`` and ``span.up-toggle-slider``.
  The checkbox carries the state; the slider is what a person presses. The input is styled
  ``opacity: 0; width: 0; height: 0``, so it has no box at all and cannot be clicked --
  reading the input and clicking the label is not a preference, it is the only way round.
* The click handler is on the **input**, not the label: the label's own listener does
  nothing but ``$event.stopPropagation()``. Clicking the label still works, because a label
  wrapping its control forwards activation to it, and stopping propagation does not cancel
  that.
* The guard is client-side and immediate. ``toggleTransactionSetting`` computes the
  requested state and, if none of ``pinEnabled``/``mfaEnabled``/``otpEnabled`` would remain,
  calls ``event.preventDefault()`` -- which reverts the checkbox -- and raises
  ``warningDialogWithTitle("At least one transaction setting must be enabled.", "Cannot
  Disable")``. Nothing is sent to the server on that path.
* While a save is in flight the three checkboxes are bound ``disabled`` to
  ``savingTransactionSettings``, and the handler bails out early anyway. Two toggles in
  quick succession therefore lose the second one silently, which is why every toggle here
  is followed by :meth:`settle`.
"""
from __future__ import annotations

from framework.config import settings
from framework.pw.base_page import BasePage

#: The three refund authentication methods, in render order.
AUTH_METHODS = ("OpenWallet Biz App PIN", "MFA Authenticator", "Email OTP")

#: Each method with its enabled state, read in one round trip.
#:
#: Carried over from the Selenium page object with its logic intact, plus an ``index``,
#: which is how a caller reaches the matching toggle afterwards. Matching by index rather
#: than by rebuilding a text selector keeps the comparison case-insensitive in one place --
#: the Selenium version lowercased both sides and tolerated a label whose case drifted, and
#: a ``:text-is`` selector would not.
_REFUND_METHODS = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  return Array.from(document.querySelectorAll('.up-refund-option')).map((opt, index) => {
    const input = opt.querySelector('input[type=checkbox]');
    return {
      index: index,
      label: t(opt.innerText),
      enabled: input ? input.checked === true : null,
      hasInput: !!input
    };
  });
}
"""

#: The blocking dialog, if one is showing.
#:
#: ``{'present': True, 'text': 'Cannot Disable At least one ...', 'buttons': ['Close']}``
_ALERT = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = el => { const r = el.getBoundingClientRect();
      return !!(r.width && r.height) && getComputedStyle(el).visibility !== 'hidden'; };
  const d = Array.from(document.querySelectorAll(
      '.alert-dialog-panel, mat-dialog-container, .alert-dialog')).filter(vis)[0];
  if (!d) return {present: false, text: '', buttons: []};
  return {
    present: true,
    text: t(d.innerText),
    buttons: Array.from(d.querySelectorAll('button')).filter(vis)
               .map(b => t(b.innerText)).filter(Boolean)
  };
}
"""


class UserProfilePage(BasePage):
    name = "User Profile"
    route = "/user-profile"

    #: The Transaction Settings heading, quoted from the component's own template:
    #: ``elementStart(0, "div", 84)(1, "p", 38); text(2, "Transaction Settings")`` where
    #: const 84 is ``up-card up-half-card`` and const 38 is ``up-card-title``.
    SECTION = "p.up-card-title:text-is('Transaction Settings')"

    #: The whole Transaction Settings card, title and toggles together -- what a screenshot
    #: of this page should show. Anchored on the section it contains rather than on its own
    #: text, because there are several ``up-card`` elements on this screen and only this one
    #: holds the refund options.
    CARD = "div.up-card:has(div.up-transaction-section)"

    OPTION = "div.up-refund-option"
    LABEL = "div.up-refund-option span.up-refund-label"

    #: The switch a person presses, RELATIVE to one option and only usable that way.
    #: Security Settings further down the same page uses ``up-toggle`` for its own two
    #: switches, so a page-wide ``.up-toggle`` reaches controls that have nothing to do
    #: with refunds. Resolving it inside an option rather than scoping it with a prefix
    #: also keeps it counted per option, which is what :meth:`_toggle_for` relies on.
    TOGGLE = "label.up-toggle"

    #: Every container the portal's AlertDialogComponent can arrive in.
    #: ``this.dialog.open(AlertDialogComponent, {panelClass: "alert-dialog-panel", ...})``
    #: names the first; the other two are the Material container and the older wrapper, kept
    #: because they cost nothing and the bundle does not rule them out.
    ALERT = ".alert-dialog-panel, mat-dialog-container, .alert-dialog"

    def open(self) -> "UserProfilePage":
        """Land on the profile, genuinely reloading it if we are already there.

        The reload is not a formality. TC_016 and TC_022 prove a setting was SAVED by
        coming back to this page and reading it again, and navigating to a hash URL we are
        already on is a same-document navigation: Angular never re-runs ``ngOnInit``, so
        ``loadTransactionSettings`` is never called and the value read back is the one still
        sitting in the component. That would pass whether or not the server had stored
        anything, which is the one thing those tests exist to find out.
        """
        if self.route in (self.page.url or ""):
            self.page.reload(wait_until="commit")
        else:
            self.navigate(settings.route(self.route))
        self.recover_session_if_needed()
        return self.wait_ready()

    def recover_session_if_needed(self) -> bool:
        """Sign in again if we have landed on the login page. Returns whether it did.

        Here, and deliberately not in BasePage, because this is the one screen where losing
        the session can leave a SHARED environment changed. TC_016, TC_021, TC_022 and
        TC_023 each toggle a refund authentication preference and restore it in a finally
        block, and that restore calls this method. If the session dies during the test, the
        restore cannot run, and the setting stays flipped for whoever looks next -- which
        happened once: a full run ended with the profile modified and nothing to say so.

        Everywhere else, a dead session should fail loudly through guard_session rather than
        be papered over. A test that quietly re-authenticates mid-way is a test that can no
        longer tell you the portal logged you out.
        """
        if "/auth/" not in (self.page.url or ""):
            return False

        from framework.pw.pages.login_page import LoginPage

        print("  The session was gone when reaching the profile, so signing in again "
              "to let the cleanup finish. A refund authentication preference would "
              "otherwise be left changed.", flush=True)
        LoginPage(self.page).sign_in()
        self.navigate(settings.route(self.route))
        return True

    def wait_ready(self, timeout: float = 40_000) -> "UserProfilePage":
        """Wait for the Transaction Settings card, and settle so its values are real.

        Two separate things, and skipping the second is a quiet trap. The heading renders
        from the template as soon as the route resolves, while the three toggles show the
        component's own defaults -- ``{pinEnabled: true, mfaEnabled: false, otpEnabled:
        false}`` -- until ``getTransactionSettings`` answers and ``applyTransactionSettings``
        overwrites them. There is no spinner to wait for. So a read taken on the heading
        alone reports the defaults with complete confidence, and it would be right about
        them roughly as often as the merchant happens to agree with the developer.
        """
        self.wait_visible(
            self.SECTION, timeout=timeout,
            what="the Transaction Settings heading on the User Profile. The card is "
                 "conditional -- showTransactionSettingsCard is showTransactionSettings "
                 "&& !isViewerRole, and showTransactionSettings is false only for a "
                 "RESELLER or PARTNER token role -- so for a Merchant Admin it should "
                 "render, and its absence means the signed-in role, not a broken selector")
        self.settle(timeout=15_000)
        # Every step that lands on this page is about the transaction settings, so frame
        # them. Reading is done in JavaScript and touches nothing, which would otherwise
        # leave the screenshot showing the top of the page with the settings cut off.
        self.focus(self.CARD)
        return self

    def is_loaded(self) -> bool:
        return self.is_visible(self.SECTION, timeout=10_000)

    def card_is_present(self) -> bool:
        """Whether this role gets the Transaction Settings card at all."""
        return self.is_visible(self.CARD, timeout=5_000)

    def sections(self) -> list[str]:
        self.focus(self.CARD)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const vis = el => { const r = el.getBoundingClientRect(); return !!(r.width && r.height); };
              return Array.from(document.querySelectorAll('.up-card-title, h1, h2, h3, h4'))
                .filter(vis).map(e => t(e.innerText)).filter(Boolean);
            }""") or []

    # ------------------------------------------------- refund auth methods

    def refund_auth_methods(self) -> list[dict]:
        """Each method with its enabled state.

        ``[{'index': 0, 'label': 'OpenWallet Biz App PIN', 'enabled': True, ...}, ...]``

        Only meaningful once the fetch behind the card has landed. :meth:`wait_ready`
        guarantees that; a read taken before it does not.
        """
        self.focus(self.CARD)
        return self.page.evaluate(_REFUND_METHODS) or []

    def enabled_auth_methods(self) -> list[str]:
        return [m["label"] for m in self.refund_auth_methods() if m.get("enabled")]

    def disabled_auth_methods(self) -> list[str]:
        return [m["label"] for m in self.refund_auth_methods() if m.get("enabled") is False]

    def is_method_enabled(self, label: str) -> bool | None:
        for method in self.refund_auth_methods():
            if method["label"].strip().lower() == label.strip().lower():
                return method.get("enabled")
        return None

    def _find_method(self, label: str) -> dict:
        """The method row for this label, or a failure that lists what is actually there."""
        methods = self.refund_auth_methods()
        for method in methods:
            if method["label"].strip().lower() == label.strip().lower():
                return method
        raise AssertionError(
            f"Refund authentication method {label!r} was not found. "
            f"Available: {[m['label'] for m in methods]}"
        )

    def _toggle_for(self, method: dict):
        """The switch belonging to a method row read by :meth:`refund_auth_methods`.

        By position within the refund options, which is how the two stay tied together:
        the read and the click then refer to the same option rather than to two independent
        matches of a loose rule. The Selenium object asked JavaScript to hand back the
        element; a locator does the same job without the round trip, and Playwright
        re-resolves it at click time if the card has re-rendered in between.
        """
        # Indexed over the OPTIONS, the collection the read itself enumerated. Indexing over
        # the toggles would drift by one the moment an option rendered without a switch --
        # the very state TC_015 exists to catch -- and a drift of one in a mutating test
        # writes the wrong merchant preference.
        option = self.page.locator(self.OPTION).nth(method["index"])
        return option.locator(self.TOGGLE)

    # ------------------------------------------------- the "Cannot Disable" guard

    def alert(self) -> dict:
        """The blocking dialog, if one is showing.

        ``{'present': True, 'text': 'Cannot Disable At least one ...', 'buttons': ['Close']}``
        """
        info = self.page.evaluate(_ALERT) or {"present": False, "text": "", "buttons": []}
        if info.get("present"):
            # Frame the dialog, not the card behind it. TC_022's next four assertions are
            # all about this dialog, and the last thing to declare a subject was a read of
            # the toggles, so without this the step that judges the guard is evidenced by a
            # screenshot ringing the control it is not talking about.
            self.focus(self.ALERT)
        return info

    def dismiss_alert(self, timeout: float = 10_000) -> bool:
        """Close the blocking dialog and prove it has actually gone.

        Waiting matters: a Material dialog animates out, so a check taken straight after
        the click still finds it on screen.

        Returns False when there was nothing to close and False again when something was
        there and would not go, which the Selenium version could not distinguish because it
        reported success either way. No caller depends on telling those two apart today;
        every test that cares asserts on :meth:`alert` afterwards instead, which is the
        stronger claim.
        """
        info = self.alert()
        if not info.get("present"):
            return False

        # Chained rather than concatenated: ALERT is a comma-separated list, so
        # f"{ALERT} button" would scope the button to the LAST alternative only and match
        # every other button on the page for the first two. Filtered to what is visible for
        # the same reason the read above is, because a closed dialog's pane can linger in
        # the DOM and an unfiltered .first would aim the click inside it.
        dialog = self.first_visible(self.ALERT)
        for label in info.get("buttons") or ["Close"]:
            button = dialog.locator(f"button:text-is({self._quoted(label)})")
            if button.count():
                self.click(button.first)
                break
        else:
            self.press("Escape")

        try:
            # The same filtered locator, so "hidden" means no visible dialog remains rather
            # than something about whichever container happens to come first in the DOM.
            dialog.wait_for(state="hidden", timeout=timeout)
        except Exception:
            # Still up. Say so honestly by reading the page again rather than reporting a
            # success the caller cannot check.
            return not self.alert().get("present")
        return True

    @staticmethod
    def _quoted(value: str) -> str:
        """A value safe to drop inside a Playwright text selector."""
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")
        return "'" + escaped + "'"

    def try_set_method(self, label: str, enabled: bool) -> dict:
        """Attempt a toggle and report what happened, without raising.

        Returns ``{'changed': bool, 'before': bool, 'after': bool, 'alert': {...}}``.

        Separate from :meth:`set_method` because a *refused* toggle is a legitimate outcome
        here, not an error: the portal blocks disabling the last enabled method. A test
        needs to assert on that refusal, which means it has to be handed back rather than
        raised.
        """
        method = self._find_method(label)
        before = method.get("enabled")
        if before is None:
            # The Selenium object could not tell this apart from a missing option, because
            # its is_method_enabled returned None for both. Worth separating: an option
            # rendered without a checkbox is a defect on this screen, and reporting it as
            # "not found" sends whoever reads the failure looking for the wrong thing.
            raise AssertionError(
                f"Refund authentication method {label!r} renders no readable checkbox, so "
                "its state cannot be read and a change to it could not be verified. "
                "Methods on screen: "
                f"{[(m['label'], m['enabled']) for m in self.refund_auth_methods()]}"
            )
        if before == enabled:
            return {"changed": False, "before": before, "after": before,
                    "alert": {"present": False, "text": "", "buttons": []},
                    "already": True}

        self.narrate(f"Attempting to {'enable' if enabled else 'disable'} {label}")
        self.click(self._toggle_for(method))
        self.settle()

        after = self.is_method_enabled(label)
        if after == before:
            # Nothing moved, so either the portal refused or its dialog has not finished
            # animating in. The refusal path sends no request at all -- the guard runs
            # entirely in the browser -- so settle() returns before MatDialog has drawn
            # anything, and a read taken at that instant sees no dialog and reports the
            # guard as missing. That is the exact false negative TC_022 exists to catch, so
            # the dialog is given a moment to appear before the page is judged. Only this
            # branch pays for it: an allowed toggle has already changed the checkbox by
            # here, because the component updates its own state before it posts.
            self.is_visible(self.ALERT, timeout=4_000)
            after = self.is_method_enabled(label)

        return {"changed": after != before, "before": before, "after": after,
                "alert": self.alert(), "already": False}

    def set_method(self, label: str, enabled: bool) -> "UserProfilePage":
        """Turn a refund authentication method on or off.

        Clicks the ``<label>``, not the ``<input>``: the checkbox is styled to a zero-sized,
        fully transparent box, so it has nothing to click, and the visible slider fills the
        label. Playwright lands on the slider, which is a descendant of the label, and the
        label forwards the activation to the checkbox.

        MUTATING -- this changes a real merchant preference. Any test using it must restore
        the original value.
        """
        result = self.try_set_method(label, enabled)
        if result.get("already"):
            return self
        # A refused toggle leaves a modal dialog on screen. Clearing it here keeps the page
        # usable for whatever the caller does next -- restoring other settings, most often.
        self.dismiss_alert()
        return self
