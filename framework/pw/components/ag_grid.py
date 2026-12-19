"""AG Grid driver -- the most important component in this framework.

The problem
-----------
Transactions, Settlements and Notifications all render through AG Grid, which is
*virtualised*. However many rows the dataset holds, only about 18-20 row elements exist
in the DOM at any moment. As you scroll, AG Grid recycles those same elements and rewrites
their contents.

    logical dataset (e.g. 5,000 rows)      what the DOM actually contains
    +-----------------------------+
    | row 0                       |
    | row 1                       |        +---------------------+
    | ...                         |        | .ag-row [row-index] |  <- ~20 nodes,
    | row 340  <-- viewport top   | =====> | .ag-row [row-index] |     recycled and
    | row 341                     |        | .ag-row [row-index] |     rewritten on
    | ...      <-- viewport end   |        | ...                 |     every scroll
    | row 360                     |        +---------------------+
    | ...                         |
    | row 4999                    |
    +-----------------------------+

Two consequences survive the move from Selenium, and one dies with it:

1. ``locator('.ag-row')`` resolves to a *window*, never the whole dataset.
2. DOM order does not match visual order, because nodes are reused out of sequence. The
   ``row-index`` attribute is the only reliable ordering. The ``ag-*`` ids are not an
   alternative: they regenerate on every render, so a locator built from one is stale
   before it is used.
3. Stale references are gone. A Playwright locator is a query resolved at the moment it is
   used, so keeping one across a scroll is safe even though the node behind it is a
   different node afterwards. That is the one thing this file loses from the Selenium
   component, and losing it deletes half of the original's caution.

The approach
------------
Prefer the grid's own JavaScript API, which knows about every row whether or not it is
rendered. Fall back to scrolling the viewport and merging what each position renders when
the API cannot be reached. Either way, callers get plain Python dicts -- values, not
element references, so nothing can go stale on them.
"""
from __future__ import annotations

import html
from typing import Any

from playwright.sync_api import Locator, TimeoutError as PlaywrightTimeout

from framework.pw.base_page import BasePage

#: Reads every row via the grid API when available. Returns null if we cannot reach it,
#: which tells the caller to use the DOM fallback instead.
_API_READ = r"""
() => {
  const wrapper = document.querySelector('.ag-root-wrapper');
  if (!wrapper) return null;
  // AG Grid stashes its context on the DOM node under a few different keys by version.
  const ctx = wrapper.__agComponent || wrapper.__agGridContext || null;
  let api = null;
  if (ctx) api = ctx.gridApi || ctx.api || (ctx.beans && ctx.beans.gridApi) || null;
  if (!api && window.agGrid && window.agGrid.getInstance) {
    try { api = window.agGrid.getInstance(wrapper); } catch (e) { api = null; }
  }
  if (!api || typeof api.forEachNodeAfterFilterAndSort !== 'function') return null;
  const cols = (api.getColumnDefs ? api.getColumnDefs() : [])
    .map(c => c.field || c.colId || c.headerName);
  const rows = [];
  api.forEachNodeAfterFilterAndSort(node => { if (node && node.data) rows.push(node.data); });
  return {source: 'api', columns: cols, rows: rows};
}
"""

#: Reads whatever rows are currently rendered, keyed by row-index so successive scroll
#: positions can be merged without duplicating or losing rows.
_DOM_READ = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const out = {};
  document.querySelectorAll('.ag-row').forEach(rowEl => {
    const idx = rowEl.getAttribute('row-index');
    if (idx === null) return;
    const row = out[idx] || (out[idx] = {});
    rowEl.querySelectorAll('.ag-cell').forEach(cell => {
      const col = cell.getAttribute('col-id');
      if (col) row[col] = t(cell.innerText);
    });
  });
  return out;
}
"""

#: Walks the grid down by most of a screen, and says whether it actually moved. AG Grid
#: scrolls its own viewport rather than the window, so this cannot be a page scroll.
_SCROLL_STEP = r"""
() => {
  const view = document.querySelector('.ag-body-viewport');
  if (!view) return null;
  const before = view.scrollTop;
  view.scrollTop = before + view.clientHeight * 0.85;
  return {moved: view.scrollTop !== before, top: view.scrollTop};
}
"""

_SCROLL_TOP = r"""
() => {
  const view = document.querySelector('.ag-body-viewport');
  if (view) view.scrollTop = 0;
  return !!view;
}
"""

#: Whether the grid has drawn any row below the ones already collected.
_ROWS_PAST = r"""
(known) => {
  let highest = -1;
  document.querySelectorAll('.ag-row').forEach(row => {
    const index = parseInt(row.getAttribute('row-index'), 10);
    if (!Number.isNaN(index) && index > highest) highest = index;
  });
  return highest > known;
}
"""

_TOP_ROW_RENDERED = r"""
() => !!document.querySelector('.ag-row[row-index="0"]')
"""

_RENDERED_INDEXES = r"""
() => Array.from(document.querySelectorAll('.ag-row'))
  .map(row => parseInt(row.getAttribute('row-index'), 10))
  .filter(index => !Number.isNaN(index))
