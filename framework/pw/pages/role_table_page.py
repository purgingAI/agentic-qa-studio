"""The full list of users in one role -- the screen behind "View all".

User Management shows each role as a section with a handful of cards and a ``VIEW ALL (33)``
link. The link goes to ``#/role-table/<role>``, which is a different screen with a different
shape: a real table, a column filter, pagination, and a row menu that can manage, disable or
delete the user.

    Settings > User Management > Sub-Admins

    Name | Email | Mobile Number | Status | Platforms | Invitation Date | Actions

Everything here was read from the live markup rather than mirrored from another control.
That distinction has cost this suite a day already: the Sales Channel selectors were written
by copying the store dropdown, matched nothing, and produced five failures that all read as
product defects.

What the row menu offers, verbatim from the DOM::

    Manage User
    Disable User
    Delete Sub Admin        <- the label names the role

Two of those three are destructive on a shared UAT where real colleagues' accounts sit
beside ours, so nothing in this page object activates them by accident: ``row_actions()``
reads the menu and closes it, and ``choose_row_action()`` refuses any action it was not
explicitly asked for by name.
"""
from __future__ import annotations

import re

from framework.pw.base_page import BasePage


class RoleTablePage(BasePage):
    """One role's complete user list."""

    ROOT = "table.user-table"

    #: The route each role's list lives at. The slug is the role name in kebab case, which
    #: is how the portal spells it: Sub Admin -> sub-admin. Lower case because BasePage
    #: reads `route` to recognise the login page; the per-role path is built onto it.
    route = "/role-table"

    HEADER = "table.user-table thead th"
    ROW = "table.user-table tbody tr"
    EMPTY = "table.user-table tbody tr td[colspan], div.empty-state"

    NAME = "span.user-name-link"
    STATUS = "span.status-cell"
    PLATFORM_BADGE = "span.platform-badges span.platform-badge"
    DATE = "span.user-date"

    #: The row menu. An ngb dropdown with ``container="body"``, so the panel is appended to
    #: <body> rather than nested in the row -- which is why a locator scoped to the row
    #: finds the items but never sees them become visible.
    ACTIONS_TRIGGER = "table.user-table tbody tr td.actions-col button.actions-trigger"
    ACTIONS_MENU = "div.dropdown-menu.row-actions-menu.show, div.row-actions-menu.show"
    ACTION_ITEM = ("div.dropdown-menu.row-actions-menu.show button.dropdown-item, "
                   "div.row-actions-menu.show button.dropdown-item")

    #: Rows per page. The only <select> on the screen, and its options are all numbers.
    PAGE_SIZE = "select"

    FILTER_TRIGGER = "button.filter-input-container"
    FILTER_COLUMN = "button.dropdown-item"
    FILTER_INPUT = "input[placeholder='Enter Value']"

    INVITE_TRIGGER = "button.invite-user-trigger"

    #: "Showing 1 - 12 out of 33"
    SHOWING = re.compile(r"showing\s+(\d+)\s*-\s*(\d+)\s*(?:out of|of)\s*(\d+)", re.I)

    # --------------------------------------------------------------- getting there

    @staticmethod
    def slug_for(role: str) -> str:
        """``Sub Admin`` -> ``sub-admin``, which is how the route spells it."""
        return re.sub(r"[^a-z0-9]+", "-", (role or "").lower()).strip("-")

    def open_for(self, role: str) -> "RoleTablePage":
        """Go straight to one role's list."""
        self.goto(f"{self.route}/{self.slug_for(role)}")
        return self.wait_ready()

    def wait_ready(self) -> "RoleTablePage":
        self.wait_visible(self.ROOT, timeout=40_000, what="the user table")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.ROOT, timeout=15_000)

    def role_in_url(self) -> str:
        """The role slug the browser is actually on, e.g. ``sub-admin``."""
        match = re.search(r"/role-table/([a-z0-9-]+)", self.page.url or "")
        return match.group(1) if match else ""

    # breadcrumb() lives on BasePage: the trail is a portal-wide component and a user's
    # profile has one too, so a test comparing the two should not have to know which class
    # owns the reader.

    # --------------------------------------------------------------- reading

    def columns(self) -> list[str]:
        return [t.strip() for t in self.texts_of(self.HEADER) if t.strip()]

    def rows(self) -> list[dict]:
        """Every rendered row, read by column rather than by position.

        Keyed on the header text so a column inserted in the middle does not silently
        shift every field by one -- which would be invisible in a test that only checks
        that a field is non-empty.
        """
        return self.page.evaluate(
            r"""(sel) => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const table = document.querySelector(sel);
              if (!table) return [];
              const heads = [...table.querySelectorAll('thead th')].map(th => t(th.innerText));
              return [...table.querySelectorAll('tbody tr')]
                .filter(tr => !tr.querySelector('td[colspan]'))
                .map(tr => {
                  const cells = [...tr.querySelectorAll('td')];
                  const row = {};
                  heads.forEach((h, i) => { row[h] = cells[i] ? t(cells[i].innerText) : ''; });
                  // The pieces a test wants without re-parsing a cell's text.
                  const platforms = cells.map(c => [...c.querySelectorAll('span.platform-badge')])
                    .flat().map(b => t(b.innerText)).filter(Boolean);
                  row._platforms = platforms;
                  row._name = t((tr.querySelector('span.user-name-link') || {}).innerText);
                  row._status = t((tr.querySelector('span.status-cell') || {}).innerText);
                  row._has_actions = !!tr.querySelector('button.actions-trigger');
                  return row;
                });
            }""", self.ROOT) or []

    def names(self) -> list[str]:
        return [r["_name"] for r in self.rows() if r.get("_name")]

    def row_for(self, needle: str) -> dict | None:
        """The row whose name or email matches, or None.

        Matched on email first: names are not unique on this merchant -- the list shows
        two users called "Auto Tester" -- and a test that picked by name could act on a
        different person each run.
        """
        for row in self.rows():
            if needle.lower() in (row.get("Email") or "").lower():
                return row
        for row in self.rows():
            if needle.lower() in (row.get("_name") or "").lower():
                return row
        return None

    def showing(self) -> dict | None:
        """``{'first': 1, 'last': 12, 'total': 33}`` from the footer, or None.

        The total is the figure worth having: the table renders a page at a time, so
        len(rows()) answers "how many are on screen" and never "how many exist".
        """
        text = self.page.evaluate(
            "() => document.body.innerText.replace(/\\s+/g, ' ')") or ""
        match = self.SHOWING.search(text)
        if not match:
            return None
        return {"first": int(match.group(1)), "last": int(match.group(2)),
                "total": int(match.group(3))}

    def page_size_options(self) -> list[int]:
        """The rows-per-page choices, e.g. ``[12, 24, 48, 96]``."""
        return [int(v) for v in self.page.evaluate(
            """() => {
                 const sel = [...document.querySelectorAll('select')]
                   .find(s => [...s.options].every(o => /^\\d+$/.test(o.text.trim())));
                 return sel ? [...sel.options].map(o => o.text.trim()) : [];
               }""") or []]

    def set_page_size(self, size: int) -> "RoleTablePage":
        """Show N rows per page, and wait for the table to come BACK.

        Not merely to change: redrawing empties the table first, so "the count differs from
        before" is satisfied by the empty frame in between. An earlier version returned on
        that frame and reported 12 rows becoming 0, which read as "asking for more rows
        shows nothing" -- a product defect that was not happening.

        So the wait is on the footer, which is the product's own statement of what it is
        showing rather than a count of whatever elements exist at the moment of asking, and
        on the rows being populated again.
        """
        before = self.showing()
        # Already showing everything there is. Asking for a bigger page changes nothing, so
        # waiting for a change waits forever -- which is a wait that fails on a screen that
        # is in exactly the state the caller asked for.
        if before is not None and before["last"] >= before["total"] >= 1 \
                and size >= before["total"]:
            return self

        # select_option, not a synthetic change event. Setting .value and dispatching a
        # bare change set the number and left the table empty for good -- Angular listens
        # for the events a real selection produces, and that is not all of them. Fifteen
        # seconds of an empty table looked exactly like a product that cannot paginate.
        self.page.locator(self.PAGE_SIZE).first.select_option(str(size))

        def redrawn():
            now = self.showing()
            if now is None or not self.rows():
                return None
            if before is not None and now == before:
                return None          # nothing has happened yet
            return now

        self.wait_for(redrawn, timeout=15_000,
                      what=f"the table to redraw at {size} rows per page")
        return self

    # --------------------------------------------------------------- the row menu

    def open_row_menu(self, index: int = 0) -> "RoleTablePage":
        """Open the three-dot menu on one row, and wait until it is really open.

        The dropdown renders with ``container="body"``, so its items exist in the DOM
        whether it is open or not. Clicking an item without opening the menu first waits
        the full thirty seconds for an element that will never become visible -- which is
        how this was first discovered.
        """
        trigger = self.page.locator(self.ACTIONS_TRIGGER).nth(index)
        if trigger.get_attribute("aria-expanded") != "true":
            trigger.click()
            self.wait_for(lambda: self.is_visible(self.ACTIONS_MENU, timeout=500) or None,
                          timeout=8_000, what="the row actions menu to open")
        return self

    def close_row_menu(self) -> "RoleTablePage":
        if self.is_visible(self.ACTIONS_MENU, timeout=300):
            self.page.keyboard.press("Escape")
            self.wait_for(
                lambda: (not self.is_visible(self.ACTIONS_MENU, timeout=300)) or None,
                timeout=5_000)
        return self

    def row_actions(self, index: int = 0) -> list[str]:
        """What this row's menu offers, read and then closed again.

        Reads only. Two of the three entries are destructive on a shared UAT where real
        colleagues' accounts sit beside the ones this suite made, so nothing is activated
        unless a caller names it.
        """
        self.open_row_menu(index)
        actions = [t.strip() for t in self.texts_of(self.ACTION_ITEM) if t.strip()]
        self.close_row_menu()
        return actions

    def choose_row_action(self, action: str, index: int = 0) -> "RoleTablePage":
        """Activate one named action on one row.

        Matched exactly against what the menu offers rather than by substring: the entries
        are "Manage User", "Disable User" and "Delete Sub Admin", and a substring match for
        "User" would hit all three -- the first of which is harmless and the last of which
        is not.
        """
        self.open_row_menu(index)
        offered = [t.strip() for t in self.texts_of(self.ACTION_ITEM) if t.strip()]
        wanted = next((o for o in offered if o.lower() == action.lower()), None)
        if wanted is None:
            self.close_row_menu()
            raise AssertionError(
                f"This row's menu offers no action called {action!r}. It offers: {offered}"
            )
        self.narrate(f"Choosing {wanted!r} on row {index}")
        self.page.locator(self.ACTION_ITEM).filter(
            has_text=re.compile(rf"^\s*{re.escape(wanted)}\s*$")
        ).first.click()
        return self.settle()

    # --------------------------------------------------------------- the name link

    def open_user(self, index: int = 0) -> str:
        """Click a user's name and return the name clicked.

        The name renders as ``span.user-name-link`` rather than an anchor -- it has a click
        handler and a pointer cursor, and no href -- so this cannot be done by navigating
        to a URL.
        """
        link = self.page.locator(self.ROW).nth(index).locator(self.NAME)
        name = (link.inner_text() or "").strip()
        self.narrate(f"Opening {name}")
        link.click()
        self.settle()
        return name

    def name_is_a_link(self, index: int = 0) -> bool:
        """Whether the name presents itself as clickable, by cursor rather than by tag.

        It is a span with a click handler, so "is it an anchor" is the wrong question. What
        a user can see is the pointer cursor, and that is what decides whether anybody will
        think to click it.
        """
        return self.page.locator(self.ROW).nth(index).locator(self.NAME).evaluate(
            "el => getComputedStyle(el).cursor") == "pointer"

    # --------------------------------------------------------------- filtering

    def filter_columns(self) -> list[str]:
        """The columns the filter offers to search within."""
        self.click(self.FILTER_TRIGGER)
        self.wait_for(lambda: [t for t in self.texts_of(self.FILTER_COLUMN) if t.strip()]
                      or None, timeout=6_000, what="the filter's column list")
        columns = [t.strip() for t in self.texts_of(self.FILTER_COLUMN) if t.strip()]
        self.page.keyboard.press("Escape")
        self.settle()
        return columns

    def filter_by(self, column: str | None, value: str) -> "RoleTablePage":
        """Search within one column, or across all of them when column is None."""
        if column:
            self.click(self.FILTER_TRIGGER)
            self.wait_for(lambda: [t for t in self.texts_of(self.FILTER_COLUMN)
                                   if t.strip()] or None, timeout=6_000)
            self.page.locator(self.FILTER_COLUMN).filter(
                has_text=re.compile(rf"^\s*{re.escape(column)}\s*$")
            ).first.click()
        box = self.page.locator(self.FILTER_INPUT).first
        box.fill("")
        box.fill(value)
        self.narrate(f"Filtering {column or 'all columns'} by {value!r}")
        return self.settle()

    #: When a filter matches nobody the toolbar is REPLACED by an empty state, which
    #: offers its own way back. So the filter box is not always on screen, and clearing has
    #: to know both routes -- an earlier version only knew the box and waited thirty
    #: seconds for an input that had been removed.
    CLEAR_ALL = ("button:has-text('Clear All Filters'), a:has-text('Clear All Filters')")

    def filter_is_empty_handed(self) -> bool:
        """Whether the list is showing its "no users found" state."""
        said = self.page.evaluate(
            "() => document.body.innerText.replace(/\\s+/g, ' ')") or ""
        return "no users found" in said.lower()

    def clear_filter(self) -> "RoleTablePage":
        """Empty the filter, by whichever control is on screen.

        The box when the table has rows; "Clear All Filters" when it does not, because the
        toolbar holding the box is replaced by the empty state. Both are the product's own
        way back, and a caller should not have to know which it is looking at.
        """
        if self.is_visible(self.CLEAR_ALL, timeout=1_000):
            self.click(self.CLEAR_ALL)
        elif self.is_visible(self.FILTER_INPUT, timeout=1_000):
            self.page.locator(self.FILTER_INPUT).first.fill("")
        else:
            raise AssertionError(
                "Neither the filter box nor a Clear All Filters control is on screen, so "
                "the filter cannot be undone. A merchant whose search matched nobody would "
                "have to reload the page to get the list back."
            )
        self.wait_for(lambda: self.rows() or None, timeout=10_000,
                      what="the list to come back after clearing the filter")
        return self.settle()

    def can_invite(self) -> bool:
        return self.is_visible(self.INVITE_TRIGGER, timeout=2_000)

    def invite_label(self) -> str:
        """The invite button's words, which name the role this list is for."""
        if not self.can_invite():
            return ""
        return (self.page.locator(self.INVITE_TRIGGER).first.inner_text() or "").strip()
