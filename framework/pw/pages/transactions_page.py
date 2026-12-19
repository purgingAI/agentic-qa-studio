"""Transactions (``#/transaction-report``) -- AG Grid with 22 columns, on Playwright.

Almost everything interesting about this screen belongs to the grid, so it lives in
:class:`framework.pw.components.ag_grid.AgGrid` and this file is mostly the toolbar around
it: the payment channel filter, the search box, and the rows-per-page control that decides
how much of the merchant's history is on the page at all.

The rows-per-page control is the one to understand before writing a test here. It is a
plain ``<select>`` that sits BELOW the grid rather than in AG Grid's own paging panel --
that panel is rendered and left empty, so its Next and Previous buttons do nothing.
"""
from __future__ import annotations

import time

import re

from framework.pw.base_page import BasePage
from framework.pw.components.ag_grid import AgGrid

#: Confirmed live against UAT, in render order.
EXPECTED_COLUMNS = [
    "Date & Time", "Terminal ID", "OpenWallet Transaction ID", "Merchant Order ID",
    "Credit/Debit Transactions", "Transaction Currency", "FX Rate", "Transaction Amount",
    "Fee Amount", "VAT", "Net Amount", "Discounts/Promo", "Status", "Response Message",
    "Transaction Category", "Auth Code", "3DS", "Card Number", "Customer Name",
    "Customer Mobile", "Payment Instrument", "Payment Details",
]

PAYMENT_CHANNELS = ("Biz App", "Web", "Gateway")

#: The rows-per-page control, found by what it offers rather than by being the first
#: ``select`` on the screen.
#:
#: The Selenium page object read its options from ``document.querySelector('select')`` and
#: then set the value on the LAST select it could find. Those are the same element today
#: and would stop being the same element the moment this screen grows a second dropdown,
#: at which point it would read one control's options and write them to another. Marking
#: the control that was read means the write acts on the same element, which is one guess
#: rather than two.
_PAGE_SIZE_SELECT = r"""
() => {
  const selects = Array.from(document.querySelectorAll('select'));
  const numeric = selects.filter(s => {
    const opts = Array.from(s.options).map(o => (o.text || '').trim());
    return opts.length > 1 && opts.every(o => /^\d+$/.test(o));
  });
  if (!numeric.length) return null;
  const chosen = numeric[numeric.length - 1];
  chosen.setAttribute('data-p10-page-size', '1');
  return Array.from(chosen.options).map(o => (o.text || '').trim());
}
"""


