"""Plain HTML ``<table>`` reader, for the Playwright engine.

Manage Approvals renders an ordinary table rather than AG Grid, so it needs none of the
virtualisation handling :mod:`ag_grid` carries: every row really is in the DOM, and one trip
into the page brings the whole thing back as values rather than as element references.

One deliberate change from the Selenium component this replaces. That one addressed its
table by INDEX among every table on the page, and "the table is the first one" is the same
kind of guess the page-size control taught this project not to make -- right until something
renders a second table above it. This takes a selector, so a screen that knows its table's
class can say so, and the default stays the plain ``table`` the old component assumed.
"""
from __future__ import annotations

from typing import Any

from framework.pw.base_page import BasePage

_READ = r"""
(selector) => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
  const tables = Array.from(document.querySelectorAll(selector));
  // The portal renders hidden duplicates of several blocks, and reading one of those
  // reports an empty screen for a screen full of data.
  const table = tables.find(vis) || tables[0];
  if (!table) return null;
  const headers = Array.from(table.querySelectorAll('thead th, thead td')).map(e => t(e.innerText));
  const rows = Array.from(table.querySelectorAll('tbody tr')).map(tr =>
    Array.from(tr.querySelectorAll('td, th')).map(td => t(td.innerText))
  );
  return {headers: headers, rows: rows};
}
"""


class HtmlTable(BasePage):
    def __init__(self, page, selector: str = "table", *, screen: str = "table") -> None:
        super().__init__(page)
        self.selector = selector
        # Named after the screen a reader is looking at rather than after the widget. A
        # timeout saying "never appeared on the HtmlTable screen" sends a person hunting
        # for a screen called HtmlTable; "on the Manage Approvals screen" tells them
        # where to go and look.
        self.name = screen

    @property
    def body_rows(self) -> str:
        return f"{self.selector} tbody tr"

    def wait_ready(self, timeout: float = 30_000) -> "HtmlTable":
        self.wait_visible(self.body_rows, timeout=timeout, what="a row in the table")
        return self.settle()

    # ----------------------------------------------------------------- read

    def _read(self) -> dict:
        """Read the whole table in one round trip, and frame it for the screenshot.

        Framing on a read, not only on a click, is what makes an assertion step legible:
        the thing a row-count step is about IS the table, so it says so rather than
        producing a picture of wherever the page happened to be scrolled.
        """
        self.focus(self.selector)
        return self.page.evaluate(_READ, self.selector) or {"headers": [], "rows": []}

    def columns(self) -> list[str]:
        return [h for h in self._read()["headers"] if h]

    def rows(self) -> list[dict[str, Any]]:
        data = self._read()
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

    def column_values(self, column: str) -> list[str]:
        key = column.strip().lower()
        return [
            value
            for row in self.rows()
            for name, value in row.items()
            if name.strip().lower() == key
        ]

    def find_row(self, column: str, value: str) -> dict[str, Any] | None:
        key, wanted = column.strip().lower(), value.strip().lower()
        for row in self.rows():
            for name, cell in row.items():
                if name.strip().lower() == key and (cell or "").strip().lower() == wanted:
                    return row
        return None
