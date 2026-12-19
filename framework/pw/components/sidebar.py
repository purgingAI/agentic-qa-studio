"""The left navigation rail, on the Playwright engine.

Why navigation is a component and not just a URL
------------------------------------------------
Deep-linking to a hash route *works* -- the right content renders -- but the portal's
header title is read from ``localStorage.selectedMenu``, which is only written when a
sidebar item is actually clicked. Navigating by URL therefore leaves the page titled
whatever you last clicked (verified: landing on ``#/store-list`` by URL showed "Payouts").

So this exists for the tests that are ABOUT navigation, and for the ones that must reach a
screen the way a merchant does. Everything else in ``tests_pw`` keeps using
``app.goto("/store-list")``, which is one navigation instead of a click, a settle and a
route wait, and which is what the rest of the converted suite already reads like. Both
routes to a screen are supported on purpose; neither is the "right" one.

What the Selenium component needed and this one does not: nothing here scrolls a link into
view, re-finds a stale element or sleeps between polls. Playwright waits for attached,
visible, stable, enabled and hit-testable before every click. What survives is the part
that is about this portal rather than about a driver -- Settings is a toggle rather than a
route, so clicking it blindly closes a sub-menu that was already open.
"""
from __future__ import annotations

import time

import json

from playwright.sync_api import TimeoutError as PlaywrightTimeout

from framework.pw.base_page import BasePage, visible

#: Sidebar label -> hash route. Confirmed live against UAT.
ROUTES: dict[str, str] = {
    "Dashboard": "/dashboard",
    "Transactions": "/transaction-report",
    "Settlements": "/settlement",
    "Payouts": "/payout",
    "VAT": "/vat-invoice",
    "Notifications": "/notifications",
    "Business Overview": "/business-overview",
    "Knowledge Hub": "/knowledge-hub",
    "Manage Approvals": "/manage-approvals",
    "Support": "/support",
    "Store List": "/store-list",
}


