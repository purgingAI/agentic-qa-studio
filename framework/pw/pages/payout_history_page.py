"""The Payouts tab under Settlements: every payout this merchant has made.

Read off the live screen. The structure, and the two things about it that matter most:

    app-settlement
      button.txn-tab-btn            "Settlements" | "Payouts"   (the page's own tabs)
      an AG Grid with these columns:
          Payout Date, Transaction ID, Business Time & Date, Payout Amount, Currency,
          Fee Amount, VAT Amount, Net Amount, Beneficiary Name, Bank Name, Remarks, Status
      button.dropdown-toggle "Export"    -> XLSX, CSV, PDF

    double-clicking a row opens app-unified-transaction-detail-modal, which carries
    button.btn-outline "Download Receipt" and a Close.

ONE ROW PER BENEFICIARY, not per transfer. A payout that paid two people appears as two
rows sharing a timestamp, each with its own transaction id and its own receipt. Measured:
04/08/2026 19:00:26 is Dana 4.00 and Mira 3.00; 30/07/2026 20:39:1x is five rows totalling
70.00. Anything reasoning about "a payout" has to group the rows itself, which is what
transfers() does.

And the tab must be clicked INSIDE the page. The left rail has its own Payouts entry, so a
bare text=Payouts matches the rail and navigates to /#/payout instead -- which cost a probe
run before it was spotted.
"""
from __future__ import annotations

import pathlib
from collections import defaultdict

from framework.config import settings
from framework.pw.base_page import BasePage

EXPECTED_COLUMNS = (
    "Payout Date", "Transaction ID", "Business Time & Date", "Payout Amount",
    "Currency", "Fee Amount", "VAT Amount", "Net Amount", "Beneficiary Name",
    "Bank Name", "Remarks", "Status",
)

#: The statuses the story says a payout moves through.
KNOWN_STATUSES = {"INITIATED", "PENDING", "PROCESSING", "SUCCESS", "COMPLETED", "FAILED"}

_GRID = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
  const headers = Array.from(document.querySelectorAll('.ag-header-cell-text'))
    .filter(vis).map(e => t(e.innerText));
  const rows = Array.from(document.querySelectorAll(
      '.ag-center-cols-container div[role=row]')).filter(vis);
  return {
    headers: Array.from(new Set(headers)),
    rows: rows.map(r => Array.from(r.querySelectorAll('.ag-cell')).map(c => t(c.innerText))),
  };
}
"""

_MODAL = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const m = document.querySelector('app-unified-transaction-detail-modal');
  if (!m) return null;
  // Leaves WITH TEXT only. The label and its value are not adjacent: an empty span for
  // the currency icon sits between them, so "the next leaf" returned '' for every amount
  // while working fine for the text fields either side.
  const field = label => {
    const all = Array.from(m.querySelectorAll('*'))
      .filter(e => !e.children.length && t(e.innerText));
    const i = all.findIndex(e => t(e.innerText) === label);
    return i >= 0 && all[i + 1] ? t(all[i + 1].innerText) : null;
  };
  return {
    text: t(m.innerText).slice(0, 900),
    beneficiary: field('Beneficiary Name'),
    iban: field('IBAN'),
    bank: field('Bank Name'),
    txId: field('Payout Transaction ID'),
    amount: field('Payout Amount'),
    fees: field('Fees'),
    net: field('Net Amount'),
    canDownload: !!Array.from(m.querySelectorAll('button'))
      .find(b => /download receipt/i.test(t(b.innerText))),
  };
}
"""


