"""The Dashboard (``#/dashboard``) -- wallet balance, KPI cards and the activity chart.

Everything interesting about this screen is a reading problem rather than an interaction
problem, so nearly all of it is JavaScript carried over unchanged from the Selenium page
object. Those scripts are not incidental: each one encodes something about this portal's
markup that cost a wrong result to discover.

The wallet figure is read by the script that already lives in ``login_page``, imported
rather than copied. It holds the two traps this screen is famous for -- the label contains
the digits "10", and the amount is a SIBLING of the label -- and a second copy would mean
two places to get them right.
"""
from __future__ import annotations

import re

from framework.pw.base_page import BasePage
# One definition of the wallet reader, not two. login_page needs it to prove a restored
# session can fetch data; this page needs it to report a balance. The traps it guards --
# "OpenWallet" contributing a number of its own, and the amount living beside the label rather
# than inside it -- are the same traps either way.
from framework.pw.pages.login_page import _WALLET_FIGURE as WALLET_FIGURE

#: The KPI cards rendered across the top of the dashboard.
KPI_CARDS = ("Total Incoming", "Refunds", "Settlements", "Pending Approvals")

_NUMBER = re.compile(r"[-+]?[\d,]*\.?\d+")

#: A KPI card's whole text, found from its heading.
#:
#: The exclusion is the point. The sidebar carries the same words -- Settlements,
#: Notifications, Refunds -- so a naive text match finds the navigation link instead of the
#: card and then parses a number out of a menu entry. Anything living inside navigation is
#: therefore ruled out, and the heading must be a leaf.
_KPI_CARD = r"""
(want) => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const inNav = el => !!el.closest('nav, aside, .sidebar, a[routerlink], a[href^="#/"]');
  const heading = Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,span,div,p,label'))
    .find(e => e.children.length === 0 && t(e.innerText) === want && !inNav(e));
  if (!heading) return '';
  let node = heading;
  for (let i = 0; i < 4 && node.parentElement; i++) {
    node = node.parentElement;
    const txt = t(node.innerText);
    if (txt.length > want.length + 2) return txt;
  }
  return t(node.innerText);
}
"""

#: Which activity period is currently chosen, read from the computed background.
#:
#: These toggles carry no selected attribute and no aria-pressed, so the only thing that
#: distinguishes the active one is that it has been given a fill.
_SELECTED_PERIOD = r"""
() => {
  // BUTTONS only, and the app's own `active` class.
  //
  // The dashboard has two controls whose options read the same: the month picker, whose
  // chosen item is div.dropdown-item.selected, and the Wallet Activity toggle, whose
  // chosen item is button.active. An earlier version of this looked for the first of the
  // three words with a non-transparent background -- which is the month picker, because
  // it is orange and comes first in the document. So it reported "This Month" while the
  // chart toggle sat on "Today", and a check that clicked Today concluded the toggle did
  // nothing.
  //
  // Reading the class the application sets is reading its own statement about which is
  // active, rather than inferring one from a colour another control happens to share.
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const names = ['Today', 'This Week', 'This Month'];
  const buttons = Array.from(document.querySelectorAll('button'))
    .filter(e => names.includes(t(e.innerText)));
  const marked = buttons.find(e =>
    e.classList.contains('active')
    || e.getAttribute('aria-selected') === 'true'
    || e.getAttribute('aria-pressed') === 'true');
  if (marked) return t(marked.innerText);
  // Nothing marked: fall back to a background that differs from its siblings, but only
  // among the BUTTONS, so the month picker can no longer answer for the chart.
  const distinct = buttons.find(e => {
    const bg = getComputedStyle(e).backgroundColor;
    return bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent'
        && bg !== 'rgb(255, 255, 255)';
  });
  return distinct ? t(distinct.innerText) : '';
}
"""

