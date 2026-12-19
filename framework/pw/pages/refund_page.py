"""The refund flow on Playwright: detail drawer -> Issue Refund -> authentication popup.

Three containers are involved and they are easy to confuse, so they are separated here:

* ``div.modal-drawer``            -- the transaction detail drawer (Issue Refund lives here)
* ``app-refund-preview-modal``    -- the refund form, whose visible box is ``div.modal-overlay``
* the authentication popup        -- appears after Confirm, offering the enabled methods

Both the drawer and the refund form match ``.modal-drawer``/overlay-ish selectors, so every
lookup below is scoped by *content* ("Refund Details", "Issue Refund") rather than by class
alone. Scoping by class picked the wrong container during exploration and made the refund
form look like it had no fields at all.

What the compiled front end could and could not settle
------------------------------------------------------
The refund preview modal ships in a lazily loaded chunk that is not part of the main
bundle, so its markup cannot be read there: every class name for the drawer and the form
below is the one confirmed against the live portal by the Selenium page object this file
replaces, and is carried over rather than re-guessed.

The authentication popup is a different matter, and the bundle names it outright. It is the
shared ``RefundPinDialogComponent``, opened with ``panelClass: "refund-pin-dialog-panel"``,
``backdropClass: "refund-pin-backdrop"``, ``authMethodSelection: true`` and
``confirmLabel: "Refund"``. That is where :attr:`AuthPopup.ROOT` and the "Refund" submit
button come from, and its ``disableClose: false`` is why Escape genuinely dismisses the
popup -- something the Selenium object had established by experiment and could only
describe as a habit.
"""
from __future__ import annotations

import re
import time

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from framework.pw.base_page import BasePage, visible

#: Reasons offered by the "Select Reason" dropdown, confirmed live.
REFUND_REASONS = (
    "Customer Requested Cancellation",
    "Duplicate Transaction",
    "Incorrect Amount Charged",
    "Product/Service Not Delivered",
    "Product/Service Not as Described",
    "Fraudulent / Suspicious Transaction",
    "Order Not Fulfilled",
    "Other (Specify Reason)",
)

#: The smallest refund the portal accepts.
MIN_REFUND = 1.00

_MONEY = re.compile(r"-?[\d,]*\.?\d+")


def to_amount(text) -> float | None:
    if text is None:
        return None
    match = _MONEY.search(str(text).replace(",", "").strip())
    try:
        return float(match.group()) if match else None
    except ValueError:
        return None


#: The drawer's text, taken from the visible drawer rather than the first one in the DOM.
#:
#: The visibility filter is not defensive padding. While the refund form is open there is
#: more than one drawer-shaped element on the page, and reading the wrong one returns the
#: text of a container the merchant cannot see.
_DRAWER_TEXT = r"""
() => {
  const t = s => (s||'').replace(/\s+/g,' ').trim();
  const d = Array.from(document.querySelectorAll('div.modal-drawer'))
    .filter(e => { const r = e.getBoundingClientRect(); return r.width && r.height; });
  return d.length ? t(d[0].innerText) : '';
}
"""

#: Just the "Complete refund history" block, cut out of the drawer's text.
_HISTORY_BLOCK = r"""
() => {
  const t = s => (s||'').replace(/\s+/g,' ').trim();
  const d = Array.from(document.querySelectorAll('div.modal-drawer'))
    .filter(e => { const r = e.getBoundingClientRect(); return r.width && r.height; });
  if (!d.length) return '';
  const body = t(d[0].innerText);
  const start = body.indexOf('Complete refund history');
  if (start < 0) return '';
  const end = body.indexOf('Original Transaction Details', start);
  return end < 0 ? body.slice(start) : body.slice(start, end);
}
"""

#: A labelled value out of the drawer, e.g. "Transaction Amount".
_DRAWER_FIELD = r"""
(label) => {
  const t = s => (s||'').replace(/\s+/g,' ').trim();
  const d = Array.from(document.querySelectorAll('div.modal-drawer'))
    .filter(e => { const r = e.getBoundingClientRect(); return r.width && r.height; });
  if (!d.length) return '';
  const body = t(d[0].innerText);
  const i = body.indexOf(label);
  if (i < 0) return '';
  return t(body.slice(i + label.length, i + label.length + 40));
}
"""


#: One entry in the drawer's "Complete refund history".
#:
#: The label is bounded to three words so it cannot swallow the "Complete refund history"
#: heading above it, and every entry must carry a date and a time -- which is what makes an
#: entry an entry rather than a stray number.
HISTORY_ENTRY = re.compile(
    r"(?P<label>[A-Z][A-Za-z]*(?:\s+[A-Za-z]+){0,2}?)"
    r"\s+(?P<when>\d{1,2}\s+[A-Za-z]+[^\d]{0,12}\d{1,2}:\d{2}\s*[AP]M)"
    r"\s*(?P<sign>-\s*)?(?P<amount>[\d,]+\.\d{2})"
)


