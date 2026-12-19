"""The store detail panel (``div.detail-panel``), on the Playwright engine.

Opened by double clicking a Store List row. Its text is one block rather than labelled
fields, so most of this file is careful string slicing -- that part is a property of the
portal's markup and carries over from the Selenium page object unchanged.

The Assign a Store Manager control is the interesting piece. It is a ``<div>`` disabled
purely with CSS (``pointer-events: none``) rather than a real disabled control, so asking
Playwright whether it is enabled would always say yes. Its state has to be read from the
computed style, which is exactly the accessibility defect TC_009 exists to pin.
"""
from __future__ import annotations

from framework.pw.base_page import BasePage

_HEADER = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const p = document.querySelector('div.detail-panel');
  if (!p) return null;
  const head = t(p.innerText).split('STORE INFORMATION')[0];
  const id = (head.match(/ST-\d+/) || [''])[0];
  const parts = head.split(id);
  return {raw: head, store_id: id, name: t(parts[0] || ''), status: t(parts[1] || '')};
}
"""

_INFO = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const p = document.querySelector('div.detail-panel');
  if (!p) return {};
  const block = t(p.innerText).split('STORE INFORMATION')[1] || '';
  const upto = block.split('LOCATION')[0];
  const labels = ['Store Name', 'Store ID', 'Street Address', 'TID', 'Created Date'];
  const out = {};
  labels.forEach((label, i) => {
    const start = upto.indexOf(label);
    if (start < 0) return;
    let end = upto.length;
    for (let j = i + 1; j < labels.length; j++) {
      const nxt = upto.indexOf(labels[j]);
      if (nxt > start) { end = nxt; break; }
    }
    out[label] = t(upto.slice(start + label.length, end));
  });
  return out;
}
"""

#: Whether the assign control can actually be used, read from the computed style.
#:
#: It is a div, not a button, and it is disabled by setting pointer-events to none with a
#: faded opacity. Nothing in the DOM says "disabled", so a test that asks the element
#: whether it is enabled gets a confident yes while a user cannot click it at all.
_ASSIGN_STATE = r"""
() => {
  const t = s => (s || '').replace(/\s+/g, ' ').trim();
  const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
  const panel = document.querySelector('div.detail-panel');
  if (!panel) return {present: false};
  const control = Array.from(panel.querySelectorAll('*')).filter(vis)
    .filter(e => /assign a store manager/i.test(t(e.innerText)) && e.children.length <= 3)
    .sort((a, b) => t(a.innerText).length - t(b.innerText).length)[0];
  if (!control) return {present: false};
  const cs = getComputedStyle(control);
  return {
    present: true,
    tag: control.tagName.toLowerCase(),
    text: t(control.innerText),
    pointerEvents: cs.pointerEvents,
    opacity: cs.opacity,
    cursor: cs.cursor,
    ariaDisabled: control.getAttribute('aria-disabled'),
    hasDisabledAttr: control.hasAttribute('disabled'),
    className: (control.className || '').toString().slice(0, 90),
    enabled: cs.pointerEvents !== 'none' && parseFloat(cs.opacity || '1') > 0.6,
  };
}
"""


