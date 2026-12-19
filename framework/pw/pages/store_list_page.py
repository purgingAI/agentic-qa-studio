"""Store List (``#/store-list``), on the Playwright engine.

A plain HTML table, so reading it needs none of the virtualisation handling AG Grid does.
The interesting parts of this screen are the name filter and the row that opens a detail
panel on a double click.

Two behaviours are carried over from the Selenium page object because they are facts about
the portal rather than about the driver:

* the filter must be cleared with keystrokes, not by setting the value. Angular reactive
  forms listen to key events, and a value set without them leaves the table filtered while
  the box looks empty. Verified against UAT: clearing without keystrokes left the list
  showing 1 of 10 rows.
* a row opens on a DOUBLE click. A single click does nothing, which is the normal desktop
  convention for "open this record".
"""
from __future__ import annotations

from framework.pw.base_page import BasePage

#: What the Store List puts in the Store Manager Name column when a store has nobody.
#:
#: Not a blank. The column renders a call to action, so an unassigned store reads as the
#: words "Assign Store Manager" -- and a plain emptiness check counts that as a name. Every
#: test asking "which stores have no manager" therefore answered "none of them", which is
#: how TC_009 came to report, with complete confidence, that all fifteen stores were staffed.
#: The neighbouring email and mobile columns show "-" for the same stores, which is what a
#: blank cell looks like here when the product means one.
NOT_A_MANAGER = {"", "-", "--", "na", "n/a", "none", "not assigned", "assign store manager"}


def manager_of(row: dict) -> str:
    """The store manager named on a row, or an empty string when there is none."""
    value = (row.get("Store Manager Name") or "").strip()
    return "" if value.lower() in NOT_A_MANAGER else value


EXPECTED_COLUMNS = [
    "Store ID", "Store Name", "Store Address", "Store Manager Name",
    "Store Manager Email", "Store Manager Mobile", "Store Status",
]

#: Cell classes on each row, in render order.
CELL_CLASSES = (
    "col-store-id", "col-store-name", "col-store-address", "col-manager-name",
    "col-manager-email", "col-manager-mobile", "col-store-status",
)

