"""Payouts (``#/payout``) -- the module that moves money out of the merchant's wallet.

Four screens, reached from the QUICK ACTIONS cards on the landing page:

* ``#/payout``                          the summary: balance, totals, activity
* ``#/payout/create``                   New Transfer
* ``#/payout/manage-beneficiaries``     Add Beneficiary / List of Beneficiaries
* ``#/payout/manage-upcoming-payments`` Manage Schedule Payments

A note on scope
---------------
Everything in this file READS. Nothing here creates a payout, schedules one, or adds or
removes a beneficiary, because every one of those moves real money or real payment
instructions in a shared environment -- and unlike a refund, a payout has no small safe
amount. The actions that mutate belong in their own page object, added deliberately and
used only by tests that say so in their name.

What the compiled front end settled
-----------------------------------
The Selenium page object found this screen by looking for the words "OpenWallet Biz Balance",
which works and says nothing about where they live. ``PayoutComponent``'s own template
names every block, so the selectors below are quoted from it rather than described:

    consts[2]   [1, "payout-container"]          the whole screen, *ngIf="canView"
    consts[24]  [1, "balance-card"]              label, amount, "Balance last updated at"
    consts[44]  [1, "stats-cards"]  / [45] "stat-card"   Total Payouts, In Transit, Limit
    consts[58]  [1, "quick-actions-section"]     h3 "Quick Actions", uppercased by CSS
    consts[60]  [1, "quick-actions"] / [62] "action-card" / [66] "action-label"
    consts[76]  [1, "btn-view-all-header", 3, "click"]
    consts[98]  [1, "filter-btn", 3, "click"]    Today / This Week / This Month

Two facts from the same read are worth stating because a test would otherwise have to
guess at them:

* each QUICK ACTIONS card is a plain ``<div>`` with a click handler that calls
  ``router.navigate(["/payout/create"])`` and its two siblings. They are not links, so
  there is no href to read and the route can only be confirmed after the click.
* the cards are gated on entitlements -- ``*ngIf="canCreate"`` for Create Payout and
  ``*ngIf="canManage"`` for the other two. A missing card is a permission, not a fault.

The Payout PLUS tab replaces the whole body with ``.payout-coming-soon-container``, so a
wait for the balance card on that tab would time out against a screen that is working
exactly as intended.
"""
from __future__ import annotations

import re

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from framework.config import settings
from framework.pw.base_page import BasePage

#: The summary figures the Merchant Portal delivery plan calls out by name.
SUMMARY_CARDS = ("OpenWallet Biz Balance", "Total Payouts", "In Transit", "Payout Limit")

#: The QUICK ACTIONS cards, and where each one leads. The routes are the arguments the
#: component passes to ``router.navigate``, not a reading of the address bar.
QUICK_ACTIONS = {
    "Create Payout": "/payout/create",
    "Manage Beneficiary": "/payout/manage-beneficiaries",
    "Manage Upcoming Payments": "/payout/manage-upcoming-payments",
}

#: The period filters on the Payout Activity chart.
#:
#: The Selenium page object called these the Recent Transactions filters, which is where
#: they look like they belong -- Recent Transactions is the card above them. They are not.
#: They sit in ``.payout-activity-card .chart-filters`` and drive ``activityFilter``, so
#: pressing one redraws the chart and leaves the transaction list exactly as it was. A test
#: that switched period and then asserted on the list would have been asserting on
#: something nothing had touched.
PERIODS = ("Today", "This Week", "This Month")

_MONEY = re.compile(r"-?[\d,]+\.?\d*")


def to_amount(text) -> float | None:
    """The first money-shaped number in a string, or None.

    Commas are stripped before parsing: the portal renders 2,027,940.74 and float() would
    stop at the first comma and quietly return 2.0.
    """
    if text is None:
        return None
    match = _MONEY.search(str(text))
    if not match:
        return None
    try:
        return float(match.group().replace(",", ""))
    except ValueError:
        return None