def parse_refund_history(block: str) -> list[dict]:
    """Turn the drawer's refund-history text into entries.

    Pure on purpose: it takes a string and returns a list, so it can be exercised without a
    browser. That matters because this is the piece of logic in the suite with the worst
    record. An earlier version split on two labels only, so "Refund Initiated" glued onto
    the entry above it and a payment of 50.00 was read as 1.00 -- and the test reported that
    more had gone back than came in, about an account that balanced perfectly.

    Returns every entry the drawer shows, including non-terminal statuses. A caller
    reconciling money filters to the ones it means.
    """
    out = []
    for found in HISTORY_ENTRY.finditer(block or ""):
        amount = to_amount(found.group("amount"))
        if amount is not None and found.group("sign"):
            amount = -amount
        out.append({
            "label": re.sub(r"\s+", " ", found.group("label")).strip(),
            "amount": amount,
            "when": found.group("when"),
            "raw": found.group(0),
        })
    return out


class TransactionDetailDrawer(BasePage):
    """The drawer that opens when a transaction row is double clicked."""

    name = "Transaction detail"
    route = "/transaction-report"

    ROOT = "div.modal-drawer"
    ISSUE_REFUND = "button:has-text('Issue Refund')"
    CLOSE = "button:text-is('Close')"

    def is_open(self) -> bool:
        return self.is_visible(self.ROOT, timeout=2_000)

    #: What the drawer shows while it is still fetching. Waiting for this to go is the
    #: app's own readiness signal, and nothing else here substitutes for it: the drawer
    #: element appears immediately and the data arrives afterwards, so a test that read it
    #: on arrival got "Loading transaction details" and reported that a Refund record was
    #: not a Refund record. networkidle does not cover it either -- this screen polls, so
    #: settle returns without the drawer having filled.
    LOADING = "Loading transaction details"

    def wait_open(self, timeout: float = 25_000) -> "TransactionDetailDrawer":
        self.wait_visible(self.ROOT, timeout=timeout,
                          what="the transaction detail drawer")
        self.settle()
        self.wait_until_loaded(timeout=timeout)
        return self

    def wait_until_loaded(self, timeout: float = 25_000) -> "TransactionDetailDrawer":
        """Wait until the drawer has actually fetched the transaction.

        Polled rather than waited on as a locator, because the signal is the ABSENCE of a
        phrase inside an element that is already present, which no state of wait_for
        expresses.
        """
        deadline = time.monotonic() + timeout / 1000.0
        last = ""
        while time.monotonic() < deadline:
            last = self.text()
            if self.LOADING.lower() not in last.lower():
                return self
            self.page.wait_for_timeout(300)
        raise AssertionError(
            f"The transaction drawer never finished loading within {timeout / 1000:.0f}s. "
            f"It still reads: {last[:220]!r}"
        )

    def text(self) -> str:
        self.focus(self.ROOT)
        return self.page.evaluate(_DRAWER_TEXT) or ""

    def can_refund(self) -> bool:
        """Whether this transaction offers an Issue Refund action.

        This is the reliable way to find a refundable transaction: the grid shows no
        refunded-to-date column, so the button's presence is the portal's own answer.
        """
        self.focus(self.ROOT)
        return self.is_visible(self.ISSUE_REFUND, timeout=3_000)

    #: One entry of the drawer's refund history: a label, when it happened, and an amount.
    #:
    #: Parsed with a regex over the whole block rather than by splitting on known labels,
    #: and that is the fix rather than a style choice. The previous version split on
    #: "Payment Successful" and "Refund Issued" only, so a "Refund Initiated" entry was not
    #: a boundary and got glued onto the end of the payment entry. The rule "take the LAST
    #: money-shaped token", which exists to skip the clock time, then read the payment
    #: amount off the wrong entry:
    #:
    #:     Payment Successful 29 September - 02:04 PM 50.00
    #:     Refund Initiated   29 September - 03:16 PM - 1.00
    #:
    #: came back as a single entry worth 1.00. TC_017 then reported that transaction
    #: 1000000000000042 had been refunded 4.00 against an original payment of 1.00, and
    #: called it money leaving that never came in. The payment was 50.00 and nothing was
    #: wrong.
    #:
    #: The label is bounded to three words so it cannot swallow the "Complete refund
    #: history" heading above it, and every entry is required to carry a date and a time,
    #: which is what makes an entry an entry.
    #: Kept as an alias so existing references still resolve; the definition is
    #: module-level now, beside the function that uses it.
    _HISTORY_ENTRY = HISTORY_ENTRY

    def refund_history(self) -> list[dict]:
        """The "Refund Information -- Complete refund history" entries.

        ``[{'label': 'Payment Successful', 'amount': 192.0},
           {'label': 'Refund Issued', 'amount': -1.0}]``

        Every entry the drawer shows is returned, including statuses such as "Refund
        Initiated" that are not terminal. A caller reconciling money should filter to the
        ones it means, which is why :meth:`refunded_so_far` counts "Refund Issued" alone.
        """
        self.focus(self.ROOT)
        return parse_refund_history(self.page.evaluate(_HISTORY_BLOCK) or "")

    def refunded_so_far(self) -> float:
        return sum(abs(e["amount"] or 0) for e in self.refund_history()
                   if e["label"] == "Refund Issued")

    def field(self, label: str) -> str:
        """Read a labelled value out of the drawer, e.g. field('Transaction Amount')."""
        self.focus(self.ROOT)
        return self.page.evaluate(_DRAWER_FIELD, label) or ""

    def open_refund(self) -> "RefundPanel":
        self.narrate("Opening Issue Refund")
        if not self.is_visible(self.ISSUE_REFUND, timeout=5_000):
            # A signed-out tab has no Issue Refund button either, and it is the same
            # absence in the DOM. This claim has been wrong that way before.
            self.require_live_session(
                "that this transaction has no 'Issue Refund' button")
            raise AssertionError(
                "This transaction has no 'Issue Refund' button, so it cannot be refunded."
            )
        self.click(self.ISSUE_REFUND)
        panel = RefundPanel(self.page)
        panel.wait_open()
        return panel

    def close(self) -> None:
        """Dismiss the drawer with Escape, and give it a moment to actually go.

        The wait is best effort rather than an assertion because this is housekeeping at
        the end of a test: after a refund the drawer swaps to a result face of its own, and
        failing a passed test over how its last step tidied up would be reporting noise.
        """
        self.press("Escape")
        try:
            self.page.locator(self.ROOT).first.wait_for(state="hidden", timeout=6_000)
        except PlaywrightTimeout:
            pass
        self.settle()


