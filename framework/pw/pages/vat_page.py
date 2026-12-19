"""The VAT invoice screen, and the Business Overview hierarchy.

Two screens the master plan names and this suite has never opened. From §1.3::

    VAT                #/vat-invoice        merchant + month selector -> Download invoice
    Business Overview  #/business-overview  Master Entity -> Sub Entity -> Stores

WRITTEN WITHOUT SEEING EITHER SCREEN. The portal was down (a Redis fault) while these were
built, so there is no recorded markup to work from -- only what the plan says is on them.

Which changes how they are written. Every reader here asks the DOM a structural question --
is there a select, is there a button whose words mean download, what does the page say --
rather than naming a class somebody hoped existed. A guessed class name does not fail
honestly: it matches nothing and the screen is reported as empty, which is exactly how five
false findings landed in TC_040.

So these are deliberately coarse. They can tell "the screen has a month selector and
something to download with" from "it has neither", which is what the planned checks need,
and they cannot tell a lie about a class they never saw. When the portal is back, the first
run will say what is really there and these can be sharpened against it.
"""
from __future__ import annotations

import re

from framework.pw.base_page import BasePage

#: Words that mean "this control produces the invoice".
DOWNLOAD_WORDS = ("download", "invoice", "export", "generate")

#: The three levels the plan records for Business Overview.
HIERARCHY = ("Master Entity", "Sub Entity", "Stores")


class _StructuralPage(BasePage):
    """Shared readers that ask the DOM about structure, never about class names."""

    def _controls(self) -> list[dict]:
        return self.page.evaluate(
            r"""() => [...document.querySelectorAll('button, select, input, a[role=button]')]
                 .filter(e => { const b = e.getBoundingClientRect();
                                return b.width > 0 && b.height > 0; })
                 .map(e => ({
                   tag: e.tagName.toLowerCase(),
                   text: (e.innerText || e.value || e.placeholder
                          || e.getAttribute('aria-label') || '')
                           .replace(/\s+/g, ' ').trim().slice(0, 48),
                   options: e.tagName === 'SELECT'
                     ? [...e.options].map(o => o.text.trim()).slice(0, 24) : [],
                 }))
                 .filter(c => c.text || c.options.length)""") or []

    def controls(self) -> list[str]:
        return [c["text"] for c in self._controls() if c["text"]]



class VatInvoicePage(_StructuralPage):
    """Pick a merchant and a month, download the VAT invoice for it."""

    route = "/vat-invoice"
    name = "VAT"

    def wait_ready(self) -> "VatInvoicePage":
        self.goto(self.route)
        self.wait_for(lambda: self.body_text().strip() or None, timeout=40_000,
                      what="the VAT screen to render")
        return self.settle()

    def is_loaded(self) -> bool:
        return "vat" in (self.page.url or "").lower()

    def selectors_offered(self) -> list[dict]:
        """Every dropdown on the screen, with what it offers.

        A merchant picker and a month picker are what the plan records. Returned as data
        so a check can say which one is missing rather than just that something is.
        """
        return [c for c in self._controls() if c["tag"] == "select" and c["options"]]

    def can_choose_a_month(self) -> bool:
        """Whether anything on the screen offers a month.

        Looks for a month name in a dropdown's options OR in the visible text, because a
        month picker is as often a custom control as a <select> -- the merchant portal uses
        both shapes elsewhere.
        """
        months = ("january", "february", "march", "april", "may", "june", "july",
                  "august", "september", "october", "november", "december")
        haystack = " ".join(
            [o for s in self.selectors_offered() for o in s["options"]]
            + self.controls() + [self.body_text()[:1500]]
        ).lower()
        return any(m in haystack for m in months)

    def can_download(self) -> bool:
        return any(any(w in c.lower() for w in DOWNLOAD_WORDS) for c in self.controls())

    def download_control(self) -> str:
        for control in self.controls():
            if any(w in control.lower() for w in DOWNLOAD_WORDS):
                return control
        return ""


class BusinessOverviewPage(_StructuralPage):
    """The Master Entity -> Sub Entity -> Stores hierarchy."""

    route = "/business-overview"
    name = "Business Overview"

    def wait_ready(self) -> "BusinessOverviewPage":
        self.goto(self.route)
        self.wait_for(lambda: self.body_text().strip() or None, timeout=40_000,
                      what="the Business Overview screen to render")
        return self.settle()

    def is_loaded(self) -> bool:
        return "business-overview" in (self.page.url or "").lower()

    def levels_named(self) -> list[str]:
        """Which of the three recorded levels the screen actually names."""
        text = self.body_text().lower()
        return [level for level in HIERARCHY if level.lower() in text]

    def store_names(self) -> list[str]:
        """Whatever the screen presents as a store, read structurally.

        Deliberately generous: the hierarchy may be a tree, a set of cards or a table, and
        this has never been seen. It collects leaf elements whose text looks like a name
        under something calling itself a store, and a caller that gets nothing should treat
        that as "could not read it" rather than as "there are none" -- which is what the
        tests do.
        """
        return [t for t in self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              // Anything whose own class or a parent's mentions a store, that holds text
              // and no further element of its own.
              const nodes = [...document.querySelectorAll(
                '[class*=store i], [class*=Store], [data-level], li, td, .node, .entity')];
              return nodes
                .filter(e => e.children.length === 0)
                .map(e => t(e.innerText))
                .filter(x => x && x.length > 1 && x.length < 60);
            }""") or [] if t]

    def store_count_shown(self) -> int | None:
        """A number the screen states as its store count, if it states one.

        Matched on a figure next to the word, since the plan says Business Overview and the
        Store List should agree about how many stores there are -- and that comparison is
        only possible if this screen says a number at all.
        """
        match = re.search(r"(\d+)\s*stores?\b|stores?\s*[:\-]?\s*(\d+)",
                          self.body_text(), re.I)
        if not match:
            return None
        return int(match.group(1) or match.group(2))