_READ_TABLE = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const table = document.querySelector('table');
  if (!table) return null;
  const headers = Array.from(table.querySelectorAll('thead th, thead td')).map(e => t(e.innerText));
  const rows = Array.from(table.querySelectorAll('tbody tr')).map(tr =>
    Array.from(tr.querySelectorAll('td, th')).map(td => t(td.innerText)));
  return {headers, rows};
}
"""


class StoreListPage(BasePage):
    name = "Store List"
    route = "/store-list"

    TABLE = "table"
    FILTER_INPUT = "input[placeholder='Enter Value']"
    ADD_STORE = "button:has-text('Add New Store')"
    DETAIL_PANEL = "div.detail-panel"
    PAGE_SIZE = "select"

    #: The footer strip below the table, quoted from StoreManagementComponent's own
    #: template rather than guessed: a ``div.pager`` laid out in three columns, holding the
    #: "Showing 1 - 10 out of 20" caption on the left, the ngb-pagination links in the
    #: centre and the rows-per-page select on the right.
    PAGER_CAPTION = "div.pager div.pager-left"
    PAGER_PAGES = "div.pager div.pager-center"
    #: One page number. ngb-pagination renders the Bootstrap structure the component's own
    #: stylesheet reaches into with ``.pager-center ::ng-deep .page-link``, and it is
    #: configured with boundaryLinks, directionLinks and ellipses all off -- so every link
    #: in there is a page number rather than a chevron or a gap marker.
    PAGE_LINK = "div.pager div.pager-center .page-item .page-link"

    def wait_ready(self) -> "StoreListPage":
        """Wait until the table has drawn at least one store.

        Through wait_visible rather than a bare wait_for, so a timeout says whether the
        session died, the screen is still loading, or the list is genuinely empty. Those
        three have different owners and a raw Playwright timeout cannot tell them apart.
        """
        self.wait_visible(f"{self.TABLE} tbody tr", timeout=40_000,
                          what="a row in the Store List table")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.ADD_STORE, timeout=15_000)

    # ----------------------------------------------------------------- read

    def _table(self) -> dict:
        """Read the whole table in one round trip, and frame it for the screenshot.

        Framing on a read, not only on a click, is what makes an assertion step legible in
        the report. Before this, a step that merely checked the row count produced a picture
        of wherever the page happened to be scrolled, with a note admitting it had no
        subject. The thing the step is about IS the table, so it says so.
        """
        self.focus(self.TABLE)
        return self.page.evaluate(_READ_TABLE) or {"headers": [], "rows": []}

    def columns(self) -> list[str]:
        return [h for h in self._table()["headers"] if h]

    def rows(self) -> list[dict]:
        data = self._table()
        headers = data["headers"]
        out = []
        for cells in data["rows"]:
            if not any(cells):
                continue
            out.append({headers[i] if i < len(headers) else f"col{i}": v
                        for i, v in enumerate(cells)})
        return out

    def row_count(self) -> int:
        return len(self.rows())

    def missing_columns(self) -> list[str]:
        present = {c.lower() for c in self.columns()}
        return [c for c in EXPECTED_COLUMNS if c.lower() not in present]

    def store_names(self) -> list[str]:
        return [r.get("Store Name", "") for r in self.rows()]

    def find_store(self, name: str) -> dict | None:
        for row in self.rows():
            if (row.get("Store Name") or "").strip() == name:
                return row
        return None

    def unassigned_stores(self) -> list[dict]:
        """Active stores with no manager -- the ones an assignment test can safely use."""
        return [r for r in self.rows()
                if (r.get("Store Status") or "").strip().lower() == "active"
                and not manager_of(r)]

    def assigned_managers(self) -> list[dict]:
        """Who is running the stores that do have somebody, one entry per store.

        The complement of unassigned_stores, and it exists to be quoted rather than
        asserted on. A test claiming "the portal cannot find any store manager" is far more
        convincing when it can name the managers this very screen is already displaying, so
        TC_010 gathers this before it opens the assign popup.

        Goes through manager_of, so the "Assign Store Manager" call to action in an empty
        manager column is not mistaken for somebody called that.
        """
        out = []
        for row in self.rows():
            name = manager_of(row)
            if not name:
                continue
            out.append({
                "store_id": (row.get("Store ID") or "").strip(),
                "store_name": (row.get("Store Name") or "").strip(),
                "name": name,
                "email": (row.get("Store Manager Email") or "").strip(),
                "mobile": (row.get("Store Manager Mobile") or "").strip(),
                "status": (row.get("Store Status") or "").strip(),
            })
        return out

    # ------------------------------------------------------------------ act

    def filter_by_name(self, value: str) -> "StoreListPage":
        self.narrate(f"Filtering stores by name: {value}")
        self.type_text(self.FILTER_INPUT, value)
        return self.settle()

    def clear_filter(self) -> "StoreListPage":
        """Empty the filter the way a person does.

        ``fill('')`` would set the value without firing the key events Angular listens to,
        so the reactive form would never learn the field changed and the table would stay
        filtered. Pressing Backspace produces real key events.
        """
        field = self.first_visible(self.FILTER_INPUT)
        current = field.input_value() or ""
        field.click()
        for _ in range(len(current) + 2):
            field.press("Backspace")
        return self.settle()

    def filter_value(self) -> str:
        field = self.first_visible(self.FILTER_INPUT)
        self.focus(field)
        return field.input_value() or ""

    def open_add_store(self) -> "StoreListPage":
        self.narrate("Opening the Add New Store form")
        self.click(self.ADD_STORE)
        return self.settle()

    # ------------------------------------------------------- detail panel

    @staticmethod
    def _quoted(value: str) -> str:
        """A value safe to drop inside a Playwright text selector.

        Store ids look like ST-000001 so this is cheap insurance today, but the same helper
        is about to be used for store NAMES, and the names this suite creates are typed by
        people.
        """
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")
        return "'" + escaped + "'"

    def row_for(self, store_id: str):
        """The table row carrying this store id."""
        return self.page.locator(
            f"tr:has(td:text-is({self._quoted(store_id)}))").first

    def row_aria_label(self, store_id: str) -> str:
        return self.row_for(store_id).get_attribute("aria-label") or ""

    def row_tabindex(self, store_id: str) -> str:
        return self.row_for(store_id).get_attribute("tabindex") or ""

    def _row_target(self, store_id: str, target: str = "row"):
        if target == "row":
            return self.row_for(store_id)
        return self.page.locator(
            f"tr:has(td:text-is({self._quoted(store_id)})) td.{target}").first

    def open_details(self, store_id: str, method: str = "double_click") -> "StoreListPage":
        """Open a store's detail panel, and wait for the panel itself.

        Waiting for the outcome rather than for the page to go quiet: opening the panel
        involves no network request at all, so "the network is idle" says nothing about
        whether the panel has drawn.
        """
        self.narrate(f"Opening details for {store_id}")
        row = self.row_for(store_id)
        if method == "enter":
            row.click()
            row.press("Enter")
        else:
            row.dblclick()
        # Through wait_visible, so a row that opens nothing is told apart from a session
        # that died on the way. A bare wait here would also shadow the panel's own
        # wait_open, which every caller reaches a line later.
        self.wait_visible(self.DETAIL_PANEL, timeout=15_000,
                          what=f"the detail panel for {store_id}")
        # The panel, not the row, is what this step produced. The row handle is also stale
        # by now if opening the panel re-rendered the table.
        self.focus(self.DETAIL_PANEL)
        return self

    def try_open_details(self, store_id: str, target: str = "row",
                         method: str = "double_click") -> bool:
        """Try to open the panel and report whether it worked, without raising.

        Returns a boolean so a test can assert on the outcome and say precisely what
        happened, rather than dying with a timeout that explains nothing.
        """
        element = self._row_target(store_id, target)
        try:
            if method == "enter":
                element.click()
                element.press("Enter")
            elif method == "click":
                element.click()
            else:
                element.dblclick()
        except Exception:
            return False
        return self.is_visible(self.DETAIL_PANEL, timeout=6_000)

    def panel_is_open(self) -> bool:
        return self.is_visible(self.DETAIL_PANEL, timeout=2_000)

    # ------------------------------------------------------------- footer

    def pagination_summary(self) -> str:
        """The "Showing 1 - 10 out of 20" caption, or "" if the footer is not there.

        Returns a string rather than raising, because "there is no footer" is a finding a
        test wants to report in its own words. TC_014 fails with a sentence about the
        caption being absent, which is more use to a reader than a timeout.

        Read from the caption's own container. The numbers sit in two ``span.high-light``
        children with the words between them, so a leaf-element read finds "Showing" and
        the total but never the range -- which is how the Selenium page object came to read
        the whole body text and regex it back out.
        """
        if not self.is_visible(self.PAGER_CAPTION, timeout=5_000):
            return ""
        self.focus(self.PAGER_CAPTION)
        return " ".join(self.text_of(self.PAGER_CAPTION).split())

    def page_numbers(self) -> list[str]:
        """The page links the paginator offers, e.g. ``['1', '2']``.

        Empty when the paginator is genuinely absent, which on a single page of results it
        is. Kept as strings, the way the screen renders them, so a failure message quotes
        what a reader would see.
        """
        if not self.is_visible(self.PAGE_LINK, timeout=5_000):
            return []
        self.focus(self.PAGER_PAGES)
        return [text for text in self.texts_of(self.PAGE_LINK) if text.isdigit()]

    # ---------------------------------------------------------- page size

    #: The page-size control, found by what it contains rather than by being the first
    #: ``select`` on the screen. There is more than one select on this page, and "the first
    #: one" is a guess that happens to be right today.
    _PAGE_SIZE_SELECT = r"""
    () => {
      const selects = Array.from(document.querySelectorAll('select'));
      const numeric = selects.filter(s => {
        const opts = Array.from(s.options).map(o => (o.text || '').trim());
        return opts.length > 1 && opts.every(o => /^\d+$/.test(o));
      });
      if (!numeric.length) return null;
      const chosen = numeric[0];
      chosen.setAttribute('data-p10-page-size', '1');
      return Array.from(chosen.options).map(o => (o.text || '').trim());
    }
    """

    def page_size_options(self) -> list[str]:
        """The row counts the page-size control offers, or an empty list if it has none.

        Marks the control it found with an attribute so the click that follows acts on the
        same element this read described. Finding it twice by the same loose rule would be
        two guesses rather than one.
        """
        return self.page.evaluate(self._PAGE_SIZE_SELECT) or []

    def show_all_rows(self) -> "StoreListPage":
        """Widen the page size to its largest option.

        Worth doing before drawing any conclusion about which stores exist. A read of the
        default page answers a different question from the one most tests are asking: TC_009
        concluded that no Active store lacked a manager, when what it had actually
        established was that none of the first ten did.

        The control sits below the table, off screen on this portal's short viewport.
        Playwright scrolls to it as part of acting on it, which the Selenium engine had to
        be told to do explicitly after the omission broke a test.
        """
        options = [o for o in self.page_size_options() if o.isdigit()]
        if not options:
            return self
        largest = max(options, key=int)
        self.narrate(f"Showing up to {largest} stores on one page")
        self.page.locator("select[data-p10-page-size]").first.select_option(label=largest)
        return self.settle().settle()
