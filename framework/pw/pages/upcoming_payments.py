"""The Upcoming Payments Calendar on the Payout screen.

Every selector here was read off the live page before a line of it was written, because a
locator written from a user story is a guess and this suite has paid for guesses before.
What the survey found, and what the structure actually is:

    div.upcoming-payments-card
      div.dashboard-calendar
        div.calendar-header
          div.calendar-title        "October 2026"
          div.calendar-nav
            button.calendar-nav-btn   back     (disabled on the current month)
            button.calendar-nav-btn   forward
        div.calendar-weekdays       S M T W T F S
        div.calendar-grid
          div.calendar-day          35 of them; .today marks today, .outside marks the
                                    days belonging to the neighbouring months
      div.dashboard-calendar-details
        div.upcoming-payments-header
          div.upcoming-payments-title   "Upcoming Payments"
          div.upcoming-payments-arrow   the orange arrow
        div.payment-details-list        the cards, when there are any
        div.payment-empty-state         "No Upcoming Payments", when there are none

Two measured facts that shape the methods below.

The back button is DISABLED on the current month, not hidden. The story says the merchant
"cannot move back", and those are two different implementations -- a test asserting the
wrong one fails against a feature behaving correctly. Measured: on October 2026 the back
button has ``disabled`` and ``opacity: 0.4`` while remaining visible; move forward one month
and it becomes enabled.

And the nav buttons must be looked up INSIDE the card. ``button.calendar-nav-btn`` on its
own also matches the payout date-filter's own calendar elsewhere on the page, which is
hidden -- an unscoped click there waits thirty seconds for an element nobody can see. That
cost two probe runs before the scoping was spotted.
"""
from __future__ import annotations

import re

from playwright.sync_api import Page

from framework.pw.base_page import BasePage

#: Where the orange arrow is supposed to land, read from the live page rather than the story.
MANAGE_ROUTE = "/payout/manage-upcoming-payments"

#: What the screen says when the merchant has nothing scheduled.
EMPTY_MESSAGE = "No Upcoming Payments"

