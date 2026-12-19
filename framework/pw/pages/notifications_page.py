"""The Notifications grid.

From the master plan's recorded inventory, §1.4::

    Notifications (#/notifications) -- 5 columns + select:
      Date | Time | Type | Alert | Status

An AG Grid, like Transactions and Settlements, so it is read through the proven AgGrid
component rather than through selectors invented here.

WRITTEN WITHOUT SEEING THE SCREEN. The portal was down (a Redis fault) when this was built,
so the column names come from the plan's recorded reading and everything else is read
generically -- the grid component, the page text, the controls as the browser reports them.
Nothing here guesses a class name.

That distinction is the whole point. Guessed selectors do not fail; they match nothing and
report it as the product being empty, which is how five false findings landed in TC_040 last
week. Every reader below either uses a proven component or asks the DOM a question whose
answer does not depend on a class the author never saw.
"""
from __future__ import annotations

import re

from framework.pw.base_page import BasePage
from framework.pw.components.ag_grid import AgGrid

#: The columns the plan records. Checked as a subset by the tests, never asserted as the
#: whole list -- adding a column is the product's business.
COLUMNS = ["Date", "Time", "Type", "Alert", "Status"]

#: The state the plan records for a notification nobody has opened yet.
UNREAD = "NEW"


class NotificationsPage(BasePage):
    """What the merchant has been told, and when."""

    route = "/notifications"
    name = "Notifications"

    #: The grid itself is the AgGrid component's business. This is only for "did the
    #: screen arrive at all", and matches the two shapes a grid screen can take.
    ROOT = "div.ag-root, div.main-panel"

    def __init__(self, page) -> None:
        super().__init__(page)
        self.grid = AgGrid(page, screen="Notifications")

    def wait_ready(self) -> "NotificationsPage":
        self.goto(self.route)
        self.grid.wait_ready()
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.ROOT, timeout=10_000)

    # ------------------------------------------------------------------ reading

    def columns(self) -> list[str]:
        return self.grid.columns()

    def missing_columns(self) -> list[str]:
        """Which of the recorded columns are not on screen."""
        present = [c.lower() for c in self.columns()]
        return [c for c in COLUMNS if c.lower() not in present]

    def notifications(self, limit: int | None = None) -> list[dict]:
        """Every rendered notification, keyed by column heading."""
        return self.grid.rows(limit=limit)

    def is_empty(self) -> bool:
        return self.grid.is_empty()

    def statuses(self) -> list[str]:
        return [v.strip() for v in self.grid.column_values("Status") if v.strip()]

    def unread_count(self) -> int:
        return sum(1 for s in self.statuses() if s.upper() == UNREAD)

    def dates(self) -> list[str]:
        return [v.strip() for v in self.grid.column_values("Date") if v.strip()]

    # ------------------------------------------------------------------ the controls

    def filter_controls(self) -> list[str]:
        """What the screen offers to narrow the list, as the browser reports it.

        Read from the DOM rather than from named selectors, because this was written
        without seeing the screen. A caller gets the labels and decides; it cannot be
        fooled by a class name that was never there.
        """
        return [t for t in self.page.evaluate(
            r"""() => [...document.querySelectorAll(
                 'button, select, input, [role=button], [class*=filter]')]
                 .filter(e => { const b = e.getBoundingClientRect();
                                return b.width > 0 && b.height > 0; })
                 .map(e => (e.innerText || e.placeholder
                            || e.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim())
                 .filter(t => t && t.length < 40)
                 .filter((s, i, a) => a.indexOf(s) === i)""") or [] if t]

    def can_filter_by_date(self) -> bool:
        return any(re.search(r"date|calendar|from|to", c, re.I)
                   for c in self.filter_controls())