#: Each summary card, read from the page rather than from fixed class names. The cards are
#: laid out as a label followed by its figure, so the label anchors the lookup and the
#: number is taken from the same block -- which survives a restyle.
#:
#: Carried over from the Selenium page object with its logic intact, because that logic
#: holds a fix that is easy to lose: the digit test applies to what comes AFTER the label.
#: "OpenWallet Biz Balance" contains a 10, so a test for a digit anywhere in the string was
#: satisfied by the bare label and every card came back holding a product name and no
#: amount at all.
_SUMMARY_JS = r"""
(wanted) => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect();
      return !!(r.width && r.height) && getComputedStyle(e).visibility !== 'hidden'; };
  const out = {};

  for (const label of wanted) {
    // The smallest visible block that names this card and carries a number AFTER the
    // label. Testing the whole string for a digit is not enough: "OpenWallet Biz Balance"
    // contains a 10, so the bare label satisfied it and the card came back with no
    // amount in it at all.
    const block = Array.from(document.querySelectorAll('div,section,article'))
      .filter(vis)
      .filter(e => {
        const x = t(e.innerText);
        if (!x.startsWith(label) || x.length >= 160) return false;
        return /\d/.test(x.slice(label.length));
      })
      .sort((a, b) => t(a.innerText).length - t(b.innerText).length)[0];
    out[label] = block ? t(block.innerText) : null;
  }
  return out;
}
"""

_QUICK_ACTIONS_JS = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
  return Array.from(document.querySelectorAll('.action-card'))
    .filter(vis).map(e => t(e.innerText)).filter(Boolean);
}
"""

_SECTIONS_JS = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
  return Array.from(document.querySelectorAll(
      'h1,h2,h3,h4,.card-title,.section-title,.card-title-section,'
      + '.upcoming-payments-header'))
    .filter(vis).map(e => t(e.innerText)).filter(Boolean);
}
"""


