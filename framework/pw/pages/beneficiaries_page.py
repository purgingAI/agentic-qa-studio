"""Payout beneficiaries (``#/payout/manage-beneficiaries``), on the Playwright engine.

Every selector in this file was read out of the portal's own compiled front end
(``main-*.js``, the esbuild output for ``ManageBeneficiariesComponent`` and
``AddBeneficiaryModalComponent``) rather than guessed from a screenshot. Where the bundle
could not answer a question the docstring says so in as many words, because on this screen
a confident guess is more dangerous than an admitted gap: two of the beneficiaries on this
account are real payment instructions belonging to the account owner.

What the bundle settled that live exploration could not
-------------------------------------------------------
* **The trash icon is never hidden.** The earlier probe was written to cope with a control
  revealed only on hover. It isn't one. ``.btn-delete`` has no ``opacity: 0``, no
  ``visibility``/``display`` rule and no ``.beneficiary-row:hover .btn-delete`` selector --
  only ``.btn-delete:hover { background: #fee8e9; }``. It is rendered whenever the signed-in
  user holds the *delete* action, and not otherwise. So the hover pass and the overflow-menu
  branch that probe was hedging against are both dead code, and are not reproduced here.
* **The row is not one string.** The name and the bank line are separate elements --
  ``span.beneficiary-name`` and ``span.beneficiary-bank`` -- so this file reads them
  separately instead of regexing a joined line. The Selenium object had to reconstruct the
  name by subtracting the bank line from the block text, and a name of more than one word
  broke it.
* **Two controls on this screen share the class ``btn-add``**: the header's
  "Add Beneficiary" and the modal's "Add" submit. A bare ``button.btn-add`` matches both
  once the modal is open, so both are scoped.
* **"List of Beneficiaries" is not a tab.** It calls ``downloadBeneficiaries()`` and writes
  an XLSX. Clicking it expecting a list view gets a file.
* **Three buttons are permission-gated**, not always-present: Add (``*ngIf="canManage"``),
  the export (``canExport``) and every row's trash (``canDelete``). Their absence is an
  entitlement fact about the signed-in user, not a broken selector, and the readiness
  helpers say so rather than letting a timeout blame the locator.

The delete guard, and why it is shaped like this
------------------------------------------------
The confirmation dialog on this screen does **not** name the beneficiary. It reads "Are you
sure you want to delete this beneficiary?" for every row alike. There is therefore no
second chance: once the trash is pressed, nothing downstream can tell a test beneficiary
from the QA lead's real one. Every safety check has to happen *before* the click, which is why
:meth:`delete_beneficiary` refuses on four independent grounds and re-reads the row from
the DOM in the instant before it acts.
"""
from __future__ import annotations

import re
import time

from framework.config import settings
from framework.pw.base_page import BasePage
from framework.testdata import is_ours

# --------------------------------------------------------------------------- wording
#
# Every string below is quoted from the bundle. They are constants rather than inline
# literals because three of them are load-bearing: the page object refuses to press the
# confirm button unless the dialog on screen actually says CONFIRM_DELETE_TITLE.

#: ``this.alertService.confirmationDialog("Are you sure you want to delete this
#: beneficiary?", "Please note any upcoming scheduled payout to this beneficiary will be
#: deleted", "Delete", () => this.deleteBeneficiary(beneficiary.id));``
CONFIRM_DELETE_TITLE = "Are you sure you want to delete this beneficiary?"
CONFIRM_DELETE_NOTE = (
    "Please note any upcoming scheduled payout to this beneficiary will be deleted"
)
CONFIRM_DELETE_BUTTON = "Delete"

#: ``this.alertService.toastSuccessMessageAlert({ title: "Beneficiary added successfully!" });``
ADDED_TOAST = "Beneficiary added successfully!"
#: ``this.alertService.toastSuccessMessageAlert({ title: "Beneficiary deleted successfully!" });``
DELETED_TOAST = "Beneficiary deleted successfully!"
#: ``this.alertService.toastErrorMessageAlert({ title: response?.message || "Failed to
#: delete beneficiary." });`` and, from the error branch, the "Please try again." variant.
DELETE_FAILED_TOAST = "Failed to delete beneficiary"
#: ``this.alertService.warningDialogWithTitle(msg, "Unable to Add Beneficiary");``
ADD_FAILED_DIALOG_TITLE = "Unable to Add Beneficiary"
#: ``ɵɵtext(2, "No beneficiaries found.");``
EMPTY_TEXT = "No beneficiaries found."

#: The IBAN field's placeholder when nothing has been validated yet, on BOTH the read-only
#: Bank Name and Beneficiary Name fields:
#: ``ctx_r1.bankName || "Auto-filled after IBAN validation"``
NOT_YET_FILLED = "Auto-filled after IBAN validation"

# --------------------------------------------------------------- protected real data
#
# Two beneficiaries on this account are real. They are named here so that a bug in
# testdata.MARKER, or a caller passing the wrong string, still cannot reach them: these are
# checked against what the DOM says at delete time, not against the caller's argument.

#: Exact rendered names, compared case-insensitively.
PROTECTED_NAMES = ("mira", "dana")

#: The masked account tails the portal renders for them, from ``getAccountDisplay``. This
#: is the stronger of the two locks: it is read off the row itself, so it keeps protecting
#: the real payees even if someone renames one to something carrying the test marker.
PROTECTED_ACCOUNTS = ("**8002", "**8101")


class ProtectedBeneficiary(RuntimeError):
    """Raised when a test asks to delete something it is not allowed to delete.

    A ``RuntimeError`` rather than an ``AssertionError``, following ``SessionExpired``: this
    is the framework declining to act, not a statement about the product. It should crash
    the test loudly and must never be mistaken for a defect the portal has.
    """


def sanitize_iban(value: str) -> str:
    """The IBAN as the field will actually hold it.

    The modal attaches a raw input listener that rewrites the box on every keystroke:
    ``this.attachSanitizer(this.ibanInputRef?.nativeElement, /[^a-zA-Z0-9]/g, ...)``.
    Spaces and dashes are removed, so a grouped IBAN is accepted and silently compacted.
    """
    return re.sub(r"[^a-zA-Z0-9]", "", value or "")


def sanitize_name(value: str) -> str:
    """The beneficiary name as the field will actually hold it.

    ``this.attachSanitizer(this.confirmNameInputRef?.nativeElement, /[^a-zA-Z0-9 ]/g, ...)``
    -- letters, digits and spaces only. This matters more than it looks: the suite's own
    generated names carry a run stamp like ``0930-1412``, and the hyphen is stripped. A test
    that types ``auto Payee 0930-1412`` and then looks for that row by name finds nothing,
    because the portal stored ``auto Payee 09301412``. Use the value this returns when
    searching the list afterwards -- :meth:`BeneficiariesPage.add_beneficiary` does.
    """
    return re.sub(r"[^a-zA-Z0-9 ]", "", value or "")


