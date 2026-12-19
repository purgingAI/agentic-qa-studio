"""Settlements (``#/settlement``), on the Playwright engine.

AG Grid with 10 columns, plus a Payouts tab, so the reading is all done by the AG Grid
component: the grid is virtualised, and roughly twenty row elements exist in the DOM however
many settlements the merchant has.

The money parsing below is the part worth keeping unchanged. ``to_amount`` returns None for
a blank cell rather than raising or coercing to zero, because "no value" and "zero" are
different claims about somebody's money, and a reconciliation that conflates them proves
nothing.
"""
from __future__ import annotations

import re

from playwright.sync_api import Page

from framework.pw.base_page import BasePage
from framework.pw.components.ag_grid import AgGrid

#: Confirmed live against UAT, in render order.
EXPECTED_COLUMNS = [
    "Settlement ID", "Merchant ID", "Date & Time", "Transaction Count",
    "Transaction Amount", "Currency", "Fee Amount", "VAT", "Net Amount", "Payout Eligible",
]

_MONEY = re.compile(r"-?[\d,]*\.?\d+")


def to_amount(text) -> float | None:
    """Parse a displayed money value such as '1,234.56' into a float.

    Returns None rather than raising when the cell is blank, so a caller can tell
    "no value" apart from "zero" -- a distinction that matters in financial assertions.
    """
    if text is None:
        return None
    match = _MONEY.search(str(text).replace(",", "").strip())
    if not match:
        return None
    try:
        return float(match.group())
    except ValueError:
        return None


class SettlementsPage(BasePage):
    name = "Settlements"
    route = "/settlement"

    TAB_SETTLEMENTS = "button:text-is('Settlements')"
    TAB_PAYOUTS = "button:text-is('Payouts')"
    FILTER_BUTTON = "button:has-text('Filter by Date')"
    BANK_DETAILS = "button:has-text('Bank Details')"
    EXPORT_BUTTON = "button:has-text('Export')"

    def __init__(self, page: Page) -> None:
        super().__init__(page)
        # Named, so a grid that never loads reports a timeout on the Settlements screen
        # rather than on a screen called AgGrid, which nobody can go and look at.
        self.grid = AgGrid(page, screen=self.name)

    def wait_ready(self) -> "SettlementsPage":
        self.grid.wait_ready()
        return self

    def is_loaded(self) -> bool:
        return self.is_visible(self.EXPORT_BUTTON, timeout=15_000)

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

    def settlement_ids(self) -> list[str]:
        return [v for v in self.grid.column_values("Settlement ID") if v]

    def amounts(self) -> list[dict]:
        """Every row's money columns, parsed to numbers, ready for arithmetic checks."""
        out = []
        for row in self.rows():
            out.append(
                {
                    "settlement_id": row.get("Settlement ID", ""),
                    "transaction_amount": to_amount(row.get("Transaction Amount")),
                    "fee_amount": to_amount(row.get("Fee Amount")),
                    "vat": to_amount(row.get("VAT")),
                    "net_amount": to_amount(row.get("Net Amount")),
                    "transaction_count": to_amount(row.get("Transaction Count")),
                    "payout_eligible": (row.get("Payout Eligible") or "").strip(),
                }
            )
        return out

    # ------------------------------------------------------------------ act

    def open_payouts_tab(self) -> "SettlementsPage":
        self.narrate("Switching to the Payouts tab")
        self.click(self.TAB_PAYOUTS)
        self.settle()
        return self

    def open_settlements_tab(self) -> "SettlementsPage":
        self.narrate("Switching to the Settlements tab")
        self.click(self.TAB_SETTLEMENTS)
        self.settle()
        return self