class PayoutHistoryPage(BasePage):
    """Settlements -> Payouts, and the detail modal behind each row."""

    name = "Payout history"
    route = "/settlement"

    TAB = "app-settlement button.txn-tab-btn"
    GRID_ROW = ".ag-center-cols-container div[role=row]"
    MODAL = "app-unified-transaction-detail-modal"
    DOWNLOAD = "app-unified-transaction-detail-modal button.btn-outline"
    EXPORT = "button.dropdown-toggle"

    def open(self) -> "PayoutHistoryPage":
        """Open Settlements and switch to its Payouts tab.

        The tab is found among the page's own txn-tab-btn buttons rather than by text alone:
        the left rail has a Payouts entry too, and clicking that one leaves the screen.
        """
        self.navigate(settings.route(self.route))
        self.wait_visible(self.TAB, timeout=30_000,
                          what="the Settlements / Payouts tabs")
        self.narrate("Opening the Payouts tab")
        self.page.locator(self.TAB, has_text="Payouts").first.click(timeout=15_000)
        self.settle()
        self.wait_for(lambda: self.rows() or None, timeout=20_000,
                      what="the payout history grid to render its rows")
        self.focus("app-settlement")
        return self

    def columns(self) -> list[str]:
        return (self.page.evaluate(_GRID) or {}).get("headers") or []

    def missing_columns(self) -> list[str]:
        present = {c.lower() for c in self.columns()}
        return [c for c in EXPECTED_COLUMNS if c.lower() not in present]

    def rows(self) -> list[dict]:
        """Each payout row, keyed by column name."""
        data = self.page.evaluate(_GRID) or {}
        headers = [h for h in data.get("headers") or []]
        out = []
        for cells in data.get("rows") or []:
            if not any(cells):
                continue
            out.append({headers[i] if i < len(headers) else f"col{i}": v
                        for i, v in enumerate(cells)})
        return out

    def transfers(self) -> dict[str, list[dict]]:
        """The rows grouped into the transfers they belong to, by the instant they were made.

        The grid has no column saying "these rows are one payout", so the grouping is done
        on Business Time & Date -- which is what the data gives. Rows sharing a second were
        one transfer; 04/08/2026 19:00:26 groups Dana and Mira together.
        """
        grouped: dict[str, list[dict]] = defaultdict(list)
        for row in self.rows():
            when = (row.get("Business Time & Date") or "").strip()
            if when:
                grouped[when].append(row)
        return dict(grouped)

    def multi_beneficiary_transfers(self) -> dict[str, list[dict]]:
        """Only the transfers that paid more than one beneficiary."""
        return {when: rows for when, rows in self.transfers().items() if len(rows) > 1}

    # -------------------------------------------------------------- the modal

    def open_payout(self, transaction_id: str) -> dict:
        """Double-click the row with this id and return what the modal says."""
        self.narrate(f"Opening payout {transaction_id}")
        cell = self.page.locator(f"div.ag-cell >> text={transaction_id}")
        if not cell.count():
            raise AssertionError(
                f"No row in the payout grid shows transaction {transaction_id}. "
                f"Ids on screen: {[r.get('Transaction ID') for r in self.rows()][:8]}"
            )
        cell.first.dblclick(timeout=15_000)
        details = self.wait_for(lambda: self.page.evaluate(_MODAL), timeout=15_000,
                                what="the payout detail modal")
        self.focus(self.MODAL)
        return details or {}

    def close_modal(self) -> "PayoutHistoryPage":
        """Dismiss the detail modal, and wait until it has gone.

        Returning early leaves an overlay across the page that swallows every click behind
        it -- which is how a second payout failed to open at all until this waited.
        """
        # Two things can be open, and they stack. Downloading a receipt raises a Material
        # "Download Started" dialog ON TOP of the detail modal, and its backdrop swallows
        # every click behind it -- which is how the second leg of a transfer failed to open
        # at all. So this clears whatever is there until nothing is, rather than pressing
        # Escape once and assuming.
        for _ in range(4):
            overlays = self.page.evaluate(
                r"""() => document.querySelectorAll(
                      'app-unified-transaction-detail-modal, .cdk-overlay-backdrop').length""")
            if not overlays:
                break
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(400)

        if self.page.locator(self.MODAL).count():
            closer = self.page.locator(f"{self.MODAL} button", has_text="Close")
            if closer.count():
                try:
                    closer.first.click(timeout=5_000)
                except Exception:
                    pass
        return self.settle()

    def download_receipt(self, into: pathlib.Path) -> pathlib.Path:
        """Press Download Receipt and save the file, returning where it landed."""
        self.narrate("Downloading the payout receipt")
        button = self.page.locator(self.DOWNLOAD, has_text="Download Receipt")
        if not button.count():
            raise AssertionError(
                "The payout detail modal offers no Download Receipt button."
            )
        with self.page.expect_download(timeout=45_000) as caught:
            button.first.click()
        download = caught.value
        destination = into / download.suggested_filename
        download.save_as(str(destination))
        return destination