class RefundPanel(BasePage):
    """The refund form (``app-refund-preview-modal``)."""

    name = "Refund panel"
    route = "/transaction-report"

    ROOT = "app-refund-preview-modal div.modal-overlay"
    #: The radio captions are leaf elements, so an exact text match reaches the label a
    #: person clicks rather than the block that contains both options.
    FULL = "text='Full Refund'"
    PARTIAL = "text='Partial Refund'"
    AMOUNT = "input.amount-input"
    REMARKS = "textarea.refund-remarks-textarea"
    REASON = "text='Select Reason'"
    BACK = "button.btn-back"
    CONFIRM = "button.btn-confirm"

    def is_open(self) -> bool:
        return self.is_visible(self.ROOT, timeout=2_000)

    def wait_open(self, timeout: float = 25_000) -> "RefundPanel":
        self.wait_visible(self.ROOT, timeout=timeout, what="the refund form")
        return self.settle()

    def text(self) -> str:
        if not self.is_visible(self.ROOT, timeout=2_000):
            return ""
        self.focus(self.ROOT)
        return self.text_of(self.ROOT)

    # ------------------------------------------------------------ refund type

    def refund_type(self) -> str:
        """'Full Refund' or 'Partial Refund', whichever radio is selected."""
        self.focus(self.ROOT)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s||'').replace(/\s+/g,' ').trim();
              const r = Array.from(document.querySelectorAll('input[name="refundType"]'))
                .find(e => e.checked);
              return r ? t((r.closest('label,div')||{}).innerText||'') : '';
            }""") or ""

    def select_full(self) -> "RefundPanel":
        self.narrate("Selecting Full Refund")
        self.click(self.FULL)
        return self.settle()

    def select_partial(self) -> "RefundPanel":
        self.narrate("Selecting Partial Refund")
        self.click(self.PARTIAL)
        return self.settle()

    def has_amount_field(self) -> bool:
        self.focus(self.ROOT)
        return self.is_visible(self.AMOUNT, timeout=3_000)

    def amount(self) -> str:
        """Whatever the amount box holds, or "" when Full Refund has hidden it.

        Empty rather than raising, because every caller reads this while BUILDING A FAILURE
        MESSAGE. A read that blew up there would replace the assertion the test actually
        made with a timeout about the field, which is the wrong story told loudly.
        """
        if not self.is_visible(self.AMOUNT, timeout=2_000):
            return ""
        field = self.first_visible(self.AMOUNT)
        self.focus(field)
        return field.input_value() or ""

    def set_amount(self, value) -> "RefundPanel":
        """Type an amount, then READ IT BACK, and retry slowly before believing anything.

        The clearing half of the Selenium version is gone and the checking half is not.
        There, the field had to be emptied in a loop until it was actually empty, because
        the portal reformats it as it is typed into and its length changes underneath a
        loop sized to what it held a moment ago. ``type_text`` fills it with an empty
        string first, which empties it in one step regardless of what it reformats to.

        The read-back stays, because an unverified amount asks the portal a question
        nobody chose.

        A live run set this to 1 and the form answered "Amount cannot exceed 50.00" --
        which is impossible for a value of 1, and was the field holding something else
        entirely. The test then reported that the product refused a valid partial
        refund, and the refund popup test behind it failed too because Confirm never
        enabled. Two failures, one unread field.
        """
        field = self.first_visible(self.AMOUNT)
        wanted = str(value)

        def _type_and_read(pace: float) -> str:
            self.type_text(field, wanted, delay=pace)
            self.settle()
            return field.input_value() or ""

        typed = _type_and_read(50)
        if typed.strip() != wanted.strip():
            first_attempt = typed
            typed = _type_and_read(150)
            if typed.strip() != wanted.strip():
                raise AssertionError(
                    f"The refund amount field will not hold what is typed into it.\n"
                    f"  asked for      : {wanted!r}\n"
                    f"  after 50ms/char: {first_attempt!r}\n"
                    f"  after 150ms/char: {typed!r}\n"
                    "  Retyped slowly and it still disagrees, so this is the field, not "
                    "the pace. Nothing was submitted: a refund for an amount nobody "
                    "chose is not a test, it is an accident."
                )
        return self

    # ---------------------------------------------------------------- reason

    #: JS shared by the reason helpers. The known list is passed in as a parameter rather
    #: than interpolated, which keeps the Python free of format-escaping.
    _REASON_JS = r"""
    (reasons) => {
      const t = s => (s||'').replace(/\s+/g,' ').trim();
      const vis = el => { const r = el.getBoundingClientRect(); return !!(r.width && r.height); };
      const known = reasons.map(k => k.toLowerCase());
      return Array.from(document.querySelectorAll(
          'li,.dropdown-item,[role=option],.ng-option,option'))
        .filter(vis).map(e => t(e.innerText))
        .filter(x => known.includes(x.toLowerCase()));
    }
    """

    def _visible_reason_options(self) -> list[str]:
        """Read the reason list WITHOUT touching the dropdown."""
        return self.page.evaluate(self._REASON_JS, list(REFUND_REASONS)) or []

    def _open_reason_dropdown(self) -> None:
        """Open the reason list if it is not already showing.

        Clicking the trigger *toggles* it, so calling this twice closes the list again --
        which is exactly how reading the options and then selecting one found nothing.
        """
        if self._visible_reason_options():
            return
        if not self.is_visible(self.REASON, timeout=3_000):
            raise AssertionError(
                "The 'Select Reason' control was not found in the refund panel. "
                f"Panel text: {self.text()[:400]!r}"
            )
        self.click(self.REASON)
        # The list is read straight out of the DOM by JavaScript, and page.evaluate waits
        # for nothing. Playwright's auto-waiting covers the click and not the read that
        # follows it, so without this the options are counted in the round trip before the
        # dropdown has rendered and the reason list comes back empty. The Selenium version
        # paced here for the same reason; this waits for the thing itself instead.
        deadline = time.monotonic() + 5
        while not self._visible_reason_options() and time.monotonic() < deadline:
            self.page.wait_for_timeout(200)

    def reason_options(self) -> list[str]:
        """Open the reason dropdown and list what it offers."""
        self._open_reason_dropdown()
        return self._visible_reason_options()

    @staticmethod
    def _quoted(value: str) -> str:
        """A value safe to drop inside a Playwright text selector."""
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")
        return "'" + escaped + "'"

    def select_reason(self, reason: str) -> "RefundPanel":
        self.narrate(f"Choosing refund reason: {reason}")
        self._open_reason_dropdown()
        options = self._visible_reason_options()
        if reason not in options:
            raise AssertionError(
                f"Refund reason {reason!r} is not offered. Available: {options}"
            )
        option = f"text={self._quoted(reason)}"
        if not self.is_visible(option, timeout=3_000):
            raise AssertionError(f"Reason option {reason!r} was listed but is not clickable")
        self.click(option)
        self.settle()
        # The option element is destroyed when the dropdown closes, so leave the step
        # pointed at the form itself rather than at a node that no longer exists.
        self.focus(self.ROOT)
        return self

    def selected_reason(self) -> str:
        body = self.text()
        for reason in REFUND_REASONS:
            if reason in body:
                return reason
        return ""

    def set_remarks(self, text: str) -> "RefundPanel":
        self.type_text(self.REMARKS, text)
        return self

    # --------------------------------------------------------------- actions

    def confirm_enabled(self) -> bool:
        self.focus(self.ROOT)
        try:
            return self.first_visible(self.CONFIRM).is_enabled(timeout=3_000)
        except PlaywrightTimeout:
            return False

    def validation_errors(self) -> list[str]:
        self.focus(self.ROOT)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s||'').replace(/\s+/g,' ').trim();
              const vis = el => { const r = el.getBoundingClientRect(); return !!(r.width && r.height); };
              const scope = document.querySelector('app-refund-preview-modal');
              if (!scope) return [];
              return Array.from(scope.querySelectorAll(
                  '[class*=error],[class*=invalid],.text-danger,mat-error'))
                .filter(vis).map(e => t(e.innerText)).filter(Boolean);
            }""") or []

    def confirm(self) -> "AuthPopup":
        self.narrate("Confirming the refund")
        self.click(self.CONFIRM)
        popup = AuthPopup(self.page)
        popup.wait_open()
        return popup

    def back(self) -> None:
        self.click(self.BACK)
        self.settle()