#: Reads the whole card in one pass. One evaluate rather than a dozen round trips, and more
#: importantly one consistent instant: a calendar read field by field can report a month
#: header from before a navigation and day cells from after it.
_READ = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => {
    if (!e) return false;
    const r = e.getBoundingClientRect();
    const cs = getComputedStyle(e);
    return !!(r.width && r.height) && cs.visibility !== 'hidden' && cs.display !== 'none';
  };
  const card = document.querySelector('div.upcoming-payments-card');
  if (!card) return null;

  const navs = Array.from(card.querySelectorAll('button.calendar-nav-btn')).map(b => ({
    disabled: b.disabled === true || b.getAttribute('aria-disabled') === 'true',
    visible: vis(b),
  }));

  const days = Array.from(card.querySelectorAll('.calendar-day')).map(d => ({
    label: t(d.innerText),
    classes: (d.className || '').toString(),
    outside: /\boutside\b/.test((d.className || '').toString()),
    today: /\btoday\b/.test((d.className || '').toString()),
    selected: /\b(selected|active)\b/.test((d.className || '').toString()),
    marked: /\b(has-|dot|event|payment)/.test((d.className || '').toString()),
  }));

  // The empty state lives INSIDE the list, so "every child of the list" counts the
  // "No Upcoming Payments" message as a payment. It reported the panel showing an empty
  // state and one card at the same time, which reads as a product defect and was mine.
  const cards = Array.from(card.querySelectorAll('.payment-details-list > *'))
    .filter(vis)
    .filter(c => !c.classList.contains('payment-empty-state')
              && !c.querySelector('.payment-empty-state'))
    .map(c => ({
      text: t(c.innerText),
      classes: (c.className || '').toString(),
      selected: /\b(selected|active|highlight)\b/.test((c.className || '').toString()),
      hasAvatar: !!c.querySelector('img, .avatar, .initials, [class*=avatar], [class*=initial]'),
    }));

  const empty = card.querySelector('.payment-empty-state');
  const arrow = card.querySelector('.upcoming-payments-arrow');

  return {
    title: t(card.querySelector('.calendar-title')?.innerText),
    weekdays: t(card.querySelector('.calendar-weekdays')?.innerText),
    navs: navs,
    days: days,
    listTitle: t(card.querySelector('.upcoming-payments-title')?.innerText),
    cards: cards,
    emptyText: empty && vis(empty) ? t(empty.innerText) : null,
    arrowVisible: vis(arrow),
  };
}
"""


class UpcomingPaymentsCalendar(BasePage):
    """The calendar and its list of upcoming scheduled payouts."""

    name = "Upcoming Payments calendar"
    route = "/payout"

    ROOT = "div.upcoming-payments-card"
    TITLE = "div.upcoming-payments-card .calendar-title"
    NAV = "div.upcoming-payments-card button.calendar-nav-btn"
    DAY = "div.upcoming-payments-card .calendar-day"
    ARROW = "div.upcoming-payments-card .upcoming-payments-arrow"
    PAYMENT_CARD = "div.upcoming-payments-card .payment-details-list > *"

    def wait_ready(self, timeout: float = 30_000) -> "UpcomingPaymentsCalendar":
        self.wait_visible(self.ROOT, timeout=timeout,
                          what="the Upcoming Payments card on the Payout screen")
        self.focus(self.ROOT)
        return self

    def read(self) -> dict:
        """Everything the card is showing, in one consistent read."""
        return self.page.evaluate(_READ) or {}

    # ----------------------------------------------------------------- calendar

    def month(self) -> str:
        """The month the calendar is showing, e.g. ``October 2026``."""
        return (self.read().get("title") or "").strip()

    def weekday_headers(self) -> list[str]:
        return [w for w in (self.read().get("weekdays") or "").split(" ") if w]

    def day_labels(self, include_outside: bool = False) -> list[str]:
        days = self.read().get("days") or []
        return [d["label"] for d in days if include_outside or not d["outside"]]

    def today_cell(self) -> str | None:
        """The day number the calendar marks as today, or None if it marks none."""
        for day in self.read().get("days") or []:
            if day["today"]:
                return day["label"]
        return None

    def can_go_back(self) -> bool:
        """Whether the back arrow can actually be pressed.

        Reads ``disabled`` rather than visibility, because that is how this calendar says
        no: on the current month the button stays on screen at 40% opacity with the
        attribute set. A test looking for a hidden button would report a defect against a
        feature doing exactly what was asked of it.
        """
        navs = self.read().get("navs") or []
        return bool(navs) and not navs[0]["disabled"]

    def can_go_forward(self) -> bool:
        navs = self.read().get("navs") or []
        return len(navs) > 1 and not navs[1]["disabled"]

    def go_forward(self) -> str:
        """Move to the next month and return the month now shown."""
        return self._navigate(1, "forward")

    def go_back(self) -> str:
        """Move to the previous month and return the month now shown."""
        return self._navigate(0, "back")

    def _navigate(self, index: int, direction: str) -> str:
        before = self.month()
        self.narrate(f"Moving the calendar {direction} from {before}")
        self.page.locator(self.NAV).nth(index).click(timeout=15_000)
        # Wait for the heading to actually change rather than pausing. Angular redraws the
        # grid after the click, so a read taken on the next statement is a read of the month
        # just left -- the same trap that made a tab switch report the previous tab's rows.
        self.wait_for(lambda: (self.month() or None) if self.month() != before else None,
                      timeout=10_000)
        return self.month()

    def select_day(self, label: str) -> "UpcomingPaymentsCalendar":
        """Click a day in the current month, by its number."""
        self.narrate(f"Selecting day {label} in {self.month()}")
        cell = self.page.locator(
            f"{self.DAY}:not(.outside)").filter(has_text=re.compile(rf"^{label}$"))
        cell.first.click(timeout=10_000)
        self.settle()
        return self

    def selected_day(self) -> str | None:
        for day in self.read().get("days") or []:
            if day["selected"]:
                return day["label"]
        return None

    # ------------------------------------------------------- upcoming payments

    def list_title(self) -> str:
        return (self.read().get("listTitle") or "").strip()

    def payments(self) -> list[dict]:
        """The upcoming payment cards currently listed, as they are rendered."""
        return self.read().get("cards") or []

    def is_empty(self) -> bool:
        """Whether the card is showing its empty state rather than a list."""
        return bool(self.read().get("emptyText"))

    def empty_message(self) -> str:
        return (self.read().get("emptyText") or "").strip()

    def open_manage_scheduled_payments(self) -> "UpcomingPaymentsCalendar":
        """Press the orange arrow, and wait for the route it is supposed to reach.

        Waiting for the URL rather than the network: the arrow calls router.navigate, so the
        address changes with no request at all and a caller reading the route on the next
        statement is racing the router.

        A arrow that goes nowhere is left for the caller to report, because raising here
        would replace a specific finding with a timeout naming this method.
        """
        self.narrate("Opening Manage Schedule Payments from the calendar")
        self.click(self.ARROW)
        try:
            self.page.wait_for_url(lambda url: MANAGE_ROUTE in (url or ""), timeout=20_000)
        except Exception:
            pass
        return self.settle()