class PayoutPage(BasePage):
    name = "Payouts"
    route = "/payout"

    ROOT = "div.payout-container"

    #: The balance card, which is what "the Payouts summary has loaded" means. Used as the
    #: readiness anchor in preference to the words "OpenWallet Biz Balance": the label is part of
    #: the template and renders whether or not the figures arrived, whereas this card is
    #: itself behind an ngIf.
    SUMMARY = "div.balance-card"
    BALANCE_LABEL = "div.balance-card span.balance-label"
    STAT_CARD = "div.stats-cards div.stat-card"

    #: What the Payout PLUS tab renders in place of the body. Named so that a reader who
    #: meets a wait_ready timeout on that tab recognises the screen they are looking at.
    COMING_SOON = "div.payout-coming-soon-container"

    QUICK_ACTION_CARD = "div.quick-actions div.action-card"
    ACTION_LABEL = "div.quick-actions div.action-card span.action-label"
    VIEW_ALL = "div.recent-transactions-card button.btn-view-all-header"
    PERIOD_ROW = "div.payout-activity-card div.chart-filters"
    PERIOD_BUTTON = "div.payout-activity-card div.chart-filters button.filter-btn"

    def wait_ready(self, timeout: float = 40_000) -> "PayoutPage":
        """Wait until the balance card has drawn.

        Through wait_visible rather than a bare wait_for, so a timeout distinguishes a lost
        session from a screen still loading from a merchant with no Payouts entitlement --
        the whole container is ``*ngIf="canView"``, so all three look identical from here.
        """
        self.wait_visible(self.SUMMARY, timeout=timeout,
                          what="the OpenWallet Biz Balance card on the Payouts summary")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.SUMMARY, timeout=10_000)

    def open(self) -> "PayoutPage":
        self.navigate(settings.route("/payout"))
        return self.wait_ready()

    # ----------------------------------------------------------------- read

    def summary(self) -> dict[str, str]:
        """Each summary card's full text, keyed by its label.

        ``{'Total Payouts': 'Total Payouts 0.00 +0%', 'In Transit': 'In Transit 0.00 0
        payouts initiated', ...}``
        """
        self.focus(self.SUMMARY)
        return self.page.evaluate(_SUMMARY_JS, list(SUMMARY_CARDS)) or {}

    def summary_amount(self, card: str) -> float | None:
        """The figure on one summary card, e.g. ``summary_amount('Total Payouts')``.

        The label is removed before parsing. "OpenWallet Biz Balance" contains a 10, and
        "Payout Limit 10,000,000.00" would otherwise read as 10.
        """
        text = (self.summary().get(card) or "")
        return to_amount(text[len(card):] if text.startswith(card) else text)

    def in_transit_count(self) -> int | None:
        """How many payouts are in flight, from "N payouts initiated"."""
        text = self.summary().get("In Transit") or ""
        match = re.search(r"(\d+)\s+payouts?\s+initiated", text, re.I)
        return int(match.group(1)) if match else None

    def payout_limit_percent(self) -> float | None:
        """The "N% remaining" figure on the Payout Limit card."""
        text = self.summary().get("Payout Limit") or ""
        match = re.search(r"([\d.]+)\s*%\s*remaining", text, re.I)
        return float(match.group(1)) if match else None

    def balance_updated_at(self) -> str:
        """The "Balance last updated at ..." stamp, or '' when absent."""
        text = self.summary().get("OpenWallet Biz Balance") or ""
        match = re.search(r"last updated at\s+(.+?)$", text, re.I)
        return match.group(1).strip() if match else ""

    def quick_actions(self) -> list[str]:
        """The QUICK ACTIONS cards, in the order they are rendered."""
        self.focus(self.QUICK_ACTION_CARD)
        return self.page.evaluate(_QUICK_ACTIONS_JS) or []

    def sections(self) -> list[str]:
        """The named blocks on the landing page, e.g. Recent Transactions."""
        # The whole container, because the headings this reads are scattered across it and
        # no single one of them is the subject. Without this the step that asks what the
        # screen offers is illustrated by whatever the previous step happened to touch.
        self.focus(self.ROOT)
        return self.page.evaluate(_SECTIONS_JS) or []

    def periods(self) -> list[str]:
        self.focus(self.PERIOD_ROW)
        return [t for t in self.texts_of(self.PERIOD_BUTTON) if t]

    def active_period(self) -> str:
        """Which period the Payout Activity chart is currently showing.

        One selector rather than a class-attribute read of every button, because the class
        is real markup rather than a guess: the template writes it with
        ``classProp("active", activityFilter === "today")`` and its two siblings.
        """
        selected = f"{self.PERIOD_BUTTON}.active"
        if not self.is_visible(selected, timeout=2_000):
            return ""
        self.focus(selected)
        return self.text_of(selected, timeout=5_000)

    # ------------------------------------------------------------------ act

    def select_period(self, label: str) -> "PayoutPage":
        """Switch the Payout Activity period. Read-only: it only redraws a chart."""
        if label not in PERIODS:
            raise ValueError(f"Unknown period {label!r}. Known: {', '.join(PERIODS)}")
        target = f"{self.PERIOD_BUTTON}:text-is({self._quoted(label)})"
        if not self.is_visible(target, timeout=5_000):
            raise AssertionError(
                f"No period filter labelled {label!r}. Rendered: {self.periods()}"
            )
        self.narrate(f"Showing payouts for: {label}")
        self.click(target)
        return self.settle()

    def open_quick_action(self, label: str) -> "PayoutPage":
        """Follow a QUICK ACTIONS card.

        Opening these is safe -- ``Create Payout`` and ``Manage Upcoming Payments`` land on
        a form, and a form that is never submitted moves nothing. No method here submits.

        The card is located rather than fetched by script. The Selenium version had to ask
        the browser for the matching element and hand it back to be clicked, because there
        is no usable XPath for "the card whose label is exactly this"; a Playwright locator
        says it directly, and re-resolves if the row re-renders between finding and
        clicking.
        """
        if label not in QUICK_ACTIONS:
            raise ValueError(
                f"Unknown quick action {label!r}. Known: {', '.join(QUICK_ACTIONS)}"
            )
        card = (f"{self.QUICK_ACTION_CARD}"
                f":has(span.action-label:text-is({self._quoted(label)}))")
        if not self.is_visible(card, timeout=8_000):
            raise AssertionError(
                f"No QUICK ACTIONS card labelled {label!r}. Rendered: {self.quick_actions()}"
            )
        self.narrate(f"Opening {label}")
        self.click(card)

        # Wait for the route the card claims, not for the network to go quiet. The click
        # calls router.navigate, so the address bar changes without any request at all, and
        # a caller reading current_route() straight afterwards is racing the router.
        #
        # A card that goes nowhere is left for the caller to report. Raising here would
        # replace "the Create Payout card led to /payout instead of /payout/create" with a
        # timeout, which names the framework instead of the thing that is wrong.
        expected = QUICK_ACTIONS[label]
        try:
            self.page.wait_for_url(lambda url: expected in (url or ""), timeout=25_000)
        except PlaywrightTimeout:
            pass
        return self.settle()

    @staticmethod
    def _quoted(value: str) -> str:
        """A value safe to drop inside a Playwright text selector."""
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")
        return "'" + escaped + "'"