class AuthPopup(BasePage):
    """The popup that asks how to authenticate the refund."""

    name = "Refund authentication"
    route = "/transaction-report"

    #: The popup, named first by the panel class the bundle gives it and then by whichever
    #: pane actually carries the method radios.
    #:
    #: Deliberately not the Selenium object's "any modal-ish element whose text mentions
    #: authentication". That wording also matches the transaction drawer, which WRAPS this
    #: popup and comes first in document order, so a step about the popup was framed on the
    #: whole screen. Naming the pane's own classes keeps this to the popup, and the
    #: :has() keeps it to the pane showing the method choice rather than to some other
    #: overlay that happens to be open.
    #:
    #: It describes the popup's FIRST face only. Once the refund goes through, the pane
    #: swaps to a confirmation with no radios in it, which is why :meth:`close` and the
    #: result readers below find the popup with their own JavaScript instead.
    #: ``div.modal-overlay`` is the last alternative because the refund form next door is a
    #: hand-rolled overlay rather than a Material dialog, so this popup may well be one too
    #: on the transaction path, whose chunk could not be read. It is named only WITH the
    #: radios, which is what keeps it off ``div.modal-drawer`` -- a different class, so the
    #: drawer cannot be matched by it however it is nested.
    ROOT = (
        "div.refund-pin-dialog-panel, "
        "div.cdk-overlay-pane:has(input[name='refundAuthMethod']), "
        "div.modal-content:has(input[name='refundAuthMethod']), "
        "[role=dialog]:has(input[name='refundAuthMethod']), "
        "div.modal-overlay:has(input[name='refundAuthMethod'])"
    )

    def is_open(self) -> bool:
        return self.is_visible(self.ROOT, timeout=2_000)

    def wait_open(self, timeout: float = 25_000) -> "AuthPopup":
        self.wait_visible(self.ROOT, timeout=timeout,
                          what="the refund authentication popup")
        return self.settle()

    #: The popup and the profile spell the same method differently: the profile says
    #: "Email OTP", the popup says just "Email". Matching has to allow for that, or a test
    #: reports a method as missing when it is actually offered under another name.
    #: The two screens name the same option differently *by design*: the profile spells it
    #: out ("MFA Authenticator", "Email OTP") while the popup is terse ("Authenticator",
    #: "Email"). That is a stated requirement, not a defect, so nothing here compares the
    #: exact strings -- everything matches on meaning through this table.
    #:
    #: The table is therefore load-bearing. If the portal renames an option or adds a
    #: fourth, it would quietly stop matching and every cross-screen check would keep
    #: passing while comparing nothing. :meth:`unknown_method_labels` is the guard.
    LABEL_SYNONYMS = {
        "OpenWallet Biz App PIN": ("OpenWallet Biz App PIN", "Biz App PIN", "PIN"),
        "MFA Authenticator": ("MFA Authenticator", "MFA", "Authenticator"),
        "Email OTP": ("Email OTP", "Email", "OTP"),
    }

    _METHOD_JS = r"""
    (variants) => {
      const t = s => (s||'').replace(/\s+/g,' ').trim();
      const vis = el => { const r = el.getBoundingClientRect(); return !!(r.width && r.height); };
      const wanted = variants.map(x => x.toLowerCase());
      const seen = [];
      Array.from(document.querySelectorAll('*'))
        .filter(e => e.children.length === 0 && vis(e))
        .forEach(e => { const x = t(e.innerText).toLowerCase();
                        if (wanted.includes(x) && !seen.includes(x)) seen.push(x); });
      return seen;
    }
    """

    def raw_method_labels(self) -> list[str]:
        """Every method label the popup actually renders, verbatim."""
        variants = [v for group in self.LABEL_SYNONYMS.values() for v in group]
        return self.page.evaluate(self._METHOD_JS, variants) or []

    #: Reads the popup's own method rows verbatim. Scoped to the radio labels rather than
    #: scanning the document, so the word "PIN" sitting on the page behind the popup cannot
    #: be mistaken for an offered method.
    _RENDERED_LABELS_JS = r"""
    () => {
      const t = s => (s||'').replace(/\s+/g,' ').trim();
      const vis = el => { const r = el.getBoundingClientRect();
          return !!(r.width && r.height) && getComputedStyle(el).visibility !== 'hidden'; };
      return Array.from(document.querySelectorAll('label.refund-method-option'))
        .filter(vis).map(e => t(e.innerText)).filter(Boolean);
    }
    """

    def rendered_method_labels(self) -> list[str]:
        """Exactly what the popup calls each method, verbatim and unmapped."""
        # Reading is done in JavaScript and touches nothing, so the step gets no subject
        # unless one is declared here. Every step that reads the offered methods is about
        # this popup, so frame it.
        self.focus(self.ROOT)
        try:
            found = self.page.evaluate(self._RENDERED_LABELS_JS) or []
        except Exception:
            found = []
        # Fall back to the whole-page scan if the popup markup ever changes shape.
        return found or self.raw_method_labels()

    def _translate(self, labels) -> list[str]:
        """Popup labels, expressed in the names the profile uses.

        Translating is the whole point: the popup says "Email", the profile says
        "Email OTP", and both mean the same option. Comparing raw strings would report it
        as missing when it is right there.
        """
        found = {x.lower() for x in labels}
        return [canonical
                for canonical, variants in self.LABEL_SYNONYMS.items()
                if any(v.lower() in found for v in variants)]

    def offered_methods(self, timeout: float = 8_000) -> list[str]:
        """The authentication methods offered, once the popup has finished drawing them.

        Waits for the list to stop changing, because the popup appears before it fills: it
        fetches the merchant's enabled methods, so a read taken as it opens sees an empty
        list or a partial one.

        That is not a theoretical risk. Read once, this reported that the refund popup did
        not offer a method the profile had just saved -- a serious-sounding claim about the
        product, made about a popup that listed it a moment later. It only ever happened
        where nothing slowed the run down, which is to say in a pipeline.

        Stability, not "wait until the method I want is there". Waiting for the expected
        answer would make this unable to report a method that is genuinely missing, which
        is the one thing it exists to do.
        """
        # Two waits, and the order is the whole fix.
        #
        # First, for the popup to have said ANYTHING. Stability alone is not enough here:
        # wait_for_stable returns when two consecutive reads agree, and two reads of a
        # popup that has not loaded agree perfectly -- both say nothing. Comparing by
        # content rather than by count does not help, because [] equals [] either way.
        # That settled on an empty popup in a quarter of a second and reported a method the
        # profile had just enabled as missing, three runs out of three, against a popup
        # that offers it correctly when asked a moment later.
        self.wait_for(self.rendered_method_labels, timeout=timeout, poll=200)

        # Then for the set to stop growing, by content rather than by count: a popup that
        # has drawn the right NUMBER of labels may not yet have drawn their text.
        labels = self.wait_for_stable(self.rendered_method_labels, timeout=timeout, by=str)

        # An empty list is still a possible answer and still reportable. It just takes the
        # full budget to reach, rather than the first two polls.
        return self._translate(labels or [])

    def unknown_method_labels(self) -> list[str]:
        """Popup labels that match no method the framework knows about.

        A wording difference between the two screens is expected and is not reported. An
        *unrecognised* label is different: it means the portal offers something this
        framework cannot see, so every cross-screen check would pass while silently
        ignoring it. That is worth failing on.
        """
        known = {v.lower() for group in self.LABEL_SYNONYMS.values() for v in group}
        return [label for label in self.rendered_method_labels()
                if label.strip().lower() not in known]

    def text(self) -> str:
        """Everything the popup says, or "" once it has gone.

        Empty rather than raising, for the same reason as :meth:`RefundPanel.amount`: every
        caller reads this into a failure message, and after the refund is submitted the
        popup swaps to a confirmation face that ROOT no longer describes.
        """
        if not self.is_visible(self.ROOT, timeout=2_000):
            return ""
        self.focus(self.ROOT)
        return self.text_of(self.ROOT)

    # ------------------------------------------------------------- actions

    PIN_INPUT = "input.pin-input"
    SUBMIT = "button:text-is('Refund')"
    CLOSE = "button:text-is('Close')"

    #: The methods are radios named "refundAuthMethod" (values "pin"/"otp"). They are
    #: visually hidden, so the clickable target is the label wrapping each one.
    METHOD_RADIO = "input[name='refundAuthMethod']"
    METHOD_LABEL = "label.refund-method-option"

    def selected_method(self) -> str:
        """The radio value currently chosen -- 'pin', 'otp', or '' if none."""
        self.focus(self.ROOT)
        return self.page.evaluate(
            """() => {
              const r = Array.from(document.querySelectorAll("input[name='refundAuthMethod']"))
                .find(e => e.checked);
              return r ? r.value : '';
            }""") or ""

    def select_method(self, method: str) -> "AuthPopup":
        """Choose an authentication method by its profile name.

        Clicks the wrapping ``label``: the radio itself is visually hidden, so clicking the
        plain text next to it does nothing -- which is exactly how an earlier version left
        no method selected and the Refund button permanently disabled.

        Accepts the profile's wording even when the popup uses a shorter label, so a caller
        can say "Email OTP" and still hit the option the popup calls "Email".

        The option is chosen by POSITION among the visible labels rather than by a text
        selector built from the label's words, because two of those words -- "PIN" and
        "Email" -- also appear elsewhere on the screen behind the popup.
        """
        variants = [v.lower() for v in self.LABEL_SYNONYMS.get(method, (method,))]
        self.narrate(f"Choosing authentication method: {method}")

        # Whitespace is collapsed before matching, not merely stripped. A label laid out
        # over two lines reaches Python from inner_text as "Email\nOTP", where the synonym
        # table holds "Email OTP", and a newline in the middle is enough to miss a method
        # that is plainly on screen. The Selenium version collapsed it in JavaScript, and
        # so does every other reader here; this restores it on the one path that lost it.
        labels = [re.sub(r"\s+", " ", label).strip().lower()
                  for label in self.texts_of(self.METHOD_LABEL)]
        index = next((i for i, label in enumerate(labels) if label in variants), None)
        if index is None:
            raise AssertionError(
                f"Authentication method {method!r} is not offered. "
                f"The popup shows: {self.raw_method_labels()}"
            )
        self.click(visible(self.METHOD_LABEL, self.page).nth(index))
        return self.settle()

    def has_pin_field(self) -> bool:
        self.focus(self.ROOT)
        return self.is_visible(self.PIN_INPUT, timeout=3_000)

    def enter_pin(self, pin: str) -> "AuthPopup":
        """Type the refund PIN.

        The field is marked ``readonly`` -- it takes keystrokes but refuses programmatic
        edits, so ``type_text`` cannot be used here: it clears with ``fill('')`` first, and
        Playwright refuses to fill a readonly input for the same reason Selenium's
        ``clear()`` raised InvalidElementStateException on it. Typing through the keyboard
        after clicking the field is what a person does, and the portal masks the digits to
        '****' as they land.
        """
        self.narrate("Entering the refund PIN")
        field = self.first_visible(self.PIN_INPUT)
        self.focus(field)
        field.click()
        # Backspaces rather than clearing: harmless when the field is empty, and the only
        # way to empty a readonly input through the keyboard.
        for _ in range(6):
            self.press("Backspace")
        self.page.keyboard.type(str(pin), delay=50)
        return self.settle()

    def submit_enabled(self) -> bool:
        self.focus(self.ROOT)
        try:
            return self.first_visible(self.SUBMIT).is_enabled(timeout=3_000)
        except PlaywrightTimeout:
            return False

    def submit(self) -> "AuthPopup":
        self.narrate("Submitting the refund")
        self.click(self.SUBMIT)
        return self.settle(30_000)

    #: Containers the portal renders transient confirmations into. Text found inside one
    #: of these is *this* refund's outcome; identical-looking text outside one is a row of
    #: the refund history sitting in the drawer behind the popup, i.e. an older refund.
    _BANNER_SCOPES = (
        ".cdk-overlay-pane, .modal-content, [role=dialog], .swal2-popup, "
        ".toast, .toast-container, .alert, .snackbar, mat-snack-bar-container"
    )

    _BANNER_JS = r"""
    (scopes) => {
      const t = s => (s||'').replace(/\s+/g,' ').trim();
      const vis = el => { const r = el.getBoundingClientRect();
          return !!(r.width && r.height) && getComputedStyle(el).visibility !== 'hidden'; };
      const leaves = root => Array.from(root.querySelectorAll('*'))
        .filter(e => e.children.length === 0 && vis(e)).map(e => t(e.innerText));
      const AMOUNTS = /refund\s+of\s+aed\s*[\d,.]+\s*\/\s*aed\s*[\d,.]+/i;
      const OUTCOME = /(refund|amount)/i;
      const VERDICT = /(issued|success|complete|fail|declin|error|reject)/i;

      // Precise wording wins wherever it is -- it is unambiguous on its own.
      const exact = leaves(document).find(x => AMOUNTS.test(x));
      if (exact) return {text: exact, exact: true};

      for (const box of Array.from(document.querySelectorAll(scopes)).filter(vis)) {
        const hits = leaves(box).filter(x => OUTCOME.test(x) && VERDICT.test(x));
        hits.sort((a, b) => b.length - a.length);
        if (hits.length) return {text: hits[0], exact: false};
      }
      return null;
    }
    """

    def result_message(self, timeout: float = 30.0) -> str:
        """The confirmation the portal shows after a refund is submitted.

        The portal has two wordings -- "Refund Of AED 1.00/AED 192.00 Issued" and the
        plainer "You have successfully refunded the amount" -- so the message cannot be
        recognised by its text alone. It is recognised by *where* it renders instead: only
        text inside a dialog or toast counts. That matters because the refund history in
        the drawer behind the popup contains rows reading "Refund Issued", which look like
        a success message but are last week's refund.

        Polled rather than waited on: a toast can dismiss itself, so the first sighting is
        kept even if it has vanished by the time the assertion runs.
        """
        best = ""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = self.page.evaluate(self._BANNER_JS, self._BANNER_SCOPES)
            if found and found.get("exact"):
                return found["text"]
            if found and not best:
                # Keep the first sighting, then allow a moment for the precise wording to
                # replace it -- but never lose it to a toast that dismissed itself.
                best = found["text"]
                deadline = min(deadline, time.monotonic() + 3)
            self.page.wait_for_timeout(400)
        return best

    def result_details(self) -> str:
        """Everything the confirmation screen shows, for the report and for diagnosis."""
        return self.page.evaluate(
            r"""() => {
              const t = s => (s||'').replace(/\s+/g,' ').trim();
              const vis = el => { const r = el.getBoundingClientRect(); return !!(r.width && r.height); };
              const box = Array.from(document.querySelectorAll('.cdk-overlay-pane, .modal-content, [role=dialog]'))
                .filter(vis).sort((a,b) => t(a.innerText).length - t(b.innerText).length)[0];
              return box ? t(box.innerText).slice(0, 800) : '';
            }""") or ""

    def result_amounts(self) -> tuple[float | None, float | None]:
        """(refunded, original) if the confirmation states them, else (None, None)."""
        match = re.search(
            r"AED\s*([\d,]+\.?\d*)\s*/\s*AED\s*([\d,]+\.?\d*)",
            self.result_message(timeout=1) + " " + self.result_details(),
            re.I,
        )
        if not match:
            return None, None
        return (float(match.group(1).replace(",", "")),
                float(match.group(2).replace(",", "")))

    #: Finds the popup itself, whichever face it is showing: it asks for an authentication
    #: method first, then swaps to a confirmation once the refund goes through. Matching the
    #: innermost pane matters -- the transaction drawer wraps it and contains it.
    #:
    #: The button it finds is MARKED rather than returned. A DOM element does not survive
    #: the trip back from ``page.evaluate``, and marking is how the rest of this framework
    #: hands a JS-chosen element to a Playwright click. Old marks are cleared first, so a
    #: click can never land on a button that a previous pass chose and that has since been
    #: replaced.
    _PANE_JS = r"""
    () => {
      const vis = el => { const r = el.getBoundingClientRect();
          return !!(r.width && r.height) && getComputedStyle(el).visibility !== 'hidden'; };
      const t = s => (s||'').replace(/\s+/g,' ').trim();
      document.querySelectorAll('[data-p10-popup-close]')
        .forEach(e => e.removeAttribute('data-p10-popup-close'));
      const FACE = /(authentication method|successfully refunded|refund of aed)/i;
      const pane = Array.from(document.querySelectorAll(
          '.cdk-overlay-pane, .modal-content, .modal-overlay, [role=dialog]'))
        .filter(vis).filter(p => FACE.test(t(p.innerText)))
        .sort((a, b) => t(a.innerText).length - t(b.innerText).length)[0];
      if (!pane) return null;
      const button = Array.from(pane.querySelectorAll('button')).filter(vis)
        .find(b => /^(close|cancel|done|ok|back|×|x)$/i.test(t(b.innerText))) || null;
      if (button) button.setAttribute('data-p10-popup-close', '1');
      return {button: !!button, text: t(pane.innerText).slice(0, 200)};
    }
    """

    def close(self, timeout: float = 15.0) -> None:
        """Dismiss the popup, and do not return until it is actually gone.

        Two traps here, both learned the hard way:

        * ``button:text-is('Close')`` also matches the transaction drawer's Close button
          sitting *behind* this popup. Clicking that one fails -- correctly, since a human
          could not click it either. So the button is looked up inside the popup, not
          across the page.
        * Returning while the overlay is still up leaves it covering the next test. A refund
          test failing that way once took an unrelated profile test down with it, so the
          close is confirmed rather than assumed.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            pane = self.page.evaluate(self._PANE_JS)
            if pane is None:
                return
            try:
                if pane.get("button"):
                    self.click("[data-p10-popup-close]", timeout=5_000)
                else:
                    self.press("Escape")
            except Exception:
                try:
                    self.press("Escape")
                except Exception:
                    pass
            self.page.wait_for_timeout(400)

        pane = self.page.evaluate(self._PANE_JS)
        if pane is not None:
            raise PlaywrightTimeout(
                f"[{self.name}] would not close within {timeout:.0f}s -- it still shows "
                f"{pane.get('text')!r}. Leaving it open would cover the page for whatever "
                "runs next, so this is raised rather than ignored."
            )