def _flat(value: str) -> str:
    return " ".join((value or "").split())


# Reads every row in one round trip, taking the name and the bank line from their own
# elements. Scoped to ``.manage-beneficiaries-page`` on purpose: ``.beneficiary-row`` is
# also rendered by create-payout, payout-success-summary and the processing dialog, and an
# unscoped read would silently mix three screens' rows together.
_ROWS_JS = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => {
    const r = e.getBoundingClientRect();
    return !!(r.width && r.height) && getComputedStyle(e).visibility !== 'hidden';
  };
  const page = document.querySelector('.manage-beneficiaries-page');
  if (!page) return null;
  const rows = Array.from(page.querySelectorAll('.beneficiaries-list .beneficiary-row'))
    .filter(vis);
  return rows.map((row, index) => {
    const nameEl = row.querySelector('.beneficiary-name');
    const bankEl = row.querySelector('.beneficiary-bank');
    const iconEl = row.querySelector('.bank-icon img');
    const trash  = row.querySelector('button.btn-delete');
    return {
      index: index,
      name: t(nameEl ? nameEl.innerText : ''),
      bankLine: t(bankEl ? bankEl.innerText : ''),
      icon: iconEl ? (iconEl.getAttribute('src') || '') : '',
      deletable: !!trash,
      deleteVisible: !!trash && vis(trash),
      deleteTitle: trash ? (trash.getAttribute('title') || '') : '',
      raw: t(row.innerText),
    };
  });
}
"""

# What the screen is, when a wait for a row runs out of time. The distinction that matters
# is the one the template makes: the empty state is gated on ``!isLoading &&
# beneficiaries.length === 0``, and there is NO spinner anywhere in this component. So
# "no rows and no empty state" means the request has not come back yet -- a fact that is
# otherwise invisible, and that would be reported as an empty list.
_STATE_JS = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const page = document.querySelector('.manage-beneficiaries-page');
  if (!page) return {screen: false};
  const rows = page.querySelectorAll('.beneficiaries-list .beneficiary-row').length;
  const empty = !!page.querySelector('.empty-state');
  return {
    screen: true,
    rows: rows,
    empty: empty,
    loading: rows === 0 && !empty,
    canAdd: !!page.querySelector('.header-right button.btn-add'),
    canExport: !!page.querySelector('.header-right button.btn-list'),
    deletable: page.querySelectorAll('.beneficiary-row button.btn-delete').length,
    title: t((page.querySelector('h1.page-title') || {}).innerText || ''),
  };
}
"""

# The confirmation dialog, and the one button inside it we are willing to press.
#
# This is deliberately read rather than selected. ``AlertService`` itself is not in the
# page bundle -- it is imported from a vendor chunk -- so the dialog's markup could not be
# quoted. What the bundle DOES prove is that the portal uses SweetAlert2
# (``require_sweetalert2_all()``, and a direct ``.fire({title, text, icon,
# confirmButtonText, ...})`` in DynamicQrCodeComponent) and also opens MatDialog alerts with
# ``panelClass: "alert-dialog-panel"``. Rather than bet on which one ``confirmationDialog``
# uses, this searches both families, proves the dialog is the right one by its TEXT -- which
# IS quoted -- and marks the single button it intends to press so that the click lands on
# exactly the element this read described.
_CONFIRM_JS = r"""
(wanted) => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => {
    const r = e.getBoundingClientRect();
    return !!(r.width && r.height) && getComputedStyle(e).visibility !== 'hidden';
  };
  document.querySelectorAll('[data-p10-confirm-btn]')
    .forEach(e => e.removeAttribute('data-p10-confirm-btn'));

  const panels = Array.from(document.querySelectorAll(
      '.swal2-popup, mat-dialog-container, .cdk-dialog-container, .mat-mdc-dialog-container,'
    + '[role=alertdialog], [role=dialog], .alert-dialog-panel, .modal-content'))
    .filter(vis)
    // Never mistake the Add Beneficiary modal for a confirmation: it is a MatDialog too.
    .filter(e => !e.querySelector('app-add-beneficiary-modal')
              && !e.closest('app-add-beneficiary-modal')
              && !e.querySelector("input[placeholder='Enter IBAN']"));
  if (!panels.length) return {present: false};

  // The innermost panel: SweetAlert2 nests popup inside container, and MatDialog nests a
  // surface inside a container. Taking an outer one would widen what "the dialog says" is.
  const dialog = panels.filter(p => !panels.some(o => o !== p && p.contains(o)))[0];
  const text = t(dialog.innerText);
  const buttons = Array.from(dialog.querySelectorAll(
      'button, [role=button], .swal2-confirm, .swal2-cancel, .swal2-deny'))
    .filter(vis)
    .map(b => ({el: b, label: t(b.innerText)}))
    .filter(b => b.label);

  let marked = null;
  if (wanted) {
    const hit = buttons.find(b => b.label.toLowerCase() === wanted.toLowerCase());
    if (hit) { hit.el.setAttribute('data-p10-confirm-btn', '1'); marked = hit.label; }
  }
  return {
    present: true,
    text: text.slice(0, 600),
    buttons: buttons.map(b => b.label),
    marked: marked,
    className: (dialog.className || '').toString().slice(0, 120),
    tag: dialog.tagName.toLowerCase(),
  };
}
"""

