"""The Create Payout form, and the rules it enforces on an amount.

Read off the live screen before anything here was written. The structure:

    app-create-payout
      .beneficiary-counter      "0/1 Beneficiaries" - how many may be paid at once
      .beneficiary-list
        .beneficiary-row        one per saved beneficiary
          .row-checkbox / .chk-label      the real input is hidden; the LABEL is clicked
          .row-name  .row-bank            who, and which bank
          .amount-field > input.amount-input   DISABLED until the row is selected
      button.btn-next           disabled until the form is satisfied
      button.btn-cancel

Three measured facts, each of which would otherwise be guessed wrong.

The amount field is disabled until a beneficiary is chosen, so typing into it first simply
times out. The form is staged.

The checkbox is hidden and the label carries the click - the same arrangement as the Add
Beneficiary confirmation. Clicking the row, or the list, selects nobody: measured, after a
probe clicked ``[class*=beneficiary]`` and matched the container.

And the ceiling is per-merchant. The story puts the maximum at AED 1,000,000; this merchant
is refused at 150,001 and accepted at 150,000, which is what "daily payout limits must be
configured in Rules by Ops" means in practice. The figure is written down in the test rather
than hunted for here: a form that types twenty amounts looking for a boundary is hard to
read and harder to trust, and the limit only changes when Ops changes it.

Nothing in this module presses Next. Submitting moves real money out of a real wallet, and
every rule here can be proved from whether the form will let the merchant continue.
"""
from __future__ import annotations

from framework.config import settings
from framework.pw.base_page import BasePage

#: What the story says the limits are. Kept as documentation of the SPEC, deliberately not
#: used as the expected ceiling -- see ceiling_for().
SPEC_MINIMUM = 1.0
SPEC_MAXIMUM = 1_000_000.0