class Sidebar(BasePage):
    name = "Sidebar"

    #: The rail itself. Not invented: ``AdminLayoutComponent`` in the compiled bundle finds
    #: it with ``document.querySelector(".sidebar .sidebar-wrapper")``, and the rail's own
    #: element is ``sidebar-cmp``.
    ROOT = "div.sidebar .sidebar-wrapper, sidebar-cmp"

    #: Every navigation entry. A selector LIST, so it is only ever handed to first_visible
    #: or texts_of -- see the note on visible() in base_page for what happens to a list that
    #: gets ":visible" glued onto it.
    MENU_LINKS = "a[routerlink], a[href^='#/']"

    #: Readiness signal: any entry inside the rail. A single selector rather than
    #: MENU_LINKS because wait_visible looks at the first DOM match, and with a list a
    #: hidden anchor elsewhere on the page would get to decide the answer.
    ANY_ENTRY = "div.sidebar a[href^='#/']"

    #: EVERY entry in the rail, including the ones that are not routes.
    #:
    #: MENU_LINKS deliberately requires a routerlink or a hash href, because it answers
    #: "which modules can this account reach" and a toggle is not a module. Settings IS a
    #: toggle: it carries neither attribute, so it is absent from MENU_LINKS and a lookup
    #: through that selector reported that the rail has no Settings entry while it sat
    #: plainly on screen, listing the eleven modules it had found as proof.
    ALL_ENTRIES = "div.sidebar a, div.sidebar button"

    #: The signed-in user at the foot of the rail, e.g. "Mira (Admin)".
    PROFILE = "div.sidebar :text('(Admin)')"

    @staticmethod
    def _quoted(value: str) -> str:
        """A value safe to drop inside a Playwright text selector."""
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")
        return "'" + escaped + "'"

    def entry(self, label: str):
        """Any rail entry whose label is exactly this, or None.

        Replaces a selector-based lookup, because no single selector finds them all. The
        rail is built three different ways and each breaks a different selector:

            <a class="menu-link" href="#/store-list"><span>Store List</span></a>
            <a href="#/user-management">User Management</a>     sub-menu, text held directly
            <a class="menu-link" href="">Settings</a>           a toggle, no route

        ``:text-is`` misses the first, because the text belongs to the span. ``:has(:text-is
        (...))`` misses the second, because there is no child to hold it. ``a[routerlink]``
        misses all three, because this rail uses ``href``. Reading ``inner_text``, which
        includes descendants, answers for every shape, and matching in Python keeps the
        exactness that made ``:text-is`` attractive in the first place: "Settings" cannot
        answer a question about "Settlements".
        """
        return self._link_for(label, self.ALL_ENTRIES)

    def _link_for(self, label: str, selector: str | None = None):
        """The visible entry whose label is exactly this, or None.

        Compared in Python rather than by selector for two reasons. The failure path can
        then list what the rail *does* hold, where a selector matching nothing can only say
        that it matched nothing. And inner_text reads an element's text INCLUDING its
        descendants, which is what is needed here: the rail renders
        ``<a class="menu-link"><icon/><span class="menu-text">Store List</span></a>``, so
        Playwright's :text-is would match the span and never the anchor.
        """
        for link in visible(selector or self.MENU_LINKS, self.page).all():
            if (link.inner_text() or "").strip() == label:
                return link
        return None

    def all_entries(self) -> list[str]:
        """Every label in the rail, routes and toggles alike."""
        return [text for text in self.texts_of(self.ALL_ENTRIES) if text]

    # ------------------------------------------------------------- readiness

    def wait_ready(self) -> "Sidebar":
        """Wait until the rail has drawn its entries.

        An ENTRY, not the rail. The wrapper is in the layout template and renders
        immediately, while the entries come from the stored menu, so waiting for the rail
        itself proves nothing: a test that read it at that moment found it empty and
        reported all eleven modules as missing.
        """
        self.wait_visible(self.ANY_ENTRY, timeout=40_000,
                          what="a navigation entry in the sidebar")
        return self.settle()

    # ------------------------------------------------------------------ read

    def items(self) -> list[str]:
        """Every navigation label currently rendered, in visual order.

        Reading the rail also makes it the step's subject, so a step that only checks the
        navigation is illustrated by the navigation.
        """
        self.focus(self.ROOT)
        return [text for text in self.texts_of(self.MENU_LINKS) if text]

    def entitled_modules(self) -> list[str]:
        """The modules this user's role grants, per the menu the portal stored.

        This is the portal's own source of truth for RBAC, so comparing it against what
        the sidebar renders is a genuine permissions assertion rather than a guess.

        Two keys and two sets of field names are read because the shipped bundle writes
        neither of the ones the Selenium component looked for. What it actually stores is
        ``menuItemsFormatted``: a FLAT list -- parents and children are related by
        ``parentId``, not by nesting -- whose labels live under ``nodeName`` or
        ``nodeInfo.menuName``. Reading only ``menuItems`` and only ``children`` returned an
        empty list on every single run, silently.
        """
        # The permissions live in localStorage, but the step is about the rail the user
        # actually sees -- so that is what its screenshot should show.
        self.focus(self.ROOT)
        raw = self.page.evaluate(
            "() => localStorage.getItem('menuItems')"
            " || localStorage.getItem('menuItemsFormatted')")
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return []

        labels: list[str] = []

        def walk(nodes):
            for node in nodes or []:
                if not isinstance(node, dict):
                    continue
                info = node.get("nodeInfo")
                label = (node.get("name") or node.get("menuName") or node.get("label")
                         or node.get("nodeName") or node.get("MenuName")
                         or (info.get("menuName") if isinstance(info, dict) else None))
                if label:
                    labels.append(str(label).strip())
                walk(node.get("children") or node.get("subMenu"))

        walk(data if isinstance(data, list) else [data])
        return labels

    def active_item(self) -> str:
        """The label the portal currently considers selected."""
        self.focus(self.ROOT)
        value = self.page.evaluate("() => localStorage.getItem('selectedMenu')")
        return (value or "").strip()

    def header_title(self) -> str:
        """The big page title rendered at the top of the content area."""
        for selector in ("h1", ".page-title", ".page-header h1"):
            for element in visible(selector, self.page).all():
                text = (element.inner_text() or "").strip()
                if text:
                    self.focus(element)
                    return text
        return ""

    # ------------------------------------------------------------------- act

    def go_to(self, label: str) -> "Sidebar":
        """Click a sidebar entry by its visible label and wait for the module to land."""
        if label not in ROUTES:
            known = ", ".join(sorted(ROUTES))
            raise ValueError(f"Unknown sidebar item {label!r}. Known items: {known}")

        self.narrate(f"Navigating to {label}")
        target = self._link_for(label)
        if target is None:
            raise AssertionError(
                f"Sidebar item {label!r} is not visible. Rendered items: {self.items()}"
            )

        self.click(target)
        # The route first, because it is the click's immediate outcome and the thing a
        # navigation test asserts on. Then a BOUNDED settle so the module's data has a
        # chance to land. Bounded because the Dashboard and Notifications poll and never go
        # quiet, so a full-budget networkidle wait on each of twelve clicks would add ten
        # minutes to this test and buy no extra certainty: whatever runs next waits for the
        # thing it actually needs through its own wait_ready.
        self.wait_for_route(ROUTES[label])
        self.settle(timeout=10_000)
        return self

    def wait_for_route(self, route: str, timeout: float = 20_000) -> None:
        """Wait for the router to arrive, and say what it arrived at instead if it does not.

        guard_session runs first, because a rail click that lands on the login page is a
        dead session and not a broken route, and those two get read by different people.
        """
        try:
            self.page.wait_for_url(lambda url: route in (url or ""), timeout=timeout)
        except PlaywrightTimeout as exc:
            self.guard_session()
            raise AssertionError(
                f"Expected to land on {route!r} but the URL is {self.page.url!r}"
            ) from exc

    # -------------------------------------------------------------- settings

    #: Settings is not a route of its own -- clicking it expands a sub-menu while the URL
    #: stays put. Its children are real routes, so they are listed separately.
    #:
    #: Found through _link_for rather than a selector, and the difference is not stylistic.
    #: This was ``a:text-is('Settings')``, a direct port of the Selenium XPath
    #: ``//a[normalize-space()='Settings']``, and the two are NOT equivalent: XPath's
    #: normalize-space() reads an element's text including its descendants, while Playwright's
    #: :text-is matches an element's OWN text. The rail renders
    #: ``<a class="menu-link"><icon/><span class="menu-text">Settings</span></a>``, so the
    #: words belong to the span and the anchor matched nothing. The selector found zero
    #: elements while the entry sat plainly on screen, and the click waited the full thirty
    #: seconds for something that was never going to appear.
    SETTINGS_LABEL = "Settings"
    SETTINGS_ROUTES: dict[str, str] = {
        "User Management": "/user-management",
    }

    def wait_for_entry(self, label: str, timeout: float = 8_000,
                       required: bool = True) -> bool:
        """Wait for a rail entry to appear. Polled, because entry() is not a selector.

        With ``required`` false this is a bounded look rather than an assertion, which is
        what the retry in open_settings needs: the sub-menu may be open on a different
        child and the answer there is to click again, not to fail.
        """
        deadline = time.monotonic() + timeout / 1000.0
        while time.monotonic() < deadline:
            if self.entry(label) is not None:
                return True
            self.page.wait_for_timeout(250)
        if required:
            raise AssertionError(
                f"The rail never showed an entry labelled {label!r} within "
                f"{timeout / 1000:.0f}s. Its entries are: {self.all_entries()}"
            )
        return False

    def settings_item_visible(self, label: str) -> bool:
        return self.entry(label) is not None

    def open_settings(self, expect: str = "User Management", attempts: int = 3) -> "Sidebar":
        """Expand the Settings sub-menu.

        Clicking Settings *toggles* the sub-menu, so a blind click closes it again when it
        is already open -- which is exactly how a test that navigates here twice in a run
        fails on the second visit. The guard at the top of the loop makes the end state
        "expanded" regardless of where it started, and the retry covers the case where the
        menu was open on some other child.

        The last attempt waits through wait_visible so that a genuine failure explains the
        page rather than leaving the caller to guess.
        """
        self.narrate("Opening Settings")
        for remaining in range(attempts, 0, -1):
            if self.settings_item_visible(expect):
                return self
            # ALL_ENTRIES, not MENU_LINKS: Settings is a toggle and has no href.
            toggle = self._link_for(self.SETTINGS_LABEL, self.ALL_ENTRIES)
            if toggle is None:
                raise AssertionError(
                    f"The rail has no {self.SETTINGS_LABEL!r} entry. Its entries are: "
                    f"{self.all_entries()}"
                )
            self.click(toggle)
            if remaining == 1:
                self.wait_for_entry(expect, timeout=8_000)
            elif self.wait_for_entry(expect, timeout=6_000, required=False):
                return self
        return self

    def go_to_settings_item(self, label: str) -> "Sidebar":
        """Open Settings and then one of its entries, e.g. 'User Management'.

        The sub-menu entries are ordinary router links, so they are matched exactly the
        same way as top-level items rather than by a text-only rule -- the labels sit
        inside anchors that also carry an icon, and a "text node only" match misses them
        entirely.
        """
        self.open_settings(expect=label)
        self.narrate(f"Opening Settings -> {label}")

        # entry(), not _link_for with the default selector: a sub-menu anchor carries no
        # class and the toggle above it carries no href, so only the widest net finds both.
        target = self.entry(label)
        if target is None:
            raise AssertionError(
                f"Settings item {label!r} is not visible after opening Settings. "
                f"Sidebar shows: {self.items()}"
            )
        self.click(target)
        if label in self.SETTINGS_ROUTES:
            self.wait_for_route(self.SETTINGS_ROUTES[label])
        self.settle(timeout=10_000)
        return self