class TransactionsPage(BasePage):
    name = "Transactions"
    route = "/transaction-report"

    #: The filter is TWO controls. The first chooses which field to filter on, and its
    #: own label changes to name it -- "Filter by Payment Channel", "Filter by Status".
    #: The second chooses the value, and reads "Select Value" until one is picked.
    #:
    #: Treating them as one is why filter_by_channel waited thirty seconds for a channel
    #: name: the field list was open, and the channels live behind the other control.
    FILTER_FIELD = "div.filter-field-selector button.filter-input-container"
    FILTER_FIELD_OPTION = "div.filter-field-selector button.dropdown-item"
    FILTER_VALUE = ("div.filter-value-area button.filter-input-container, "
                    "div.filter-value-area .filter-input-container")

    #: Kept for callers that only want to open the field list.
    FILTER_BUTTON = "button:has-text('Filter by Payment Channel')"
    EXPORT_BUTTON = "button:has-text('Export')"
    CUSTOMIZE_BUTTON = "button:has-text('Customize')"
    #: There is NO free-text search box on this screen. The only text input outside the
    #: filter is AG Grid's column chooser -- placeholder "Search", aria-label "Search
    #: columns" -- which lives inside the Customize panel and is hidden until it is
    #: opened. Waiting for it to become visible waits forever, which is what two checks
    #: did for fifteen seconds each before reporting "the Search box never appeared".
    #:
    #: Kept only so that a check can assert the column chooser exists. Finding a
    #: transaction goes through the filter: see search().
    COLUMN_SEARCH = "input[placeholder='Search'][aria-label='Search columns']"

    #: The value half of the two-step filter, which appears once a field is chosen.
    #: ``div.filter-value-area`` holds a button for a dropdown field (Payment Channel) and
    #: an input for a free-text one (Transaction ID), so both are named.
    FILTER_VALUE_INPUT = "div.filter-value-area input[placeholder='Enter Value']"

    #: What the filter calls the transaction id. Not "OpenWallet Transaction ID" -- that is the
    #: grid column's header, and the filter uses its own shorter name.
    ID_FIELD = "Transaction ID"

    #: The channel checkboxes carry ids built from the channel name, so "Biz App" gives
    #: ``checkbox-Biz App-level-0``. That space makes ``#checkbox-Biz App-level-0`` an
    #: invalid CSS id selector, which is why every lookup here goes through [id=...].
    CHANNEL_CHECKBOX = "input[id^='checkbox-'][id$='-level-0']"

    PAGE_SIZE_SELECT = "select[data-p10-page-size]"

    def __init__(self, page) -> None:
        super().__init__(page)
        self.grid = AgGrid(page, screen=self.name)

    def wait_ready(self) -> "TransactionsPage":
        self.grid.wait_ready()
        return self

    def is_loaded(self) -> bool:
        return self.is_visible(self.FILTER_BUTTON, timeout=15_000)

    @staticmethod
    def _quoted(value: str) -> str:
        """A value safe to drop inside a Playwright text selector."""
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")
        return "'" + escaped + "'"

    def is_empty(self) -> bool:
        """Whether the grid has finished and has nothing to show.

        Distinct from "no rows were read", which is also true of a grid that has not
        finished. The component renders its own no-rows overlay, and that overlay is the
        only thing that means empty.
        """
        return self.grid.is_empty()

    # ----------------------------------------------------------------- read

    def columns(self) -> list[str]:
        return self.grid.columns()

    def rows(self, limit: int | None = None) -> list[dict]:
        return self.grid.rows(limit=limit)

    def row_count(self) -> int:
        return self.grid.row_count()

    def missing_columns(self) -> list[str]:
        present = {c.lower() for c in self.columns()}
        return [c for c in EXPECTED_COLUMNS if c.lower() not in present]

    def card_numbers(self) -> list[str]:
        return self.grid.column_values("Card Number")

    # ------------------------------------------------------------------ act

    def choose_filter_field(self, field: str) -> "TransactionsPage":
        """Pick which column the filter applies to, e.g. "Payment Channel"."""
        self.narrate(f"Filtering on {field}")
        if not self.is_visible(self.FILTER_FIELD_OPTION, timeout=600):
            self.click(self.FILTER_FIELD)
            self.wait_for(lambda: self.is_visible(self.FILTER_FIELD_OPTION, timeout=500)
                          or None, timeout=8_000, what="the list of filter fields")
        self.page.locator(self.FILTER_FIELD_OPTION).filter(
            has_text=re.compile(rf"^\s*{re.escape(field)}\s*$")).first.click()
        return self.settle()

    def filter_fields(self) -> list[str]:
        """Every column the grid can be filtered on."""
        if not self.is_visible(self.FILTER_FIELD_OPTION, timeout=600):
            self.click(self.FILTER_FIELD)
            self.wait_for(lambda: self.is_visible(self.FILTER_FIELD_OPTION, timeout=500)
                          or None, timeout=8_000, what="the list of filter fields")
        fields = [t.strip() for t in self.texts_of(self.FILTER_FIELD_OPTION) if t.strip()]
        self.press("Escape")
        return fields

    def open_channel_filter(self) -> "TransactionsPage":
        """Open the list of payment channels -- BOTH steps of the filter.

        It used to click the field control and stop, leaving the list of FIELDS open while
        the caller waited for a channel name. The channels live behind the value control,
        which is the one reading "Select Value" until something is chosen.
        """
        self.narrate("Opening the payment channel filter")
        if "payment channel" not in (self.text_of(self.FILTER_FIELD) or "").lower():
            self.choose_filter_field("Payment Channel")
        if not self.is_visible(self.CHANNEL_CHECKBOX, timeout=600):
            self.click(self.FILTER_VALUE)
            self.wait_for(lambda: self.is_visible(self.CHANNEL_CHECKBOX, timeout=500)
                          or None, timeout=8_000, what="the list of payment channels")
        return self.settle()

    def filter_by_channel(self, channel: str) -> "TransactionsPage":
        """Tick a payment channel and wait for the grid to refresh."""
        if channel not in PAYMENT_CHANNELS:
            raise ValueError(
                f"Unknown channel {channel!r}. Known: {', '.join(PAYMENT_CHANNELS)}")
        self.narrate(f"Filtering by payment channel: {channel}")
        # Open the value list first. Without this the channel is simply not on screen,
        # and the click below waits the full timeout for something that was never going
        # to appear.
        self.open_channel_filter()
        by_id = f"input[id='checkbox-{channel}-level-0']"
        if self.is_visible(by_id, timeout=2_000):
            self.click(by_id)
        else:
            # Asked whether the input is VISIBLE rather than merely present, because on
            # these lists it usually is not: the portal hides the real checkbox and draws
            # its own, so the id identifies the control while the label is the only part
            # anybody can press. :text-is resolves to the innermost element carrying the
            # name, so this cannot land on a container wrapping the whole list.
            quoted = self._quoted(channel)
            self.click(f"label:text-is({quoted}), span:text-is({quoted}), "
                       f"div:text-is({quoted})")
        # Shut the list. Left open it covers the toolbar, and the next thing anybody does
        # -- typing in the Search box, which sits right beside it -- waits the full thirty
        # seconds for a control it can see and cannot reach. A method that opens something
        # closes it.
        self.press("Escape")
        self.wait_for(
            lambda: (not self.is_visible(self.CHANNEL_CHECKBOX, timeout=300)) or None,
            timeout=5_000, what="the channel list to close")
        return self.settle()

    def available_channels(self) -> list[str]:
        """The channels the filter offers, read from the checkbox ids.

        Opens the list first -- the ids are not in the document until it is. Reads what is
        really offered rather than the PAYMENT_CHANNELS constant, so a channel the portal
        adds shows up, and one it labels oddly is visible rather than hidden. It currently
        offers a channel called "undefined", which is worth seeing rather than filtering
        out here.

        Framed on whatever wraps the first checkbox rather than on the input itself: these
        inputs are hidden and styled, so the input has no box on screen to ring and an
        assertion step about the offered channels would come back with no subject.
        """
        self.open_channel_filter()
        self.focus(f"{self.CHANNEL_CHECKBOX} >> xpath=..")
        return [
            (box.get_attribute("id") or "").replace("checkbox-", "").replace("-level-0", "")
            for box in self.locator(self.CHANNEL_CHECKBOX).all()
        ]

    def search(self, term: str, field: str = ID_FIELD) -> "TransactionsPage":
        """Find rows by value, through the two-step filter this screen actually has.

        There is no free-text search box here. Measured: the only text input outside the
        filter is AG Grid's column chooser, hidden inside the Customize panel. What the
        toolbar offers is "choose a column, then enter a value", and choosing the column is
        what makes the value box exist at all -- so two checks waited fifteen seconds each
        for a box that was never going to appear.

        Returns the grid to the top first. Reading rows scrolls an AG Grid and the toolbar
        scrolls away with the page, so a search straight after reading looks for a control
        that is on the page and off the screen. A person scrolls back up without thinking
        about it; this does the same. Any open filter list is dismissed too, because it
        covers the controls and clicking through it is not something a person could do.
        """
        self.press("Escape")
        self.grid.scroll_to_top()
        self.page.evaluate("() => window.scrollTo(0, 0)")

        # Two steps, because that is what the screen has. Choosing the column is what
        # makes the value box appear at all -- before that there is nothing on the page to
        # type into, which is why waiting for a "Search box" never succeeded.
        self.choose_filter_field(field)
        self.wait_visible(self.FILTER_VALUE_INPUT, timeout=15_000,
                          what=f"the filter's value box for {field!r}")
        self.type_text(self.FILTER_VALUE_INPUT, term)
        self.press("Enter")
        return self.settle()

    # ------------------------------------------------------------- page size

    def page_size_options(self) -> list[str]:
        options = self.page.evaluate(_PAGE_SIZE_SELECT) or []
        if options:
            self.focus(self.PAGE_SIZE_SELECT)
        return options

    def show_max_rows(self) -> "TransactionsPage":
        """Raise the page size to its largest option.

        Needed because the grid shows only the newest ten rows by default, and every refund
        this suite issues lands at the top. After a day of runs all ten were refunds, and
        the refund tests failed with "No Sale transaction is available to refund" while the
        merchant had plenty just below the fold. A suite must not be defeated by its own
        footprints.

        No JavaScript fallback any more. The Selenium version needed one because the styled
        control was reported non-interactable; ``select_option`` sets the value through the
        DOM and fires the change event Angular listens for, which is exactly what that
        fallback was doing by hand.
        """
        options = [o for o in self.page_size_options() if o.isdigit()]
        if not options:
            return self
        biggest = max(options, key=int)
        self.narrate(f"Showing {biggest} transactions per page")
        control = self.locator(self.PAGE_SIZE_SELECT).first
        self.focus(control)
        control.select_option(label=biggest)
        return self.settle(timeout=25_000)

    # ------------------------------------------------------------ categories

    def sale_transactions(self, widen: bool = False) -> list[dict]:
        """Rows in the Sale category -- the ones that can be refunded.

        Set ``widen`` to raise the page size first, which is what any test needing a
        refundable Sale should do: at the default ten rows the newest refunds crowd them
        out entirely.
        """
        found = [r for r in self.rows()
                 if (r.get("Transaction Category") or "").strip().lower() == "sale"]
        if found or not widen:
            return found
        self.show_max_rows()
        return [r for r in self.rows()
                if (r.get("Transaction Category") or "").strip().lower() == "sale"]

    #: Statuses that mean the money actually moved, so there is something to give back.
    #:
    #: Matched as substrings and case-insensitively, because the portal's wording is its
    #: own to change and "Success", "Successful" and "SUCCESS" are the same fact.
    SETTLED = ("success", "captured", "settled", "completed", "complete", "approved",
               "paid", "accepted")

    def settled_sales(self, widen: bool = False) -> list[dict]:
        """Sales a merchant could actually refund.

        A Sale is not refundable just because it is a Sale. A pending one has not taken
        the money yet, and a portal offering to refund it would be the defect -- but
        sale_transactions() filters on the category column and nothing else, so four
        refund checks took a pending sale, found no Issue Refund action and reported that
        "a merchant has no way to refund a successful sale". The transaction was not
        successful. Four product defects were reported and none of them existed.

        Callers that find none should SKIP and say which statuses they saw, rather than
        assert against a condition the data does not hold.
        """
        return [row for row in self.sale_transactions(widen=widen)
                if any(word in (row.get("Status") or "").strip().lower()
                       for word in self.SETTLED)]

    def refund_transactions(self) -> list[dict]:
        return [r for r in self.rows()
                if (r.get("Transaction Category") or "").strip().lower() == "refund"]

    # ---------------------------------------------------------- detail drawer

    def _cell_for(self, tx_id: str):
        """The visible grid cell holding ``tx_id``, or None if it is not on screen.

        The selector is chained rather than a plain ``div.ag-cell:text-is(...)``, and the
        difference is the whole method. AG Grid wraps every value in a
        ``div.ag-cell-wrapper``, so a cell's own text nodes are empty and ``:text-is``,
        which matches an element's OWN text, finds nothing at all. Measured against this
        grid: ``div.ag-cell:text-is('2026-09-29 15:16:45')`` matches 0 elements while the
        value sits plainly in the first row.

        ``>> text='...'`` searches INSIDE each cell, and the quotes make it exact rather
        than a substring, which matters for transaction ids: one id is quite often a
        substring of another and a loose match would open the wrong record. It resolves to
        the element holding the text rather than the cell, which is what should be clicked
        anyway.
        """
        selector = f"div.ag-cell >> text={self._quoted(tx_id)}"
        if not self.is_visible(selector, timeout=500):
            return None
        return self.first_visible(selector)

    def _scroll_to_cell(self, tx_id: str, timeout: float):
        """Walk the grid down a screen at a time until the row renders.

        This loop is about the product, not about flakiness, which is why it survives the
        move to Playwright while every other retry in the Selenium engine does not: a row
        outside the rendered window is not in the DOM at all, so no amount of waiting will
        produce it. Something has to scroll it into existence first.

        Each probe gives the cell half a second to appear, which is also what paces the
        walk. Reaching the bottom wraps back to the top, because the drawer a previous step
        closed may have left the grid part way down.
        """
        deadline = time.monotonic() + timeout / 1000.0
        while time.monotonic() < deadline:
            if not self.grid.scroll_down():
                self.grid.scroll_to_top()
            found = self._cell_for(tx_id)
            if found is not None:
                return found
        return None

    def open_transaction(self, tx_id: str, timeout: float = 20_000) -> "TransactionsPage":
        """Open a transaction's detail drawer by double clicking its ID cell.

        Double click, not single -- the grid follows the same "open this record" convention
        as the Store List.
        """
        self.narrate(f"Opening transaction {tx_id}")
        self.settle()

        cell = self._cell_for(tx_id) or self._scroll_to_cell(tx_id, timeout)

        # Still nothing? The row may have dropped off the page rather than out of the
        # rendered window. The grid is newest-first and this suite's own refunds keep
        # pushing older transactions down, so a transaction read at the start of a test can
        # be below the fold by the end of it. Widening the page brings it back.
        if cell is None:
            self.show_max_rows()
            cell = self._cell_for(tx_id)

        if cell is None:
            raise AssertionError(self._why_not_opened(tx_id, timeout))

        self.double_click(cell)
        return self.settle(timeout=20_000)

    def _why_not_opened(self, tx_id: str, timeout: float) -> str:
        """Whether the record is missing from the data or merely never rendered.

        Those have different owners. A record the grid's own data holds and never draws is
        ours to explain -- virtualisation, a filter, an overlay. A record the data does not
        hold is a question about the date range, and answering it with "the row would not
        render" sends someone to read grid code for an afternoon.
        """
        known = [r.get("OpenWallet Transaction ID") for r in self.rows()]
        in_data = tx_id in known
        return (
            f"Transaction {tx_id} could not be opened: no cell showing that ID appeared "
            f"within {timeout / 1000:.0f}s.\n"
            + (
                "  The grid's data DOES contain it, so the row exists but never "
                "rendered -- suspect the grid's virtualisation, a filter, or an "
                "overlay covering the grid.\n"
                if in_data else
                "  The grid's data does NOT contain it either, so the record is "
                "genuinely absent from the current result set -- check the date range "
                "and filters.\n"
            )
            + f"  IDs currently in the grid data: {known[:12]}"
        )

    def open_export_menu(self) -> "TransactionsPage":
        self.narrate("Opening the Export menu")
        self.click(self.EXPORT_BUTTON)
        return self.settle()

    def open_customize(self) -> "TransactionsPage":
        self.narrate("Opening the Customize panel")
        self.click(self.CUSTOMIZE_BUTTON)
        return self.settle()
