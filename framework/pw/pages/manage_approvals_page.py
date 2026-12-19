"""Manage Approvals (``#/manage-approvals``), on the Playwright engine.

A plain HTML table with status tabs, so it composes :class:`HtmlTable` rather than the AG
Grid component. Four things about this screen are worth knowing before writing a test
against it, and each is quoted from the component rather than guessed at, because guessing
at three of them has already cost this suite something.

* **The grid pages at ten rows.** ``rowsPerPage`` initialises to 10, so a tab advertising
  13 renders 10 of them and that is the paginator working, not records going missing.
* **The pager cannot advance at all.** ``ngb-pagination`` here is configured
  ``directionLinks: false, boundaryLinks: false, ellipses: false``, so it draws no Next
  button. It also binds ``collectionSize`` to ``filteredApprovals.length``, and that getter
  returns only the rows of the page already loaded, so the sum it is given is always
  ceil(rows on this page / rowsPerPage) = 1 and it draws a single link numbered 1. Reaching
  an approval past the first page means widening rowsPerPage, never pressing anything.
* **The rows-per-page control is ``select[name="rowsPerPage"]``.** Worth addressing by name:
  "the first select on the page" is a guess that happens to be right today.
* **The tabs are ``button.status-tab``.** The Status column renders the same words in a
  ``span.status-badge``, so anything matching on text alone can pick a cell for a tab.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Locator, Page

from framework.pw.base_page import BasePage
from framework.pw.components.html_table import HtmlTable

EXPECTED_COLUMNS = [
    "Transaction ID", "Store Name", "Created By", "Submitted On",
    "Net Amount", "Status", "VAT", "Approver",
]

TABS = ("All", "Pending", "Approved", "Processing")

_COUNT = re.compile(r"\((\d+)\)")

#: The tab captions, with a mark left on each one so a read can frame what it read.
#:
#: Addresses the tabs by their own class rather than scanning every button on the screen for
#: one of the four status words, which is what the Selenium version had to do before anyone
#: had read this markup. The class is exact where the text is ambiguous: "Approved" is a
#: Status cell as well as a tab.
_TAB_LABELS = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
  document.querySelectorAll('[data-p10-tab]').forEach(e => e.removeAttribute('data-p10-tab'));
  return Array.from(document.querySelectorAll('div.status-tabs button.status-tab'))
    .filter(vis)
    .map(e => { e.setAttribute('data-p10-tab', '1'); return t(e.innerText); });
}
"""