#: The merchant the dashboard is showing, found by the account number beside the name.
_MERCHANT_NAME = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const el = Array.from(document.querySelectorAll('button,div,span'))
    .find(e => /\d{6,}/.test(t(e.innerText)) && t(e.innerText).length < 60);
  return el ? t(el.innerText) : '';
}
"""


class DashboardPage(BasePage):
    name = "Dashboard"
    route = "/dashboard"

    #: The wallet caption. Used for FRAMING and for readiness, never as proof that data
    #: arrived -- Angular renders this from its template whether or not the API answered.
    #: The figure beside it is the evidence; see :meth:`wallet_balance`.
    WALLET = "text=OpenWallet Biz Wallet"

    MERCHANT_SWITCHER = "button:has-text('Magical Universe'), button[class*='merchant']"
    PERIOD_TOGGLES = ("button:text-is('Today'), button:text-is('This Week'), "
                      "button:text-is('This Month')")

    def is_loaded(self) -> bool:
        return self.is_visible(self.WALLET, timeout=20_000)

    def wait_ready(self) -> "DashboardPage":
        """Wait until the dashboard shell has drawn.

        Deliberately the shell and not the figures. The shell is what the next action needs
        to exist; a test that wants to know whether the numbers actually came should ask
        for them, and :meth:`wallet_balance` returning None is the honest answer when they
        have not. Rolling the two together here would turn "the API was slow" into "the
        Dashboard did not load", which is the wrong sentence for whoever reads the report.
        """
        self.wait_visible(self.WALLET, timeout=45_000, what="the OpenWallet Biz Wallet panel")
        return self.settle()

    # ----------------------------------------------------------------- read

    def focus_summary(self) -> None:
        """Aim the step's screenshot at the wallet and KPI band."""
        self.focus(self.WALLET)

    def wallet_balance(self) -> float | None:
        """The Biz Wallet figure, parsed to a number, or None if it has not arrived.

        The two traps are handled inside the shared script rather than here: the label is
        stripped before a figure is looked for, so the "10" in OpenWallet cannot be mistaken for
        a balance, and the search walks up from the label because the amount is rendered in
        a sibling.
        """
        self.focus_summary()
        try:
            figure = self.page.evaluate(WALLET_FIGURE)
        except Exception:
            return None
        return _first_number(figure or "")

    def wallet_status(self) -> str:
        self.focus_summary()
        body = self.page.evaluate(
            "() => document.body ? document.body.innerText : ''") or ""
        return "ACTIVE" if "ACTIVE" in body else ""

    def kpi(self, name: str) -> dict:
        """Return ``{'amount': float|None, 'transactions': int|None, 'raw': str}`` for a card."""
        self.focus_summary()
        raw = self.page.evaluate(_KPI_CARD, name) or ""
        txns = re.search(r"(\d+)\s*Txns", raw)
        body = raw.replace(name, "", 1)
        return {
            "amount": _first_number(body),
            "transactions": int(txns.group(1)) if txns else None,
            "raw": raw,
        }

    def kpi_names_present(self) -> list[str]:
        """Which card captions appear anywhere on the page.

        A page-level presence check, and worth knowing it is only that: the rail carries
        Settlements, Refunds and Notifications as navigation labels, so this cannot tell a
        card from a menu entry. :meth:`kpi` is the one that finds the card itself, because
        its script rules out anything inside navigation.
        """
        self.focus_summary()
        body = self.page.evaluate(
            "() => document.body ? document.body.innerText : ''") or ""
        return [card for card in KPI_CARDS if card in body]

    def period_buttons(self) -> list[str]:
        self.focus(self.PERIOD_TOGGLES)
        return [text for text in self.texts_of(self.PERIOD_TOGGLES) if text]

    def selected_period(self) -> str:
        self.focus(self.PERIOD_TOGGLES)
        return self.page.evaluate(_SELECTED_PERIOD) or ""

    def merchant_name(self) -> str:
        self.focus(self.MERCHANT_SWITCHER)
        return self.page.evaluate(_MERCHANT_NAME) or ""

    # ------------------------------------------------------------------ act

    def select_period(self, period: str) -> "DashboardPage":
        """Switch the Wallet Activity chart between Today / This Week / This Month.

        Through the text engine rather than ``:text-is``, because the text engine returns
        the SMALLEST element holding the text. ``:text-is`` also matches any wrapper whose
        entire text happens to be "Today", and clicking a wrapper aims at the middle of its
        box, which is not reliably the control inside it. The Selenium original sidestepped
        the same thing by asking for direct text nodes, which CSS cannot express.

        Quoted, so the match is exact rather than a case-insensitive substring: "Today"
        would otherwise answer for anything merely beginning with it.
        """
        self.narrate(f"Switching activity period to {period}")
        self.click(f"text={self._exact_text(period)}")
        return self.settle()

    @staticmethod
    def _exact_text(value: str) -> str:
        """A value in the text engine's exact-match form, e.g. ``"This Week"``."""
        quote = chr(34)
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace(quote, chr(92) + quote)
        return quote + escaped + quote


def _first_number(text: str) -> float | None:
    match = _NUMBER.search((text or "").replace(",", ""))
    if not match:
        return None
    try:
        return float(match.group())
    except ValueError:
        return None