"""


class AgGrid(BasePage):
    """Wraps a single AG Grid instance on the current page."""

    ROOT = ".ag-root-wrapper"
    HEADER_CELL = ".ag-header-cell[col-id]"
    ROW = ".ag-row"
    VIEWPORT = ".ag-body-viewport"
    #: AG Grid's own empty-state element, AND the portal's replacement for it.
    #:
    #: OpenWallet overrides the no-rows template, so a grid with no matches renders
    #: <div class="txn-no-rows-overlay"><span class="txn-no-rows-text">No transactions
    #: found</span></div> and never ``.ag-overlay-no-rows-center``. Looking only for the
    #: stock class made is_empty() answer False on a grid that was plainly showing its
    #: empty state, and TC_054 reported that a merchant "cannot tell a payment that does
    #: not exist from a screen that failed to load" -- about a screen that says exactly
    #: that, in the middle of the grid.
    #:
    #: Matched on "no-rows" rather than on the two class names, so renaming the overlay
    #: does not bring this back. .ag-overlay-panel is deliberately NOT here: it carries the
    #: loading spinner too, and an empty grid mid-load would then read as "no results".
    NO_ROWS = ".ag-overlay-no-rows-center, [class*='no-rows']"
    PAGING_PANEL = ".ag-paging-panel"

    def __init__(self, page, *, screen: str = "grid") -> None:
        super().__init__(page)
        # Named after the screen a reader is looking at, not after the widget. A timeout
        # saying "never appeared on the AgGrid screen" sends a person hunting for a screen
        # called AgGrid; "on the Transactions screen" tells them where to look.
        self.name = screen

    # ------------------------------------------------------------- lifecycle

    def wait_ready(self, timeout: float = 40_000) -> "AgGrid":
        """Wait until the grid exists and has either rows or an explicit empty state.

        Both outcomes are asked for in one wait, which is safe here for a reason worth
        stating: AG Grid renders the no-rows overlay only while it is showing it, so the
        two alternatives are never present at the same time and ``.first`` cannot settle
        on a hidden one. An empty grid is not this component's failure -- it is an answer,
        and :meth:`is_empty` is how a caller reads it.
        """
        self.wait_visible(self.ROOT, timeout=timeout, what="the grid itself")
        self.wait_visible(
            f"{self.ROW}, {self.NO_ROWS}", timeout=timeout,
            what="a row in the grid, or the grid's own 'no rows' message")
        return self.settle()

    def is_empty(self) -> bool:
        return (self.is_visible(self.NO_ROWS, timeout=2_000)
                and not self.exists(self.ROW, timeout=500))

    # ---------------------------------------------------------------- schema

    @staticmethod
    def _clean(col_id: str) -> str:
        """Normalise a col-id.

        AG Grid stores the header label as the col-id, HTML-escaped -- the Date column is
        literally ``col-id="Date &amp; Time"``. Callers should be able to ask for
        "Date & Time" and have it work, so we unescape on the way out.
        """
        return html.unescape(col_id or "").strip()

    def columns(self) -> list[str]:
        """Visible column names, left to right, excluding the checkbox column."""
        self.focus(self.ROOT)
        names = [self._clean(cell.get_attribute("col-id") or "")
                 for cell in self.locator(self.HEADER_CELL).all()]
        return [n for n in names if n and n.lower() != "select"]

    def has_column(self, name: str) -> bool:
        return name.strip().lower() in {c.lower() for c in self.columns()}

    # ------------------------------------------------------------------ read

    def rows(self, limit: int | None = None, max_scrolls: int = 60) -> list[dict[str, Any]]:
        """Every row as a dict of ``{column name: cell text}``.

        Reading the grid also makes it the step's subject. Verification steps read without
        clicking anything, so without this they would produce a screenshot of wherever the
        page happened to be rather than of the data being checked.

        Tries the grid API first (complete and instant). Falls back to scrolling the
        viewport and merging what each position renders.
        """
        self.focus(self.ROOT)
        try:
            result = self.page.evaluate(_API_READ)
        except Exception:
            # A build that keeps the grid context somewhere this script does not look is
            # not a failure: the DOM fallback answers the same question from what is
            # rendered, more slowly and no less truthfully.
            result = None

        if result and result.get("rows"):
            rows = [
                {self._clean(k): ("" if v is None else str(v)) for k, v in row.items()}
                for row in result["rows"]
            ]
            return rows[:limit] if limit else rows

        return self._rows_by_scrolling(limit=limit, max_scrolls=max_scrolls)

    def _rows_by_scrolling(self, limit: int | None, max_scrolls: int) -> list[dict[str, Any]]:
        collected: dict[int, dict[str, str]] = {}

        def harvest() -> None:
            chunk = self.page.evaluate(_DOM_READ) or {}
            for index, cells in chunk.items():
                try:
                    key = int(index)
                except (TypeError, ValueError):
                    continue
                cleaned = {self._clean(c): v for c, v in cells.items()
                           if self._clean(c).lower() != "select"}
                if cleaned:
                    collected.setdefault(key, {}).update(cleaned)

        harvest()
        if not collected:
            return []

        highest = max(collected)
        for _ in range(max_scrolls):
            if limit and len(collected) >= limit:
                break
            if not self.scroll_down():
                break
            self._wait_for_rows_past(highest)
            harvest()
            if max(collected) == highest:      # nothing new rendered: this is the bottom
                break
            highest = max(collected)
        self.scroll_to_top()

        ordered = [collected[k] for k in sorted(collected)]
        return ordered[:limit] if limit else ordered

    def row_count(self) -> int:
        return len(self.rows())

    def column_values(self, column: str) -> list[str]:
        key = column.strip().lower()
        values = []
        for row in self.rows():
            for name, value in row.items():
                if name.strip().lower() == key:
                    values.append(value)
                    break
        return values

    def find_row(self, column: str, value: str) -> dict[str, Any] | None:
        """First row whose ``column`` equals ``value`` (case-insensitive, trimmed)."""
        key, wanted = column.strip().lower(), value.strip().lower()
        for row in self.rows():
            for name, cell in row.items():
                if name.strip().lower() == key and (cell or "").strip().lower() == wanted:
                    return row
        return None

    # ------------------------------------------------------------- scrolling

    def scroll_down(self) -> bool:
        """Walk the grid down by most of a screen. False once it is at the bottom.

        False also covers a grid with no viewport at all, which is what a screen showing
        the empty-state overlay looks like. Either way there is nothing further to render,
        which is what the caller is really asking.
        """
        return bool((self.page.evaluate(_SCROLL_STEP) or {}).get("moved"))

    def scroll_to_top(self) -> "AgGrid":
        """Return the grid to row zero, and wait for row zero to be drawn.

        The wait is the app-specific half: scrollTop changes the instant it is set, while
        the rows AG Grid recycles into place do not. The Selenium version slept 200ms here
        and hoped, which is both slower than needed and occasionally not long enough.
        """
        if not self.page.evaluate(_SCROLL_TOP):
            # No viewport at all, which is what a grid showing the empty-state overlay
            # looks like. No row zero is coming, so waiting three seconds for one only
            # delays the answer the caller is really waiting for.
            return self
        try:
            self.page.wait_for_function(_TOP_ROW_RENDERED, timeout=3_000)
        except PlaywrightTimeout:
            pass
        return self

    def _wait_for_rows_past(self, highest: int) -> None:
        """Wait for the grid to draw a row below the ones already collected.

        A timeout is how the bottom of the dataset announces itself, so it is not raised:
        the caller sees from the row indexes it holds that nothing new arrived.
        """
        try:
            self.page.wait_for_function(_ROWS_PAST, arg=highest, timeout=3_000)
        except PlaywrightTimeout:
            pass

    # ----------------------------------------------------------- row handles

    def rendered_row_indexes(self) -> list[int]:
        """The row-index of every row currently in the DOM, in visual order."""
        return sorted(self.page.evaluate(_RENDERED_INDEXES) or [])

    def visible_row_elements(self) -> list[Locator]:
        """Rendered rows, ordered by row-index.

        Addressed by row-index rather than collected as handles, so each one is a query
        that resolves when it is used. That is why the Selenium warning against holding
        these across a scroll is not repeated here: there is nothing left to go stale.
        """
        return [self.locator(f"{self.ROW}[row-index='{index}']").first
                for index in self.rendered_row_indexes()]

    def click_row(self, index: int = 0) -> None:
        rows = self.visible_row_elements()
        if index >= len(rows):
            raise IndexError(
                f"Row {index} is not rendered (only {len(rows)} rows in the DOM)")
        self.click(rows[index])

    # ------------------------------------------------------------ pagination

    def pagination_summary(self) -> str:
        """Whatever AG Grid's own paging panel says.

        On this portal it says nothing: the panel is rendered and left empty because the
        rows-per-page control sits outside the grid. Kept for the screens that do use it.
        """
        # Framed like every other read in this file, so a step quoting the paging panel
        # produces a picture of the paging panel rather than of wherever the grid was left.
        self.focus(self.PAGING_PANEL)
        found = self.texts_of(self.PAGING_PANEL)
        return found[0].replace("\n", " ").strip() if found else ""