class StoreDetailPanel(BasePage):
    name = "Store detail"
    route = "/store-list"

    ROOT = "div.detail-panel"
    CLOSE = "div.detail-panel button:has-text('Close')"
    ASSIGN = "text=Assign a Store Manager"

    def is_open(self) -> bool:
        return self.is_visible(self.ROOT, timeout=2_000)

    def wait_open(self, timeout: float = 20_000) -> "StoreDetailPanel":
        """Wait for the panel, and explain the screen if it never arrives.

        Through wait_visible, the way TransactionDetailDrawer.wait_open already does it. A
        bare wait ends in "element not visible", which cannot tell a dead session from a
        slow screen from a row that opened nothing, and those three get read by different
        people.
        """
        self.wait_visible(self.ROOT, timeout=timeout, what="the store detail panel")
        return self.settle()

    def close(self) -> "StoreDetailPanel":
        if self.is_visible(self.CLOSE, timeout=2_000):
            self.click(self.CLOSE)
        else:
            self.press("Escape")
        self.page.locator(self.ROOT).first.wait_for(state="hidden", timeout=10_000)
        # Nothing on screen is this step's subject any more, and the handle for the Close
        # button died with the panel. Saying so is better than framing on a dead element,
        # which silently produces a picture of wherever the page happened to be.
        from framework.reporting import recorder as rec
        rec.clear_focus()
        return self

    # ----------------------------------------------------------------- read

    def text(self) -> str:
        return self.text_of(self.ROOT)

    def header(self) -> dict:
        self.focus(self.ROOT)
        return self.page.evaluate(_HEADER) or {}

    def info(self) -> dict:
        self.focus(self.ROOT)
        return self.page.evaluate(_INFO) or {}

    def sections(self) -> list[str]:
        self.focus(self.ROOT)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const p = document.querySelector('div.detail-panel');
              if (!p) return [];
              const known = ['STORE INFORMATION', 'LOCATION', 'STORE MANAGER',
                             'TERMINALS', 'ACTIVITY'];
              const body = t(p.innerText);
              return known.filter(s => body.includes(s));
            }""") or []

    def summary_tiles(self) -> dict:
        self.focus(self.ROOT)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const p = document.querySelector('div.detail-panel');
              if (!p) return {};
              const out = {};
              ['Total Sales', 'Transactions', 'Refunds', 'Terminals'].forEach(label => {
                const i = t(p.innerText).indexOf(label);
                if (i >= 0) out[label] = t(t(p.innerText).slice(i + label.length, i + label.length + 26));
              });
              return out;
            }""") or {}

    def manager_section_text(self) -> str:
        self.focus(self.ROOT)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const p = document.querySelector('div.detail-panel');
              if (!p) return '';
              const body = t(p.innerText);
              const i = body.indexOf('STORE MANAGER');
              return i < 0 ? '' : t(body.slice(i, i + 260));
            }""") or ""

    # -------------------------------------------------- assign the manager

    def assign_control_state(self) -> dict:
        """Read the assign control, framing the control itself rather than the panel.

        The whole point of TC_009 is a few pixels of CSS on one control. A screenshot of the
        entire panel does not show a reader what was checked.
        """
        if self.is_visible(self.ASSIGN, timeout=1_000):
            self.focus(self.ASSIGN)
        else:
            self.focus(self.ROOT)
        return self.page.evaluate(_ASSIGN_STATE) or {"present": False}

    def has_assign_control(self) -> bool:
        return bool(self.assign_control_state().get("present"))

    def assign_is_enabled(self) -> bool:
        return bool(self.assign_control_state().get("enabled"))

    def edit_state(self) -> dict:
        """The Edit button's state, for contrast with the assign control.

        Edit is a real ``<button disabled>``, which is what makes the assign control's
        CSS-only disabling a defect rather than a style choice: the same screen does it
        properly a few pixels away.
        """
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
              const p = document.querySelector('div.detail-panel');
              if (!p) return {present: false};
              const b = Array.from(p.querySelectorAll('button')).filter(vis)
                .find(e => /^edit$/i.test(t(e.innerText)));
              if (!b) return {present: false};
              return {present: true, tag: 'button', disabled: !!b.disabled,
                      ariaDisabled: b.getAttribute('aria-disabled')};
            }""") or {"present": False}

    # ------------------------------------------------- the assign manager modal
    #
    # Class names here are taken from the compiled app rather than guessed. The earlier
    # guess -- ".assign-modal, mat-dialog-container, .cdk-overlay-pane" -- happened to
    # contain the right answer among two wrong ones, which is not the same as knowing it.
    #
    # What the component does, which is what the methods below have to respect:
    #   openAssignModal()  refuses outright unless the role carries canAssignManager
    #   selectEmployee()   only records an id; nothing is sent
    #   onAssign()         posts {storeId, storeManagerId}, then updates the panel IN MEMORY
    #                      from the response and closes the modal
    #
    # That last point is why assigning and then reading the panel proves very little. The
    # panel would show the new manager even if the server had quietly ignored the request.
    # Proving an assignment stuck means reloading and asking the list again.

    ASSIGN_OVERLAY = "div.assign-modal-overlay"
    ASSIGN_MODAL = "div.assign-modal"
    ASSIGN_TITLE = ".assign-modal-title"
    ASSIGN_SUBTITLE = ".assign-modal-subtitle"
    ASSIGN_SEARCH = "div.assign-search-input input"
    ASSIGN_AREA = ".assign-scrollable-area"
    ASSIGN_LOADING = ".assign-loading"
    ASSIGN_CONFIRM = "button.assign-confirm-btn"

    #: One candidate. Verified against the live modal rather than inferred from class names:
    #: .assign-list-container holds exactly one child, the .assign-scrollable-area, which in
    #: turn holds the rows. Treating either container as "the list" and taking its children
    #: therefore gives one element that is not a person, and clicking it selects nobody --
    #: which is precisely how an assignment silently failed with the confirm button still
    #: greyed out and no error anywhere.
    ASSIGN_ROW = "div.assign-modal div.employee-result"

    def assign_modal_is_open(self) -> bool:
        """Whether the popup opened, framing it when it did.

        Five seconds rather than an incidental poll: this is the answer to "did the popup
        open after a click", and two seconds after a click is tight on a busy machine.

        Framing on a question rather than only on a read, because for TC_010 this IS the
        step. The assertion it feeds is about the popup, so the picture a reader gets
        should be of the popup and not of wherever the page happened to be.
        """
        open_now = self.is_visible(self.ASSIGN_MODAL, timeout=5_000)
        if open_now:
            self.focus(self.ASSIGN_MODAL)
        else:
            # Only the negative branch needs checking. A popup that opened is itself proof
            # the session was alive; one that did not is also what a dead session looks
            # like, and the caller is about to report it as a defect.
            self.require_live_session(
                "that clicking 'Assign a Store Manager' did not open the popup")
        return open_now

    def click_assign(self) -> "StoreDetailPanel":
        """Press the control and hand straight back, waiting for nothing.

        Separate from open_assign_modal because TC_010 has to be able to ask "did the popup
        open?" and answer in its own words. Bundling the wait into the click would make a
        popup that never appears raise a framework timeout, and that test exists precisely
        to distinguish a popup that failed to open from one that opened with nobody in it.
        """
        self.narrate("Clicking 'Assign a Store Manager'")
        self.click(self.ASSIGN)
        return self

    def wait_for_candidates(self) -> "StoreDetailPanel":
        """Wait for the candidate list to finish loading, without insisting it has rows.

        The modal appears instantly and then fetches its candidates, so a test that reads
        the list as soon as the modal is visible races the fetch and reports an empty list
        that was merely not there yet. That is the same false finding TC_010 was built to
        pin, arriving by a different road.

        A list that really is empty is a genuine answer rather than a failure to wait, so
        this asks through is_visible, which returns an answer instead of raising, and the
        caller decides what an empty list means.
        """
        self.is_visible(self.ASSIGN_ROW, timeout=20_000)
        return self

    def open_assign_modal(self) -> "StoreDetailPanel":
        """Open the modal and wait for its candidate list to finish loading."""
        self.click_assign()
        self.wait_visible(self.ASSIGN_MODAL, timeout=15_000,
                          what="the Assign a Store Manager modal")
        self.wait_for_candidates()
        self.focus(self.ASSIGN_MODAL)
        return self

    def close_assign_modal(self) -> "StoreDetailPanel":
        self.press("Escape")
        try:
            self.page.locator(self.ASSIGN_MODAL).first.wait_for(
                state="hidden", timeout=6_000)
        except Exception:
            if self.is_visible(self.ASSIGN_OVERLAY, timeout=1_000):
                self.click(self.ASSIGN_OVERLAY)
        return self

    def manager_candidates(self) -> list[dict]:
        """Who the modal offers, with everything each row says about them.

        The extra fields are not decoration. The role pill is how a test can assert that
        only store managers are offered, and the store icons say how many stores a candidate
        already runs, which is the difference between assigning to someone free and
        assigning to someone already stretched across eleven.

        Only rows actually on screen are counted. The modal has a search box that narrows
        the list, and a row it has filtered out can remain in the DOM with no box, so a
        count taken without this filter answers "how many people exist" when the question
        was "how many are being offered". The index returned is the index among the VISIBLE
        rows, which is what choose_manager then clicks, so the two cannot drift apart.
        """
        self.focus(self.ASSIGN_MODAL)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const vis = e => {
                const r = e.getBoundingClientRect();
                return !!(r.width && r.height) && getComputedStyle(e).visibility !== 'hidden';
              };
              return Array.from(
                document.querySelectorAll('div.assign-modal div.employee-result')
              ).filter(vis).map((row, index) => {
                const label = row.querySelector('.emp-label-group');
                const lines = label
                  ? Array.from(label.children).map(e => t(e.innerText)).filter(Boolean)
                  : [];
                const pill = row.querySelector('.emp-role-pill');
                const icons = row.querySelector('.emp-store-icons');
                return {
                  index: index,
                  name: lines[0] || '',
                  email: lines[1] || '',
                  role: pill ? t(pill.innerText) : '',
                  other_stores: icons ? t(icons.innerText) : '',
                  selected: /selected|active/i.test((row.className || '').toString()),
                  text: t(row.innerText),
                };
              });
            }""") or []

    def assign_modal_empty_message(self) -> str:
        """The modal's own empty-state text, e.g. "No store managers found.".

        Read by a different route from the candidate rows, and that independence is the
        whole value of it. When the rows and this disagree -- the modal insisting nobody
        was found while four ``div.employee-result`` rows sit in the DOM -- the fault is in
        the reading, not in the product. TC_010 quotes both for exactly that reason.
        """
        self.focus(self.ASSIGN_MODAL)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const d = document.querySelector('div.assign-modal');
              if (!d) return '';
              const m = t(d.innerText).match(/No [a-z ]*(manager|user|record|data)[a-z ]*\.?/i);
              return m ? m[0] : '';
            }""") or ""

    def assign_modal_facts(self) -> dict:
        """Everything the modal is, in one round trip, for a failure message to quote.

        There is deliberately no "options" field here. The Selenium version had one, filled
        by counting ``li, tr, option, label, .list-item, .user-row`` -- six selectors the
        portal does not use -- and a test reading zero from it concluded the popup offered
        nothing. Counting the rows the portal actually renders is the only honest answer,
        so that is the count this returns; radios and checkboxes stay because a reader
        needs to see that the popup has none of either, which is why the old guess failed.
        """
        self.focus(self.ASSIGN_MODAL)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
              const d = document.querySelector('div.assign-modal');
              if (!d || !vis(d)) return {present: false};
              return {
                present: true,
                classes: (d.className || '').toString().slice(0, 160),
                text: t(d.innerText).slice(0, 1500),
                rows: d.querySelectorAll('div.employee-result').length,
                radios: d.querySelectorAll('input[type=radio]').length,
                checkboxes: d.querySelectorAll('input[type=checkbox]').length,
                buttons: Array.from(d.querySelectorAll('button')).filter(vis)
                  .map(e => t(e.innerText)).filter(Boolean),
              };
            }""") or {"present": False}

    def search_managers(self, term: str) -> "StoreDetailPanel":
        self.narrate(f"Searching store managers for {term}")
        self.type_text(self.ASSIGN_SEARCH, term)
        return self.settle()

    def choose_manager(self, name: str) -> dict:
        """Select a candidate by name, and hand back the row that was chosen.

        Returns the row so a caller can assert on exactly who was picked. A test that
        assigns "whoever was first" and then checks "somebody is assigned" would pass while
        the product attached the wrong person, which is the failure this method exists to
        make difficult to write by accident.
        """
        candidates = self.manager_candidates()
        wanted = next((c for c in candidates if c["name"].strip() == name.strip()), None)
        if wanted is None:
            wanted = next((c for c in candidates
                           if name.strip().lower() in c["text"].lower()), None)
        if wanted is None:
            raise AssertionError(
                f"No store manager called {name!r} is offered. Offered: "
                f"{[c['name'] for c in candidates]}"
            )
        # The same visible-only collection manager_candidates enumerated. Indexing the
        # unfiltered set here would click a different person as soon as the search box has
        # hidden anything above the one that was chosen.
        row = self.page.locator(self.ASSIGN_ROW).filter(visible=True).nth(wanted["index"])
        self.focus(row)
        row.click()

        # Wait for the app to agree that somebody is selected. Returning straight after the
        # click meant the caller read the confirm button before Angular had re-rendered it,
        # and reported a selection that had not registered -- while it had.
        #
        # The button is the app's own signal: it is bound to having a manager picked. So
        # this is a readiness wait, not a wait for a convenient answer; a click that truly
        # selects nobody still fails here, which is the case the ASSIGN_ROW comment above
        # was written about.
        if not self.wait_confirm_enabled():
            raise AssertionError(
                f"Clicking {wanted['name']!r} in the assign dialog did not register: the "
                "confirm button never became pressable. The click landed on the row at "
                f"index {wanted['index']} of the visible candidates, whose text reads "
                f"{wanted['text'][:120]!r}."
            )
        return wanted

    def confirm_is_enabled(self) -> bool:
        try:
            return self.page.locator(self.ASSIGN_CONFIRM).first.is_enabled(timeout=2_000)
        except Exception:
            return False

    def wait_confirm_enabled(self, timeout: float = 8_000) -> bool:
        """Wait for the assign dialog's confirm button to become pressable.

        Returns a bool rather than raising, so a caller for whom "it never enabled" is the
        finding can phrase that itself.
        """
        return bool(self.wait_for(lambda: self.confirm_is_enabled() or None,
                                  timeout=timeout, poll=100))

    def confirm_assignment(self) -> "StoreDetailPanel":
        """Press the confirm button and wait for the modal to close.

        The modal closing IS the app's success signal: onAssign only calls closeAssignModal
        on a 200 or 201. A modal that stays open therefore means the assignment failed, and
        waiting for it to go is a genuine check rather than a pause.
        """
        self.narrate("Confirming the assignment")
        self.click(self.ASSIGN_CONFIRM)
        self.page.locator(self.ASSIGN_MODAL).first.wait_for(state="hidden", timeout=30_000)
        # The modal has gone but the panel behind it now shows the result, which is
        # what a reader of this step wants to see.
        self.settle()
        self.focus(self.ROOT)
        return self