# Transient confirmations. Read by WHERE they render, not by what they say, for the reason
# refund_page learned the hard way: text that looks like a success message is also sitting
# in the list behind the toast.
_MESSAGE_JS = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => {
    const r = e.getBoundingClientRect();
    return !!(r.width && r.height) && getComputedStyle(e).visibility !== 'hidden';
  };
  const scopes = Array.from(document.querySelectorAll(
      '.swal2-container, .swal2-popup, .colored-toast, .toast, .toast-container,'
    + ' mat-snack-bar-container, .snackbar, .alert-dialog-panel, [role=alert],'
    + ' [role=alertdialog], [role=status]'))
    .filter(vis)
    .filter(e => !e.querySelector('app-add-beneficiary-modal'));
  const out = [];
  for (const scope of scopes) {
    const text = t(scope.innerText);
    if (text) out.push(text.slice(0, 300));
  }
  return out;
}
"""


class BeneficiariesPage(BasePage):
    """``#/payout/manage-beneficiaries`` -- the saved payees, and the form that adds one."""

    name = "Beneficiaries"
    route = "/payout/manage-beneficiaries"

    # ---------------------------------------------------------------- the screen
    #
    # consts[0]  [1, "manage-beneficiaries-page"]
    # consts[9]  [1, "page-title"]                  -> h1, text "Manage Beneficiaries"
    # consts[10] [1, "header-right"]
    # consts[19] [1, "btn-add", 3, "click"]         -> span.btn-text "Add Beneficiary"
    # consts[26] [1, "btn-list", 3, "click"]        -> span.btn-text "List of Beneficiaries"
    # consts[13] [1, "beneficiaries-card"]
    # consts[15] [1, "card-title"]                  -> "Beneficiaries"
    # consts[16] [1, "beneficiaries-list"]
    # consts[43] [1, "empty-state"]                 -> <p>No beneficiaries found.</p>
    ROOT = ".manage-beneficiaries-page"
    TITLE = ".manage-beneficiaries-page h1.page-title"
    CARD = ".manage-beneficiaries-page .beneficiaries-card"
    CARD_TITLE = ".manage-beneficiaries-page .beneficiaries-card .card-title"
    LIST = ".manage-beneficiaries-page .beneficiaries-list"
    EMPTY_STATE = ".manage-beneficiaries-page .empty-state"

    #: Scoped to the header. The modal's submit button carries the same class.
    ADD_BENEFICIARY = ".manage-beneficiaries-page .header-right button.btn-add"
    #: Not a tab. ``downloadBeneficiaries()`` -> ``exportService.exportToXLSX(...)``.
    EXPORT_XLSX = ".manage-beneficiaries-page .header-right button.btn-list"

    # ------------------------------------------------------------------ the rows
    #
    # consts[32] [1, "beneficiary-row"]
    # consts[37] [1, "beneficiary-name"]   {{ b.beneficiaryName || b.accountHolderName }}
    # consts[38] [1, "beneficiary-bank"]   "{{b.bankName}} ending with {{getAccountDisplay(b)}}"
    # consts[40] ["title", "Delete beneficiary", 1, "btn-delete", 3, "click"]
    ROW = ".manage-beneficiaries-page .beneficiaries-list .beneficiary-row"
    ROW_NAME = "span.beneficiary-name"
    ROW_BANK = "span.beneficiary-bank"
    #: ``button.btn-delete[title="Delete beneficiary"]`` occurs exactly twice in the whole
    #: bundle, both times in this component's consts array. It cannot match another screen.
    ROW_DELETE = "button.btn-delete[title='Delete beneficiary']"

    # ------------------------------------------------------- the Add Beneficiary modal
    #
    # Opened with ``this.dialog.open(AddBeneficiaryModalComponent, { panelClass:
    # "payout-modal-panel", disableClose: false })``. The component's own element tag is the
    # most stable scope available -- more so than the panel class, which is shared with the
    # other payout modals.
    MODAL = "app-add-beneficiary-modal"
    MODAL_BODY = "app-add-beneficiary-modal .modal-container"
    MODAL_TITLE = "app-add-beneficiary-modal h2.modal-title"      # "Add Beneficiary"

    #: consts[9]  ["type","text","placeholder","Enter IBAN",1,"field-input",3,"blur","disabled"]
    IBAN_INPUT = "app-add-beneficiary-modal input.field-input[placeholder='Enter IBAN']"
    #: consts[12] [1, "field-error-text"] -- sibling of the field wrapper, holds ``ibanError``
    IBAN_ERROR = "app-add-beneficiary-modal p.field-error-text"
    #: consts[29] [1, "field-icon", "valid-icon"] -- the green tick, ``*ngIf="ibanValid && !isValidatingIban"``
    IBAN_VALID_TICK = "app-add-beneficiary-modal .field-icon.valid-icon"
    #: consts[28] [1, "fa", "fa-spinner", "fa-spin"] -- ``*ngIf="isValidatingIban"``
    IBAN_SPINNER = "app-add-beneficiary-modal .field-icon i.fa-spinner"

    #: consts[16] ["type","text","placeholder","Enter beneficiary name as per bank records",...]
    CONFIRM_NAME_INPUT = (
        "app-add-beneficiary-modal "
        "input.field-input[placeholder='Enter beneficiary name as per bank records']"
    )

    #: The manual-bank path, shown only when the validate call answers
    #: ``manualBankSelectionRequired === true``. consts[33]/[34]/[39]/[40].
    BANK_DROPDOWN = "app-add-beneficiary-modal .field-wrapper.select-wrapper .custom-dropdown"
    BANK_DROPDOWN_DISPLAY = "app-add-beneficiary-modal .dropdown-display"
    BANK_OPTION = "app-add-beneficiary-modal .dropdown-options .dropdown-option"

    #: consts[17]/[18]/[19]/[20]. NOTE the CSS: ``.checkbox-wrapper input[type=checkbox]
    #: { display: none; }``. The real input cannot be clicked or checked -- the label is.
    CONFIRM_CHECKBOX = "app-add-beneficiary-modal .confirm-row input[type=checkbox]"
    CONFIRM_CHECKBOX_LABEL = "app-add-beneficiary-modal label.checkbox-wrapper"
    CONFIRM_TEXT = "app-add-beneficiary-modal span.confirm-text"

    #: consts[24] [1,"btn-add",3,"click","disabled"] -- scoped, because the header button
    #: carries the same class and is still in the DOM behind the modal.
    MODAL_SUBMIT = "app-add-beneficiary-modal .modal-buttons button.btn-add"
    #: consts[26] [1, "btn-close-text", 3, "click"] -- text "Close"
    MODAL_CLOSE = "app-add-beneficiary-modal button.btn-close-text"

    # ================================================================== readiness

    def open(self) -> "BeneficiariesPage":
        self.page.goto(settings.route(self.route))
        return self.wait_ready()

    def wait_ready(self, timeout: float = 40_000) -> "BeneficiariesPage":
        """Wait until the list has resolved into rows or into its empty state.

        Waiting for the card alone would be too weak. This component renders no spinner at
        all -- ``isLoading`` gates only the empty state -- so the card is on screen with an
        empty list for the whole of the fetch, and a read taken then reports "no
        beneficiaries" with total confidence. The wait therefore ends on the list having
        actually resolved, which is the only moment a read of it means anything.
        """
        self.wait_visible(self.CARD, timeout=timeout,
                          what="the Beneficiaries card on Manage Beneficiaries")
        self.settle()
        self.wait_visible(f"{self.ROW}, {self.EMPTY_STATE}", timeout=timeout,
                          what="a beneficiary row, or the 'No beneficiaries found.' "
                               "empty state")
        return self

    def is_loaded(self) -> bool:
        return self.is_visible(self.CARD, timeout=15_000)

    def state(self) -> dict:
        """What the screen currently is: rows, empty, still loading, what is permitted."""
        return self.page.evaluate(_STATE_JS) or {"screen": False}

    def is_still_loading(self) -> bool:
        return bool(self.state().get("loading"))

    # ------------------------------------------------------------- entitlements

    def can_add(self) -> bool:
        """Whether this user may add. ``*ngIf="canManage"`` on the header button.

        Absence is a permission fact, not a missing element:
        ``canManage = menuService.hasAction(MENU_SECTIONS.manageBeneficiaries,
        "add beneficiary")``.
        """
        return self.is_visible(self.ADD_BENEFICIARY, timeout=5_000)

    def can_export(self) -> bool:
        """``canExport = ...hasAction(MENU_SECTIONS.manageBeneficiaries, "export")``."""
        return self.is_visible(self.EXPORT_XLSX, timeout=5_000)

    def can_delete(self) -> bool:
        """Whether any row offers a trash icon.

        ``canDelete = ...hasAction(MENU_SECTIONS.manageBeneficiaries, "delete")`` gates
        every row's button at once, so one row answers for all of them.
        """
        return bool(self.state().get("deletable"))

    # ==================================================================== reading

    def beneficiaries(self) -> list[dict]:
        """Each saved payee, with its name and bank taken from their own elements.

        ``{'name', 'bank', 'account', 'bankLine', 'deletable', 'index', 'raw'}``.

        ``account`` is the masked tail the portal renders, e.g. ``**8002``. The portal
        builds it in ``getAccountDisplay``: the masked account number if the API sent one,
        otherwise ``"**" + iban.slice(-4)`` when the IBAN is at least 23 characters, and an
        empty string when it has neither -- so an empty ``account`` is a real state, not a
        parsing failure.
        """
        rows = self.page.evaluate(_ROWS_JS)
        if rows is None:
            raise AssertionError(self.explain("the Manage Beneficiaries screen itself"))
        out = []
        for row in rows:
            bank_line = row.get("bankLine") or ""
            match = re.match(r"^(?P<bank>.*?)\s*ending with\s*(?P<account>\S*)\s*$",
                             bank_line, re.I)
            out.append({
                "index": row.get("index"),
                "name": _flat(row.get("name")),
                "bank": _flat(match.group("bank")) if match else _flat(bank_line),
                "account": (match.group("account") if match else "").strip(),
                "bankLine": _flat(bank_line),
                "deletable": bool(row.get("deletable")),
                "raw": _flat(row.get("raw")),
            })
        return out

    def names(self) -> list[str]:
        return [b["name"] for b in self.beneficiaries()]

    def count(self) -> int:
        return len(self.beneficiaries())

    def find(self, name: str) -> dict | None:
        """The one row whose rendered name is exactly ``name``, or None."""
        wanted = _flat(name)
        for row in self.beneficiaries():
            if row["name"] == wanted:
                return row
        return None

    def has(self, name: str) -> bool:
        return self.find(name) is not None

    def ours(self) -> list[dict]:
        """Only the rows this suite created -- the only rows anything may delete."""
        return [b for b in self.beneficiaries() if self._is_removable(b)[0]]

    def masked_accounts(self) -> list[str]:
        return [b["account"] for b in self.beneficiaries() if b["account"]]

    def is_empty(self) -> bool:
        return self.is_visible(self.EMPTY_STATE, timeout=3_000)

    def empty_text(self) -> str:
        return self.text_of(self.EMPTY_STATE) if self.is_empty() else ""

    # ===================================================== the Add Beneficiary modal

    def open_add_form(self) -> "BeneficiariesPage":
        """Open the modal. Opening saves nothing; only :meth:`submit_add` does."""
        if not self.can_add():
            raise AssertionError(
                "There is no Add Beneficiary button on this screen. It is rendered only "
                "when the signed-in user holds the 'add beneficiary' action on Manage "
                "Beneficiaries, so this is an entitlement, not a missing element."
            )
        self.narrate("Opening Add Beneficiary")
        self.click(self.ADD_BENEFICIARY)
        self.wait_visible(self.IBAN_INPUT, timeout=20_000,
                          what="the IBAN field in the Add Beneficiary modal")
        return self.settle()

    def add_form_is_open(self) -> bool:
        return self.is_visible(self.MODAL_BODY, timeout=3_000)

    def close_add_form(self) -> "BeneficiariesPage":
        """Dismiss the modal without saving.

        ``onClose()`` closes with ``{success: false}``, so the parent shows no toast and
        reloads nothing. Falls back to Escape because the dialog is opened with
        ``disableClose: false`` and will take it.
        """
        if not self.add_form_is_open():
            return self
        self.narrate("Closing Add Beneficiary without saving")
        try:
            self.click(self.MODAL_CLOSE, timeout=8_000)
        except Exception:
            self.press("Escape")
        self.page.locator(self.MODAL).first.wait_for(state="detached", timeout=15_000)
        return self.settle()

    # -------------------------------------------------------------------- IBAN

    def enter_iban(self, value: str) -> "BeneficiariesPage":
        """Type an IBAN, and prove the field holds what was intended.

        Two portal behaviours make the verification worth its cost:

        * the field rewrites itself on every keystroke
          (``sanitized = raw.replace(/[^a-zA-Z0-9]/g, "")``), so what was typed and what the
          component holds are not always the same string;
        * the component fires the validate call by itself the moment the sanitized value
          reaches exactly 23 characters -- ``if (val.length === 23 && !this.isValidatingIban)
          this.validateIban()`` -- and sets ``input.disabled`` while that is in flight.

        A mismatch raises rather than quietly asking the portal about a string nobody chose.
        A live Selenium run once validated ``AE460090000000123456780``, the tail of one IBAN
        spliced onto the head of another, and would have reported the answer as a defect.
        """
        expected = sanitize_iban(value)
        self.narrate(f"Entering IBAN {expected}")
        self.type_text(self.IBAN_INPUT, value)
        actual = self.first_visible(self.IBAN_INPUT).input_value() or ""
        if actual != expected:
            raise AssertionError(
                f"The IBAN field holds {actual!r} but {expected!r} was intended "
                f"(typed {value!r}). The portal strips everything outside [a-zA-Z0-9] as "
                "you type; either that stripping did something unexpected or the field was "
                "not empty first. Refusing to continue -- a test that asks the wrong "
                "question still answers it convincingly."
            )
        return self

    def iban_value(self) -> str:
        return self.first_visible(self.IBAN_INPUT).input_value() or ""

    def trigger_iban_validation(self) -> "BeneficiariesPage":
        """Force the validate call for an IBAN that is not 23 characters long.

        The auto-trigger only fires at exactly 23 (a UAE IBAN's length). The field's
        ``(blur)`` handler calls ``validateIban()`` regardless of length, guarded only by
        ``if (!iban) return`` -- so blurring is how a test asks the portal about a short,
        long or foreign IBAN.
        """
        self.first_visible(self.IBAN_INPUT).blur()
        return self

    def wait_iban_verdict(self, timeout: float = 30_000) -> dict:
        """Wait for the validate call to land, then report what the form decided.

        Returns ``{'value', 'valid', 'error', 'bank', 'beneficiary_name',
        'manual_bank_required', 'banks', 'validating'}``.

        The three outcomes are distinguishable in the DOM because the template renders one
        of them each time: a green tick (``*ngIf="ibanValid && !isValidatingIban"``), an
        error paragraph (``*ngIf="ibanError"``), or -- when the IBAN resolved but the bank
        did not -- the manual bank dropdown (``*ngIf="manualBankSelectionRequired"``).
        """
        deadline = time.monotonic() + timeout / 1000.0
        verdict = self.iban_verdict()
        while time.monotonic() < deadline:
            verdict = self.iban_verdict()
            if not verdict["validating"] and (verdict["valid"] or verdict["error"]):
                return verdict
            time.sleep(0.25)
        return verdict

    def iban_verdict(self) -> dict:
        """What the form thinks of the IBAN right now, without waiting."""
        return self.page.evaluate(
            r"""
            () => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const m = document.querySelector('app-add-beneficiary-modal');
              if (!m) return null;
              const iban = m.querySelector("input[placeholder='Enter IBAN']");
              const err  = m.querySelector('p.field-error-text');
              const tick = m.querySelector('.field-icon.valid-icon');
              const spin = m.querySelector('.field-icon i.fa-spinner');
              const groups = Array.from(m.querySelectorAll('.field-group'));
              const readText = label => {
                const g = groups.find(x => {
                  const l = x.querySelector('label.field-label');
                  return l && t(l.innerText) === label;
                });
                if (!g) return '';
                const span = g.querySelector('.readonly-text, .dropdown-display');
                return span ? t(span.innerText) : '';
              };
              const manual = !!m.querySelector('.field-wrapper.select-wrapper');
              return {
                value: iban ? iban.value : '',
                valid: !!tick,
                error: err ? t(err.innerText) : '',
                validating: !!spin || (iban ? iban.disabled : false),
                bank: readText('Bank Name'),
                beneficiary_name: readText('Beneficiary Name'),
                manual_bank_required: manual,
                banks: Array.from(m.querySelectorAll('.dropdown-options .dropdown-option'))
                         .map(e => t(e.innerText)),
              };
            }
            """
        ) or {"value": "", "valid": False, "error": "", "validating": False,
              "bank": "", "beneficiary_name": "", "manual_bank_required": False,
              "banks": []}

    def iban_is_valid(self) -> bool:
        return bool(self.iban_verdict()["valid"])

    def iban_error(self) -> str:
        """The message under the IBAN field, e.g. the component's own fallback
        "IBAN is invalid. Please check and try again." or whatever the server sent."""
        return self.iban_verdict()["error"]

    def bank_name(self) -> str:
        """The Bank Name field's text.

        ``"Auto-filled after IBAN validation"`` when nothing has resolved yet -- compare
        against :data:`NOT_YET_FILLED` rather than testing for emptiness, because the
        placeholder is real text in a span, not an input placeholder.
        """
        return self.iban_verdict()["bank"]

    def resolved_beneficiary_name(self) -> str:
        """The name the bank returned for this IBAN, read from the read-only field.

        Worth knowing that this field cannot be interacted with at all:
        ``.field-wrapper.readonly-field { pointer-events: none; }``. It is readable and
        nothing more.
        """
        return self.iban_verdict()["beneficiary_name"]

    # --------------------------------------------------------- manual bank choice

    def manual_bank_required(self) -> bool:
        """Whether the portal could not resolve the bank and is asking for one.

        ``data?.manualBankSelectionRequired === true`` on the validate response. The IBAN is
        still treated as valid in this branch; the form simply cannot submit until a bank is
        chosen (``canAdd`` includes ``(!manualBankSelectionRequired || selectedBankId != null)``).
        """
        return self.iban_verdict()["manual_bank_required"]

    def bank_options(self) -> list[str]:
        if not self.is_visible(self.BANK_DROPDOWN, timeout=2_000):
            return []
        if not self.is_visible(self.BANK_OPTION, timeout=1_000):
            self.click(self.BANK_DROPDOWN)
        return self.texts_of(self.BANK_OPTION)

    def select_bank(self, name: str) -> "BeneficiariesPage":
        if not self.is_visible(self.BANK_OPTION, timeout=1_000):
            self.click(self.BANK_DROPDOWN)
        self.narrate(f"Choosing bank: {name}")
        option = self.page.locator(
            f"{self.BANK_OPTION}:text-is({self._quoted(name)})").first
        option.click(timeout=10_000)
        return self.settle()

    # -------------------------------------------------------------- confirmation

    def enter_confirm_name(self, value: str) -> str:
        """Type the beneficiary name, and return the value the field actually kept.

        The return value is the point of this method. The field strips everything outside
        ``[a-zA-Z0-9 ]``, so ``auto Payee 0930-1412`` becomes ``auto Payee 09301412`` and a
        test that later searches the list for what it typed finds nothing at all. Callers
        should carry this string forward, not the one they passed in.
        """
        expected = sanitize_name(value)
        self.narrate(f"Entering beneficiary name: {expected}")
        self.type_text(self.CONFIRM_NAME_INPUT, value)
        actual = self.first_visible(self.CONFIRM_NAME_INPUT).input_value() or ""
        if actual != expected:
            raise AssertionError(
                f"The beneficiary name field holds {actual!r} but {expected!r} was "
                f"intended (typed {value!r}). The portal keeps only letters, digits and "
                "spaces. Refusing to continue with a name neither the test nor the portal "
                "chose."
            )
        return actual

    def confirm_name_value(self) -> str:
        return self.first_visible(self.CONFIRM_NAME_INPUT).input_value() or ""

    def tick_confirmation(self) -> "BeneficiariesPage":
        """Tick "I confirm that the beneficiary name is as per the bank records."

        The label is clicked, not the input. The component's own CSS reads
        ``.checkbox-wrapper input[type=checkbox] { display: none; }`` -- the real control is
        invisible, so ``check()`` on it fails as un-actionable and a click on it never
        lands. The visible tick is ``span.checkbox-custom``, drawn by the sibling selector
        ``input:checked + .checkbox-custom``.

        The input is also ``[disabled]="!ibanValid"``, and a label click cannot toggle a
        disabled input, so this checks the precondition first and says which one failed.
        """
        if not self.iban_is_valid():
            raise AssertionError(
                "The confirmation checkbox is disabled until the IBAN validates "
                "([disabled]=\"!ibanValid\"), so ticking it now would silently do nothing. "
                f"The IBAN field currently reports: {self.iban_verdict()!r}"
            )
        self.narrate("Confirming the name is as per bank records")
        self.click(self.CONFIRM_CHECKBOX_LABEL)
        if not self.confirmation_ticked():
            raise AssertionError(
                "Clicking the confirmation label did not tick the checkbox. The real input "
                "is display:none and is toggled by the label, so this means either the "
                "label/input pairing changed or the input is still disabled."
            )
        return self

    def confirmation_ticked(self) -> bool:
        """Read the hidden input's own state, not the drawn box.

        ``is_checked()`` is avoided because the input is ``display: none``; this asks the
        element directly.
        """
        return bool(self.page.evaluate(
            """() => {
                 const el = document.querySelector(
                   'app-add-beneficiary-modal .confirm-row input[type=checkbox]');
                 return !!(el && el.checked);
               }"""))

    # -------------------------------------------------------------------- submit

    def add_enabled(self) -> bool:
        """Whether the modal's Add button is pressable.

        Mirrors ``get canAdd()``: ``ibanValid && confirmBeneficiaryName.trim() &&
        isConfirmed && (!manualBankSelectionRequired || selectedBankId != null) &&
        !isSubmitting``.
        """
        if not self.is_visible(self.MODAL_SUBMIT, timeout=3_000):
            return False
        return self.first_visible(self.MODAL_SUBMIT).is_enabled()

    def why_add_disabled(self) -> str:
        """Which of ``canAdd``'s conditions are false, in words. Empty if none are.

        Exists because the alternative is a failure message that asserts the form is
        complete while the form disagrees, and leaves whoever reads it to open the portal by
        hand and find out which of four things went wrong.
        """
        state = self.page.evaluate(
            r"""() => {
                 const m = document.querySelector('app-add-beneficiary-modal');
                 if (!m) return null;
                 const t = s => (s || '').replace(/\s+/g, ' ').trim();
                 const name = m.querySelector(
                   "input[placeholder='Enter beneficiary name as per bank records']");
                 const box = m.querySelector('.confirm-row input[type=checkbox]');
                 const tick = m.querySelector('.field-icon.valid-icon');
                 const spin = m.querySelector('.field-icon i.fa-spinner');
                 const err = m.querySelector('p.field-error-text');
                 const drop = m.querySelector('.field-wrapper.select-wrapper');
                 const shown = m.querySelector('.dropdown-display');
                 const btn = m.querySelector('.modal-buttons button.btn-add');
                 return {
                   iban_valid: !!tick, validating: !!spin,
                   iban_error: err ? t(err.innerText) : '',
                   name: name ? name.value : null,
                   ticked: box ? !!box.checked : null,
                   box_disabled: box ? !!box.disabled : null,
                   bank_asked: !!drop,
                   bank_shown: shown ? t(shown.innerText) : '',
                   btn_text: btn ? t(btn.innerText) : '',
                   disabled: btn ? !!btn.disabled : null,
                 };
               }""")
        if state is None:
            return "the Add Beneficiary modal is not on screen at all"

        reasons = []
        if state["validating"]:
            reasons.append("the IBAN is still being validated (the spinner is showing)")
        elif not state["iban_valid"]:
            reasons.append(
                "the IBAN has not validated -- there is no green tick"
                + (f" and the field says {state['iban_error']!r}"
                   if state["iban_error"] else ""))
        if not (state["name"] or "").strip():
            reasons.append("the beneficiary name field is empty")
        if not state["ticked"]:
            reasons.append(
                "the confirmation box is not ticked"
                + (" (and the input is disabled, which happens while the IBAN is invalid)"
                   if state["box_disabled"] else ""))
        if state["bank_asked"] and not state["bank_shown"]:
            reasons.append(
                "the portal could not resolve a bank from this IBAN and is asking for one "
                "to be chosen (manualBankSelectionRequired), and none has been")
        if (state["btn_text"] or "").lower() not in ("add", ""):
            reasons.append(f"the button reads {state['btn_text']!r}, so the form is "
                           "probably mid-submit (isSubmitting)")
        if not reasons:
            return (
                "none of canAdd's conditions look false from the DOM, which means the "
                "button was read before Angular re-rendered it. Current state: "
                f"{state}")
        return "; ".join(reasons)

    def wait_add_enabled(self, timeout: float = 10_000) -> bool:
        """Wait for the Add button to become pressable, and say whether it did.

        Angular re-renders the button after the model changes, so reading it on the very
        next statement reads the value it held before. This polls instead. It deliberately
        returns a bool rather than raising: the caller knows what its own failure means, and
        why_add_disabled() is there to explain it.
        """
        return bool(self.wait_for(
            lambda: self.add_enabled() or None, timeout=timeout, poll=100,
            what="the Add button in the Add Beneficiary form to become pressable"))

    def submit_add(self, timeout: float = 45_000) -> dict:
        """Press Add and wait for the outcome, whichever it is.

        The two outcomes look completely different, which is what makes this worth waiting
        for properly rather than sleeping:

        * success -- ``dialogRef.close({success: true})``, so the modal element leaves the
          DOM and the parent raises the "Beneficiary added successfully!" toast and reloads
          the list;
        * failure -- ``alertService.warningDialogWithTitle(msg, "Unable to Add
          Beneficiary")``, so the modal **stays open** with a dialog over it.

        Returns ``{'success', 'message', 'modal_open'}``.
        """
        if not self.wait_add_enabled():
            raise AssertionError(
                "The Add button is disabled, so pressing it would prove nothing.\n"
                f"  what is holding it: {self.why_add_disabled()}"
            )
        self.narrate("Adding the beneficiary")
        self.click(self.MODAL_SUBMIT)

        deadline = time.monotonic() + timeout / 1000.0
        message = ""
        while time.monotonic() < deadline:
            if not message:
                message = self._first_message()
            if not self.add_form_is_open():
                self.settle()
                return {"success": True,
                        "message": message or self._first_message(),
                        "modal_open": False}
            dialog = self.page.evaluate(_CONFIRM_JS, None) or {"present": False}
            if dialog.get("present") and ADD_FAILED_DIALOG_TITLE.lower() in (
                    dialog.get("text") or "").lower():
                return {"success": False, "message": _flat(dialog.get("text")),
                        "modal_open": True}
            time.sleep(0.3)

        return {"success": False,
                "message": message or "the portal neither closed the form nor explained why",
                "modal_open": self.add_form_is_open()}

    def add_beneficiary(self, iban: str, name: str,
                        bank: str | None = None) -> dict:
        """The whole happy path, refusing to create anything unmarked.

        Returns ``{'success', 'name', 'iban', 'message', 'bank', 'resolved_name'}`` where
        ``name`` is the name the portal actually stored -- the sanitized one. Use that to
        find the row afterwards.

        The marker check is here, not only on delete, and that is the point: a beneficiary
        this suite creates without ``auto`` in its name can never afterwards be cleaned up
        by :meth:`delete_beneficiary`, which would leave real-looking litter in a shared
        environment. Refusing to create it is cheaper than explaining it later.
        """
        stored = sanitize_name(name)
        if not is_ours(stored):
            raise ProtectedBeneficiary(
                f"Refusing to create a beneficiary named {stored!r}: it does not carry the "
                "test-data marker, so nothing would ever be able to clean it up again. "
                "Use framework.testdata.person_name() or another name containing 'auto'. "
                f"(Note that the portal strips punctuation, so {name!r} would be stored as "
                f"{stored!r}.)"
            )

        self.open_add_form()
        self.enter_iban(iban)
        verdict = self.wait_iban_verdict()
        if not verdict["valid"]:
            self.close_add_form()
            return {"success": False, "name": stored, "iban": sanitize_iban(iban),
                    "message": verdict["error"] or "the IBAN was not accepted",
                    "bank": "", "resolved_name": ""}

        if verdict["manual_bank_required"]:
            if not bank:
                options = self.bank_options()
                self.close_add_form()
                raise AssertionError(
                    "The portal could not resolve a bank from this IBAN and is asking for "
                    "one (manualBankSelectionRequired), but no bank was passed. Offered: "
                    f"{options}"
                )
            self.select_bank(bank)

        stored = self.enter_confirm_name(name)
        self.tick_confirmation()
        result = self.submit_add()
        if result["success"]:
            self.wait_ready()
        return {"success": result["success"], "name": stored,
                "iban": sanitize_iban(iban), "message": result["message"],
                "bank": verdict["bank"], "resolved_name": verdict["beneficiary_name"]}

    # ======================================================== deleting, carefully

    def _is_removable(self, row: dict) -> tuple[bool, str]:
        """Whether this row may be deleted, and if not, why not.

        Four independent locks, three of which read the DOM rather than the caller:

        1. the rendered name must carry the test-data marker (``is_ours``);
        2. the rendered name must not be one of the account owner's real payees;
        3. the rendered masked account must not be one of the real payees' accounts --
           this is the lock that still holds if someone renames a real beneficiary to
           something containing ``auto``;
        4. the row must actually offer a trash icon.
        """
        name = _flat(row.get("name"))
        account = (row.get("account") or "").strip()

        if account and account in PROTECTED_ACCOUNTS:
            return False, (
                f"the account it pays into ({account}) is one of the account owner's real "
                "beneficiaries. This check reads the row itself, so renaming it changes "
                "nothing."
            )
        if name.lower() in PROTECTED_NAMES:
            return False, (
                f"{name!r} is one of the account owner's real beneficiaries, named "
                "explicitly in this page object's protected list."
            )
        if not is_ours(name):
            return False, (
                f"{name!r} does not carry the test-data marker, so nothing here can show "
                "this suite created it. Only beneficiaries a test made may be removed."
            )
        if not row.get("deletable"):
            return False, (
                "this row has no delete control. The trash icon is rendered only for users "
                "holding the 'delete' action on Manage Beneficiaries."
            )
        return True, ""

    def may_delete(self, name: str) -> tuple[bool, str]:
        """Ask, without acting, whether ``name`` could be deleted and why not.

        Useful in a test's own preconditions, and in cleanup code that should skip rather
        than explode on anything it does not own.
        """
        row = self.find(name)
        if row is None:
            return False, f"no beneficiary on screen is named exactly {name!r}"
        return self._is_removable(row)

    def _row_locator(self, name: str):
        """The one row carrying this exact name.

        Matched on ``span.beneficiary-name`` alone, not on the row's whole text: the bank
        line sits in the same row, and a substring match against the block would let a bank
        name or an account tail select a row a caller never asked for.
        """
        return self.page.locator(
            f"{self.ROW}:has({self.ROW_NAME}:text-is({self._quoted(name)}))")

    def delete_control_for(self, name: str):
        """That row's own trash icon, for a probe that wants to look and not press."""
        return self._row_locator(name).locator(self.ROW_DELETE).first

    def delete_beneficiary(self, name: str, timeout: float = 40_000) -> dict:
        """Delete one beneficiary this suite created. Refuses everything else.

        ``name`` is the rendered name, exactly. Deletion by index, by position or by
        "the last one" is deliberately not offered: every one of those can address a row
        the caller never looked at.

        The order of operations is the safety argument, so it is worth stating:

        1. the row is resolved by exact name, and there must be exactly one of it;
        2. :meth:`_is_removable` vets what the DOM says about that row -- marker, protected
           name, protected account, trash present;
        3. the name is read off the page again immediately before the click, so a list that
           re-rendered between the decision and the action cannot slip a different row
           underneath it;
        4. the trash pressed is the one *inside that row's locator*, never an indexed pick
           from a page-wide list;
        5. the confirmation dialog's text is compared against the wording quoted from the
           bundle, and anything else is dismissed rather than confirmed.

        Step 5 is a weaker guarantee than it looks and should not be relied on for identity:
        the dialog says "this beneficiary" and never names one, so it can confirm only that
        *a* delete is being asked about -- not *which*. All of the identity work is done by
        steps 1 to 4, before anything is pressed. That asymmetry is the reason this method
        is as long as it is.

        Returns ``{'deleted', 'name', 'message', 'remaining'}``.
        """
        wanted = _flat(name)
        row = self.find(wanted)
        if row is None:
            raise AssertionError(
                f"No beneficiary is named exactly {wanted!r}. On screen: {self.names()}"
            )
        allowed, reason = self._is_removable(row)
        if not allowed:
            raise ProtectedBeneficiary(
                f"Refusing to delete {wanted!r}: {reason}\n"
                f"  row       : {row['raw']}\n"
                "  Nothing was pressed. If this really is test data, give it a name "
                "carrying the marker when it is created; do not weaken this check."
            )

        locator = self._row_locator(wanted)
        matches = locator.count()
        if matches != 1:
            raise ProtectedBeneficiary(
                f"Refusing to delete {wanted!r}: {matches} rows carry that exact name, so "
                "there is no way to say which one was meant. Nothing was pressed."
            )

        # Step 3. The list reloads after any add or delete, so the row that was vetted a
        # moment ago is not necessarily the row that is there now.
        live = _flat(locator.locator(self.ROW_NAME).first.inner_text())
        if live != wanted:
            raise ProtectedBeneficiary(
                f"Refusing to delete: the row vetted as {wanted!r} now reads {live!r}. "
                "The list re-rendered between the decision and the click. Nothing was "
                "pressed; read the list again and retry."
            )

        self.narrate(f"Deleting beneficiary: {wanted}")
        locator.locator(self.ROW_DELETE).first.click(timeout=15_000)

        dialog = self._await_confirm(CONFIRM_DELETE_BUTTON)
        if not dialog.get("present"):
            raise AssertionError(
                f"The trash icon on {wanted!r} was pressed and no confirmation dialog "
                "appeared. The component calls alertService.confirmationDialog(...) before "
                "deleting, so either the dialog renders somewhere this page object does not "
                "look, or the delete went through unconfirmed. Check the list before "
                "running this again."
            )

        text = (dialog.get("text") or "")
        if not text and not dialog.get("buttons"):
            self.dismiss_confirm()
            raise AssertionError(
                f"The confirmation dialog for {wanted!r} appeared but never drew any text "
                "or buttons within the time allowed, so there was no way to check it was "
                "the right dialog. Nothing was confirmed. This is a timing failure rather "
                "than a wrong dialog: the check below is what distinguishes them."
            )
        if CONFIRM_DELETE_TITLE.lower() not in text.lower():
            self.dismiss_confirm()
            raise ProtectedBeneficiary(
                "Refusing to confirm: the dialog on screen does not say what the delete "
                f"confirmation says.\n  expected to contain: {CONFIRM_DELETE_TITLE!r}\n"
                f"  actually says      : {_flat(text)!r}\n"
                f"  its buttons        : {dialog.get('buttons')}\n"
                "It has been dismissed rather than confirmed."
            )
        if not dialog.get("marked"):
            self.dismiss_confirm()
            raise ProtectedBeneficiary(
                f"Refusing to confirm: the dialog has no button labelled "
                f"{CONFIRM_DELETE_BUTTON!r}. Its buttons are {dialog.get('buttons')}. "
                "Pressing a differently-named button would be a guess about what it does."
            )

        self.narrate(f"Confirming deletion of {wanted}")
        self.click("[data-p10-confirm-btn='1']")

        gone = self._wait_row_gone(wanted, timeout=timeout)
        message = self._first_message()
        self.settle()
        return {
            "deleted": gone,
            "name": wanted,
            "message": message,
            "remaining": self.count(),
        }

    def delete_ours(self) -> list[dict]:
        """Remove every row this suite created, and nothing else.

        For teardown. Re-reads the list on each pass rather than iterating a snapshot,
        because the list reloads after each delete and a stale index is exactly the kind of
        mistake this file exists to make impossible.
        """
        results = []
        for _ in range(20):                       # a bound, not an expectation
            candidates = [b["name"] for b in self.ours()]
            if not candidates:
                break
            results.append(self.delete_beneficiary(candidates[0]))
        return results

    # ------------------------------------------------------- confirmation dialog

    def confirm_dialog(self, wanted_button: str | None = None) -> dict:
        """What the confirmation dialog currently says, without pressing anything."""
        return self.page.evaluate(_CONFIRM_JS, wanted_button) or {"present": False}

    def _await_confirm(self, wanted_button: str, timeout: float = 15_000) -> dict:
        """Wait for the confirmation dialog to exist AND to have drawn its content.

        Being present is not enough, and the difference is not cosmetic. The dialog element
        appears first and its text and buttons follow, so a read taken on arrival returns
        an empty string -- and the caller, which checks the wording before confirming a
        deletion, then refuses a dialog that was perfectly correct a moment later.

        That refusal is the last thing standing between a mis-timed read and a deleted
        payment destination, so it must not be spent on false alarms.
        """
        deadline = time.monotonic() + timeout / 1000.0
        found = {"present": False}
        while True:
            found = self.confirm_dialog(wanted_button)
            if found.get("present") and (found.get("text") or found.get("buttons")):
                return found
            if time.monotonic() >= deadline:
                return found
            time.sleep(0.2)

    def dismiss_confirm(self) -> bool:
        """Back out of whatever dialog is open, without confirming anything.

        Tries a cancel-shaped button first and falls back to Escape. Whether the delete
        confirmation even offers a cancel button could not be established from the bundle
        -- ``AlertService`` is compiled into a separate chunk -- so both paths are kept and
        the return value says which, if either, worked.

        The affirmative label is excluded explicitly rather than merely being absent from
        the list below. This method is reached from the path where the dialog said
        something unexpected, which is precisely when "a word that usually means cancel"
        is least trustworthy; an exclusion keeps that safe if someone later adds a label
        here without thinking about which dialog it might land on.
        """
        for label in ("cancel", "no", "close", "dismiss", "keep it"):
            if label.lower() == CONFIRM_DELETE_BUTTON.lower():
                continue
            dialog = self.confirm_dialog(label)
            if dialog.get("present") and dialog.get("marked"):
                self.click("[data-p10-confirm-btn='1']")
                return True
        if self.confirm_dialog().get("present"):
            self.press("Escape")
            return not self.confirm_dialog().get("present")
        return False

    # -------------------------------------------------------------- confirmations

    def _first_message(self) -> str:
        messages = self.page.evaluate(_MESSAGE_JS) or []
        return _flat(messages[0]) if messages else ""

    def messages(self) -> list[str]:
        """Every transient confirmation currently on screen."""
        return [_flat(m) for m in (self.page.evaluate(_MESSAGE_JS) or [])]

    def wait_message(self, expected: str, timeout: float = 20_000) -> str:
        """Poll for a toast containing ``expected``, keeping the first sighting.

        Polled rather than waited on. These are SweetAlert2 toasts -- the portal's alert
        layer is ``require_sweetalert2_all()`` -- and a toast dismisses itself on a timer,
        so an assertion written as a wait can miss a message that genuinely appeared.
        """
        deadline = time.monotonic() + timeout / 1000.0
        needle = expected.lower()
        while time.monotonic() < deadline:
            for message in self.messages():
                if needle in message.lower():
                    return message
            time.sleep(0.2)
        return ""

    def _wait_row_gone(self, name: str, timeout: float = 40_000) -> bool:
        """Whether the row actually left the list.

        This, not the toast, is the success signal worth asserting on: the toast is raised
        by the component before ``loadBeneficiaries()`` has come back, so a toast proves the
        request succeeded and says nothing about what the list now holds.
        """
        deadline = time.monotonic() + timeout / 1000.0
        while time.monotonic() < deadline:
            try:
                if self._row_locator(name).count() == 0:
                    return True
            except Exception:
                pass
            time.sleep(0.3)
        return False

    # ------------------------------------------------------------------ the export

    def export_beneficiaries(self) -> "BeneficiariesPage":
        """Press "List of Beneficiaries", which downloads an XLSX.

        Named for what it does rather than for what it says. The button's label reads like
        a navigation control and is not one: it calls ``downloadBeneficiaries()``, which
        builds rows and hands them to ``exportService.exportToXLSX(rows, "Beneficiaries",
        "Beneficiaries", [...])``. It also returns early when the list is empty
        (``if (!this.beneficiaries.length) return``), so pressing it on an empty list
        produces no file and no error.
        """
        if not self.can_export():
            raise AssertionError(
                "There is no export button on this screen; it is rendered only for users "
                "holding the 'export' action on Manage Beneficiaries."
            )
        self.narrate("Exporting the beneficiaries to XLSX")
        self.click(self.EXPORT_XLSX)
        return self.settle()

    #: The XLSX column headers, from the ``exportToXLSX`` call. Quoted verbatim, including
    #: the portal's own typo in the last one.
    EXPORT_COLUMNS = ("Sl.no", "Beneficiary IBAN", "Bank Name", "Beneficiary Name",
                      "Bene date Added on")

    # ---------------------------------------------------------------------- helper

    @staticmethod
    def _quoted(value: str) -> str:
        """A value safe to drop inside a Playwright text selector.

        Beneficiary names are typed by people and generated by this suite, so they can hold
        quotes and backslashes; an unescaped one turns a selector into a different selector
        rather than into an error, which on this screen means addressing the wrong row.
        """
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")
        return "'" + escaped + "'"