_READ = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { if (!e) return false;
                     const r = e.getBoundingClientRect();
                     return !!(r.width && r.height); };
  const root = document.querySelector('app-create-payout');
  if (!root) return null;

  // Messages, from leaf nodes only and never from the beneficiary rows: a bank called
  // "HSBC BANK MIDDLE EAST LIMITED" matches a naive search for the word "limit".
  const msgs = new Set();
  root.querySelectorAll('*').forEach(e => {
    if (e.children.length) return;
    if (e.closest('.beneficiary-row') || e.closest('.beneficiary-list')) return;
    const txt = t(e.innerText);
    if (!txt || txt.length > 160 || !vis(e)) return;
    if (/invalid|error|minimum|maximum|exceed|at least|cannot|must be|insufficient|allowed|limit/i
        .test(txt)) msgs.add(txt);
  });

  const next = Array.from(root.querySelectorAll('button'))
    .find(b => /^next$/i.test(t(b.innerText)));
  const amount = root.querySelector('input.amount-input:not([disabled])');
  const counter = root.querySelector('.beneficiary-counter');

  return {
    rows: Array.from(root.querySelectorAll('.beneficiary-row')).map(r => ({
      name: t(r.querySelector('.row-name')?.innerText),
      bank: t(r.querySelector('.row-bank')?.innerText),
      amountEnabled: !!r.querySelector('input.amount-input:not([disabled])'),
    })),
    counter: counter ? t(counter.innerText) : null,
    nextEnabled: next ? next.disabled !== true : null,
    amountOpen: !!amount,
    amountValue: amount ? amount.value : null,
    messages: Array.from(msgs),
    balance: (t(root.innerText).match(/Available Balance:\s*([\d,\.]+)/) || [])[1] || null,
  };
}
"""


class CreatePayoutPage(BasePage):
    """The New Transfer form reached from Payouts -> Create Payout."""

    name = "Create Payout"
    route = "/payout/create"

    ROOT = "app-create-payout"
    ROW = "app-create-payout .beneficiary-row"
    #: The label, not the input: the checkbox itself is hidden, so a click on it never lands.
    ROW_SELECT = "app-create-payout .beneficiary-row .chk-label"
    AMOUNT = "app-create-payout input.amount-input:not([disabled])"
    NEXT = "app-create-payout button.btn-next"
    CANCEL = "app-create-payout button.btn-cancel"

    def open(self) -> "CreatePayoutPage":
        self.navigate(settings.route(self.route))
        return self.wait_ready()

    def wait_ready(self, timeout: float = 30_000) -> "CreatePayoutPage":
        self.wait_visible(self.ROOT, timeout=timeout, what="the Create Payout form")
        self.wait_visible(self.ROW, timeout=timeout,
                          what="at least one beneficiary to pay on the Create Payout form")
        self.focus(self.ROOT)
        return self

    def read(self) -> dict:
        return self.page.evaluate(_READ) or {}

    # ------------------------------------------------------------- the form

    def beneficiaries(self) -> list[dict]:
        return self.read().get("rows") or []

    def selection_counter(self) -> str:
        """e.g. ``0/1 Beneficiaries`` -- how many may be paid in one transfer."""
        return (self.read().get("counter") or "").strip()

    def wallet_balance(self) -> float | None:
        raw = self.read().get("balance")
        try:
            return float((raw or "").replace(",", ""))
        except ValueError:
            return None

    def select_beneficiary(self, index: int = 0) -> "CreatePayoutPage":
        """Tick a beneficiary, which is what opens its amount field.

        The label is clicked rather than the row or the checkbox. The input is hidden, and
        clicking the row selects nobody while looking like it worked.
        """
        self.narrate(f"Selecting beneficiary #{index + 1} to pay")
        self.page.locator(self.ROW_SELECT).nth(index).click(timeout=15_000)
        opened = self.wait_for(lambda: self.read().get("amountOpen") or None, timeout=8_000)
        if not opened:
            raise AssertionError(
                "Ticking a beneficiary did not open an amount field, so there is no way to "
                f"say how much to send. The counter reads {self.selection_counter()!r}."
            )
        return self

    def enter_amount(self, value) -> str:
        """Type an amount and return what the field kept."""
        field = self.page.locator(self.AMOUNT).first
        field.fill("")
        field.fill(str(value))
        field.blur()
        self.page.wait_for_timeout(400)
        return self.read().get("amountValue") or ""

    def accepts(self, value) -> bool:
        """Whether the form would let this amount go forward.

        Reads whether Next is pressable, which is the form's own verdict. It never presses
        it: that is where the money leaves.
        """
        self.enter_amount(value)
        # Three agreements rather than two, 300ms apart. The form flickers Next on while
        # Angular revalidates, and two reads landing inside that flicker agree -- which is
        # all wait_for_stable asks for. It reported 150,001 as accepted once in a full run,
        # against a ceiling that had not moved. Under a second, and a flicker does not
        # survive it.
        verdict = self.wait_for_stable(
            lambda: [self.read().get("nextEnabled")],
            timeout=6_000, poll=300, agreements=3, by=str)
        return bool(verdict[0])

    def refusal_messages(self) -> list[str]:
        """Whatever the form says about the amount currently entered."""
        return self.read().get("messages") or []

    # ------------------------------------------------------------ spending

    def submit(self, timeout: float = 60_000) -> dict:
        """Press Next and carry the payout through to submission. THIS SPENDS MONEY.

        Deliberately the only method in this module that can move money, so there is one
        place to read when asking "can this file spend".

        What happens after Next was NOT measured: pressing it on a real form may transfer
        immediately, and that was not mine to try. So this is written defensively -- it
        presses Next, then looks for whatever confirmation step appears and reports what it
        found rather than assuming a shape. The first run with spending enabled should
        expect to adjust it.
        """
        if not self.accepts(self.read().get("amountValue") or 0):
            raise AssertionError(
                "Refusing to submit: the form will not accept the amount entered. "
                f"It says: {self.refusal_messages() or '(nothing at all)'}"
            )

        self.narrate("Pressing Next to start the payout -- THIS SPENDS REAL MONEY")
        self.click(self.NEXT)
        self.settle()

        # Whatever came next: a review step, a confirmation dialog, an authentication
        # prompt. Reported rather than guessed at.
        seen = self.page.evaluate(
            r"""() => {
                  const t = s => (s||'').replace(/\s+/g,' ').trim();
                  const vis = e => { const r = e.getBoundingClientRect();
                                     return !!(r.width && r.height); };
                  const panels = Array.from(document.querySelectorAll(
                      '.modal-overlay, mat-dialog-container, .cdk-overlay-pane, '
                      + 'app-create-payout')).filter(vis);
                  return {
                    text: panels.map(p => t(p.innerText).slice(0, 400)),
                    buttons: Array.from(document.querySelectorAll('button'))
                      .filter(vis).map(b => t(b.innerText)).filter(Boolean).slice(0, 12),
                    url: location.href,
                  };
                }""") or {}

        return {
            "submitted": True,
            "stage": seen.get("text"),
            "buttons": seen.get("buttons"),
            "url": seen.get("url"),
        }