class ManageApprovalsPage(BasePage):
    name = "Manage Approvals"
    route = "/manage-approvals"

    ROOT = "app-manage-approvals div.main-container"
    TABLE = "table.user-table"
    TAB_BUTTONS = "div.status-tabs button.status-tab"
    TAB_MARKED = "button[data-p10-tab]"
    EMPTY = "div.table-empty"
    PAGER = "div.pager"
    FILTER_BUTTON = "button:has-text('Filter by Transaction ID')"
    FILTER_INPUT = "input[placeholder='Enter Value']"
    DOWNLOAD_REPORT = "button.download-report-btn"

    def __init__(self, page: Page) -> None:
        super().__init__(page)
        self.table = HtmlTable(page, self.TABLE, screen=self.name)

    def wait_ready(self) -> "ManageApprovalsPage":
        """Wait for the tabs, then for the fetches, then for rows or an empty state.

        The tabs rather than the Download Report button, which is what the Selenium page
        object waited for. That control sits behind ``*ngIf="canExport"``, so waiting for it
        would make a role without the export right look like a screen that never loads, and
        the tabs are drawn unconditionally. Rows alone would turn "this merchant has no
        approvals" into a framework timeout, which is a lie about the product.

        The settle in the middle is the half that cannot be dropped. This screen's empty
        state is ``*ngIf="filteredApprovals.length === 0"`` with no isLoading guard, so it is
        on screen from the first paint until the approvals arrive. That is the opposite of
        AG Grid's no-rows overlay, which exists only while the grid is genuinely showing it,
        and it is why copying that component's rows-or-empty wait unchanged is not safe here:
        the empty state would satisfy the wait instantly and a test would go on to measure a
        screen that had not loaded. The Pending tab is the sharp edge, because its count
        renders unconditionally and reads "Pending (0)" until a second request resolves, so
        TC_005 would compare 0 against the Dashboard and report that the two screens
        disagree when in truth neither had finished loading.
        """
        self.wait_visible(self.TAB_BUTTONS, timeout=40_000,
                          what="the Manage Approvals status tabs")
        self.settle()
        self.wait_visible(f"{self.TABLE} tbody tr, {self.EMPTY}", timeout=30_000,
                          what="an approvals row, or this screen's own empty state")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.DOWNLOAD_REPORT, timeout=15_000)

    # ----------------------------------------------------------------- read

    def columns(self) -> list[str]:
        return [c for c in self.table.columns() if c]

    def rows(self) -> list[dict]:
        return self.table.rows()

    def row_count(self) -> int:
        return self.table.row_count()

    def missing_columns(self) -> list[str]:
        present = {c.lower() for c in self.columns()}
        return [c for c in EXPECTED_COLUMNS if c.lower() not in present]

    def tab_labels(self) -> list[str]:
        """The raw tab captions, e.g. ['All', 'Pending (0)', 'Approved', 'Processing']."""
        labels = self.page.evaluate(_TAB_LABELS) or []
        if labels:
            self.focus(self.TAB_MARKED)
        return labels

    def pending_count(self, timeout: float = 10_000) -> int | None:
        """The number the Pending tab advertises, parsed out of 'Pending (0)'.

        Waits for the label to actually carry a number. The count is rendered into the tab
        after the screen fetches, so a read on arrival sees a bare "Pending" -- and
        reporting that as a count had the Pending tab advertising 0 against a Dashboard
        saying 16.

        Returns None when no number ever appears, which is what lets a caller tell "the tab
        does not say" from "the tab says none".
        """
        def numbered():
            for label in self.tab_labels():
                if label.startswith("Pending"):
                    match = _COUNT.search(label)
                    return int(match.group(1)) if match else None
            return None

        found = self.wait_for(lambda: (lambda n: n if n is not None else None)(numbered()),
                              timeout=timeout, poll=250)
        return found if found is not None else numbered()

    def statuses(self) -> list[str]:
        return [(r.get("Status") or "").strip() for r in self.rows()]

    def transaction_ids(self) -> list[str]:
        return [(r.get("Transaction ID") or "").strip() for r in self.rows()]

    # ------------------------------------------------------------------ act

    #: How many approvals the grid shows before it pages. Read from the component, which
    #: initialises rowsPerPage to 10. Worth stating here rather than discovering it as a
    #: mystery: a tab advertising 13 while rendering 10 rows is this number at work, not
    #: a screen losing records, and reading it as a defect cost this suite a false finding.
    ROWS_PER_PAGE = 10

    #: The rows-per-page control, marked so the selection that follows acts on the element
    #: this read described rather than on a second guess at which select it was.
    _PAGE_SIZE = r"""
    () => {
      const t = s => (s || '').replace(/\s+/g, ' ').trim();
      const numeric = s => {
        const opts = Array.from(s.options).map(o => t(o.text));
        return opts.length > 1 && opts.every(o => /^\d+$/.test(o));
      };
      const box = document.querySelector('select[name="rowsPerPage"]')
                  || Array.from(document.querySelectorAll('select')).find(numeric);
      if (!box) return null;
      box.setAttribute('data-p10-page-size', '1');
      const chosen = box.options[box.selectedIndex];
      return {
        options: Array.from(box.options).map(o => t(o.text)).filter(o => /^\d+$/.test(o)),
        // The TEXT of the chosen option, never box.value. These options are bound with
        // [ngValue], so Angular writes values of the form 0: 10, and comparing one of
        // those against 50 never matches -- which makes a page size that has been set
        // look as though it never was.
        selected: chosen ? t(chosen.text) : '',
      };
    }
    """

    def show_all_rows(self) -> bool:
        """Widen the grid to its largest page size, and say whether it is now at its widest.

        Preferred over paging because it is one action rather than a loop, and because the
        component exposes changeRowsPerPage for exactly this. Playwright's select_option
        fires the change event Angular listens for, so the JavaScript that used to set the
        value and dispatch that event by hand has gone.
        """
        # Polled, not sampled once. The pager renders after the grid's first fetch, so a
        # single read taken straight after wait_ready finds no control, falls back to
        # paging, finds no pager either, and concludes that the tab advertises more
        # approvals than exist. That is what it reported in a pipeline, where there is no
        # pacing to hide the gap; at a desk the 250ms between actions always covered it.
        def page_size_control():
            found = self.page.evaluate(self._PAGE_SIZE) or {}
            return found if found.get("options") else None

        found = self.wait_for(page_size_control, timeout=10_000)
        if not found or not found["options"]:
            return False
        biggest = max(found["options"], key=int)
        if found["selected"] == biggest:
            return True
        self.narrate(f"Showing up to {biggest} approvals on one page")
        control = self.page.locator("select[data-p10-page-size]").first
        self.focus(control)
        # Changing the page size fetches, the same way choosing a tab does, so the wait is
        # armed around the action rather than taken afterwards. settle() cannot stand in for
        # it: it reports the state the page is in when it is called, and at that moment the
        # request has not started -- so it returns having waited for nothing, and a read
        # taken next sees the old ten rows.
        try:
            with self.page.expect_response(self._is_grid_fetch, timeout=20_000):
                control.select_option(label=biggest)
        except PlaywrightTimeout:
            self.narrate(f"Widening to {biggest} did not fetch within 20s, which is not how "
                         "this screen behaved when it was measured. The caller's settling "
                         "wait still has to agree before anything is read.")
        self.settle()
        return True

    def rows_on_every_page(self, limit: int = 20) -> list[dict]:
        """Every approval, not just the first screenful.

        Widens the page size when the grid offers one, and pages by hand when it does not.
        ``limit`` is a bound rather than an expectation: it stops a paginator that never
        advances from looping for ever.
        """
        if self.show_all_rows():
            # Widening re-renders the grid, so the first read after it returns a prefix.
            # Compared BY CONTENT, not by count: comparing counts is what produced
            # "the Pending tab advertises 13 but only 10 can be reached", because ten rows
            # read twice across a 250ms poll look exactly like a settled answer while the
            # fetch is still in flight.
            self.settle()
            return self.wait_for_stable(self.rows, timeout=15_000, by=str)

        seen: list[dict] = []
        keys: set = set()
        for _ in range(limit):
            for row in self.rows():
                key = tuple(sorted(row.items()))
                if key not in keys:
                    keys.add(key)
                    seen.append(row)
            if not self.go_to_next_page():
                break
        return seen

    #: Whatever this pager offers as "the next page", marked ready to click. Returns a human
    #: phrase naming what it found, or null when there is nowhere left to go.
    _NEXT_PAGE = r"""
    () => {
      const t = s => (s || '').replace(/\s+/g, ' ').trim();
      const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
      const item = e => e.closest('li') || e;
      const dead = e => e.disabled === true
        || e.getAttribute('aria-disabled') === 'true'
        || /disabled/.test((item(e).className || '').toString())
        || getComputedStyle(e).pointerEvents === 'none';
      document.querySelectorAll('[data-p10-next]').forEach(e => e.removeAttribute('data-p10-next'));
      const links = Array.from(document.querySelectorAll('.pagination .page-link')).filter(vis);
      if (!links.length) return null;
      const arrow = links.find(e => /^(next|>|›|»)$/i.test(t(e.innerText))
                                    || /next/i.test(e.getAttribute('aria-label') || ''));
      if (arrow) {
        if (dead(arrow)) return null;
        arrow.setAttribute('data-p10-next', '1');
        return 'the next-page control';
      }
      // Numbers only, which is what this screen actually draws: directionLinks is false, so
      // the page after the active one is the only "next" on offer.
      const active = links.findIndex(e => /active/.test((item(e).className || '').toString()));
      const following = active < 0 ? null : links[active + 1];
      if (!following || dead(following) || !/^\d+$/.test(t(following.innerText))) return null;
      following.setAttribute('data-p10-next', '1');
      return 'page ' + t(following.innerText);
    }
    """

    def go_to_next_page(self) -> bool:
        """Advance one page, and say whether it moved.

        Returns False when there is no next page or the control is disabled, which is how
        the caller knows to stop rather than by counting.

        On this screen it can only ever return False, and that is a statement about the
        product rather than about this method. ``collectionSize`` is bound to
        ``filteredApprovals.length``, which is the rows of the page already loaded, so
        ngb-pagination is always told the whole collection is one page long and draws a
        single link numbered 1. There is no second page to click; with directionLinks and
        boundaryLinks off there is no arrow either, and maxSize 5 never comes into it.

        The method is kept whole because it is right for a screen whose pager is wired to a
        real total. Here it means widening rowsPerPage is the only thing that can prove an
        approval is reachable, which is why :meth:`rows_on_every_page` tries that first.
        """
        target = self.page.evaluate(self._NEXT_PAGE)
        if not target:
            return False
        self.narrate(f"Moving on to {target}")
        self.click("[data-p10-next]")
        self.settle()
        return True

    def _tab(self, name: str) -> Locator | None:
        """The tab button for this status, whatever count it is advertising.

        Matched on caption rather than on position, because only Pending carries a count:
        one tab reads "Pending (13)" while the other three read a bare word.
        """
        for button in self.page.locator(self.TAB_BUTTONS).filter(visible=True).all():
            caption = (button.inner_text() or "").strip()
            if caption == name or caption.startswith(f"{name} ("):
                return button
        return None

    #: The call the grid makes when a status tab is chosen. Each tab is served, not
    #: filtered in the browser -- measured on the wire, because the opposite was assumed
    #: once and cost two false findings.
    GRID_FETCH = "waiting-approval"

    @staticmethod
    def _is_grid_fetch(response) -> bool:
        """Whether this response is the grid's own page of rows.

        Choosing between two calls, not just recognising one. Selecting a tab fires the
        grid's request AND a ``size=1`` probe that exists only to number the "Pending (13)"
        badge, and they answer in either order -- on the Approved tab the probe came back at
        +140ms and the grid at +194ms. Waiting for whichever arrived first would return
        before the rows had been served at all.
        """
        url = response.url
        if ManageApprovalsPage.GRID_FETCH not in url:
            return False
        return parse_qs(urlparse(url).query).get("size", [""])[0] != "1"

    def open_tab(self, name: str) -> "ManageApprovalsPage":
        """Switch tabs, and wait for the grid to actually be the new tab's grid.

        The wait is armed before the click because the answer arrives over the wire:
        choosing a tab issues ``GET .../refund/waiting-approval?page=0&size=10&status=...``
        and the rows are painted once it returns. settle() cannot stand in for it --
        wait_for_load_state("networkidle") reports the state the page is in at the moment it
        is called, and at that moment the request has not started, so it waits for nothing
        and returns with the previous tab's rows still on screen.

        Every tab fetches, including a re-click of the tab already open, so this cannot hang
        on a no-op. Measured on each of them.

        Then the rows are allowed to settle, compared BY CONTENT. Comparing by length is
        what made the first attempt at this useless: both tabs show ten rows, so the count
        never changed, and "the Pending tab is showing Approved records" went out as a
        finding about the product twice.
        """
        if name not in TABS:
            raise ValueError(f"Unknown tab {name!r}. Known: {', '.join(TABS)}")
        self.narrate(f"Opening the {name} tab")
        target = self._tab(name)
        if target is None:
            raise AssertionError(f"Tab {name!r} not found. Visible tabs: {self.tab_labels()}")

        try:
            with self.page.expect_response(self._is_grid_fetch, timeout=20_000):
                self.click(target)
        except PlaywrightTimeout:
            # Not fatal on its own: the stability wait below still has to agree before
            # anything is read. But it means the screen behaved differently from every
            # measurement taken of it, and a reader of this run should know.
            self.narrate(f"The {name} tab did not fetch within 20s, which is not how this "
                         "screen behaved when it was measured. Falling back to watching "
                         "the rows settle.")

        # Stability, never a guess at what the new tab should contain: this method does not
        # know, and a wait for the expected answer would leave the test unable to report the
        # wrong one -- which is the whole subject of TC_005.
        self.wait_for_stable(self.rows, timeout=15_000, by=str)
        return self
