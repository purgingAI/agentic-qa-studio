"""The Add New Store sidebar, on the Playwright engine.

A sidebar, not a modal. The Store List's "Add New Store" button calls
``openAddStoreSidebar()``, which sets ``showSidebar`` and locks background scrolling; the
panel slides in over a ``.sidebar-overlay`` backdrop.

Two details that would otherwise cost a debugging session each:

* ``storeId`` and ``country`` are DISABLED controls. The form defines them, the sidebar
  renders them, and neither can be typed into. Country is fixed at United Arab Emirates and
  the store id is issued by the server on save, so a test that tries to fill either is
  asserting something the product never promised.
* the Add New Store button only exists when the merchant already has at least one store AND
  the signed-in role carries the ``create`` action. The component guards it with
  ``!loading && stores.length > 0 && canCreate``, so on an empty list the button is absent
  rather than disabled, and the empty state offers its own control instead.

The field rules below are read from the app's own validators rather than guessed, which is
what lets a negative test assert on an exact boundary instead of on a hunch.
"""
from __future__ import annotations

from framework.pw.base_page import BasePage

#: What the app itself enforces, transcribed from StoreValidators in the bundle. Kept here
#: so a boundary test can cite a rule rather than a guess, and so a change to the product's
#: rules shows up as a diff in one place.
FIELD_RULES = {
    "storeName": "required; only letters, digits, spaces and & , - .",
    "streetAddress": "required; 5 to 255 characters; not punctuation alone",
    "city": "required; 2 to 100 characters; letters, spaces and hyphens only",
    "state": "required; chosen from a list",
    "country": "fixed at United Arab Emirates, and disabled",
    "latitude": "required; a number between -90 and 90",
    "longitude": "required; a number between -180 and 180",
    "numberOfTerminals": "required; a whole number from 0 to 5",
    "deliveryType": "optional; Delivery or Delivery + Installation",
    "deliveryNotes": "optional free text",
}

#: Somewhere real in the UAE, so the record looks plausible to anyone who opens it: Sheikh
#: Zayed Road in Dubai, with Dubai Marina's coordinates. The coordinates matter because the
#: form validates their range.
#:
#: The state is named rather than left to chance. Picking "the first option offered" put a
#: Dubai street address in the emirate of Abu Dhabi, and the detail panel then read
#: "auto 123 Sheikh Zayed Road, Dubai, Abu Dhabi, UAE" -- data that is internally
#: contradictory and would make anyone opening the record doubt the rest of it.
DEFAULT_LOCATION = {
    "streetAddress": "auto 123 Sheikh Zayed Road",
    "city": "Dubai",
    "state": "Dubai",
    "latitude": "25.0805",
    "longitude": "55.1403",
}


class AddStoreSidebar(BasePage):
    name = "Add Store"
    route = "/store-list"

    OVERLAY = "div.sidebar-overlay"
    ROOT = "div.sidebar-panel"

    #: The sidebar is the same markup for creating and for editing, and the title is the
    #: only thing that differs: ``isEditMode ? "Edit Store" : "Create New Store"``. Worth
    #: asserting before filling anything in, because a test that silently edits an existing
    #: store instead of creating a new one would still pass most of its later checks.
    CREATE_TITLE = "Create New Store"
    EDIT_TITLE = "Edit Store"
    FORM = "form.create-store-form, form.sidebar-form"
    TITLE = ".sidebar-title"
    CLOSE = ".sidebar-close"
    FOOTER = ".sidebar-footer"
    CANCEL = ".sidebar-footer button:has-text('Cancel')"
    SUBMIT = "form button[type='submit'], .sidebar-footer button[type='submit']"

    STORE_NAME = "input[formcontrolname='storeName']"
    STREET = "input[formcontrolname='streetAddress']"
    CITY = "input[formcontrolname='city']"
    STATE = "select[formcontrolname='state']"
    COUNTRY = "[formcontrolname='country']"
    LATITUDE = "input[formcontrolname='latitude']"
    LONGITUDE = "input[formcontrolname='longitude']"
    TERMINALS = "input[formcontrolname='numberOfTerminals']"
    DELIVERY_TYPE = "select[formcontrolname='deliveryType']"
    DELIVERY_NOTES = "[formcontrolname='deliveryNotes']"

    FIELD_ERROR = ".error-message"

    #: The confirmation that appears after a successful save. It names the new store and its
    #: freshly issued id, which makes it the cheapest reliable way to learn the id -- far
    #: better than re-reading the list and hoping the newest row is the right one.
    SUCCESS = ".success-modal"
    SUCCESS_TITLE = ".success-modal .success-title"
    SUCCESS_MESSAGE = ".success-modal .success-message"
    SUCCESS_STORE_ID = ".success-modal .store-id"
    SUCCESS_STORE_NAME = ".success-modal .store-name"
    SUCCESS_DONE = ".success-modal .btn-done, .success-modal button:has-text('Done')"

    # --------------------------------------------------------------- opening

    def title(self) -> str:
        return self.text_of(self.TITLE) if self.is_visible(self.TITLE, timeout=2_000) else ""

    def is_creating(self) -> bool:
        """Whether this is the CREATE form rather than the EDIT form."""
        return self.CREATE_TITLE.lower() in self.title().lower()

    def is_open(self) -> bool:
        return self.is_visible(self.ROOT, timeout=2_000)

    def wait_open(self, timeout: float = 15_000) -> "AddStoreSidebar":
        self.wait_visible(self.STORE_NAME, timeout=timeout,
                          what="the Add New Store form")
        return self

    def close(self) -> "AddStoreSidebar":
        if self.is_visible(self.CANCEL, timeout=1_500):
            self.click(self.CANCEL)
        elif self.is_visible(self.CLOSE, timeout=1_500):
            self.click(self.CLOSE)
        else:
            self.press("Escape")
        self.page.locator(self.ROOT).first.wait_for(state="hidden", timeout=10_000)
        return self

    # ------------------------------------------------------------- filling

    def state_options(self) -> list[str]:
        """The emirates offered, as written.

        Read rather than hard-coded. Which emirates a merchant may trade in is the
        product's business and can change without warning; a test that picks from what is
        actually offered keeps working, and one that types "Dubai" into a select does not.
        """
        return [o for o in self.page.evaluate(
            """() => {
              const s = document.querySelector("select[formcontrolname='state']");
              return s ? Array.from(s.options).map(o => (o.text || '').trim()) : [];
            }""") or [] if o]

    def delivery_type_options(self) -> list[str]:
        return [o for o in self.page.evaluate(
            """() => {
              const s = document.querySelector("select[formcontrolname='deliveryType']");
              return s ? Array.from(s.options).map(o => (o.text || '').trim()) : [];
            }""") or [] if o]

    def country_is_locked(self) -> bool:
        """Whether Country really is fixed, rather than merely appearing to be.

        The form disables it in code. Worth asserting rather than assuming, because a
        control that looks fixed and is not is how a store ends up filed under the wrong
        country.
        """
        self.focus(self.COUNTRY)
        return bool(self.page.evaluate(
            """() => {
              const el = document.querySelector("[formcontrolname='country']");
              if (!el) return false;
              return el.disabled === true || el.getAttribute('disabled') !== null
                     || el.readOnly === true;
            }"""))

    def pick_state(self, wanted: str | None = None) -> str:
        """Choose the emirate, and hand back the one actually chosen.

        Prefers the emirate whose name matches the city, which is the difference between a
        coherent record and a Dubai street address filed under Abu Dhabi. Falls back to the
        first real option only when nothing matches, because a required field left empty
        means the form cannot be submitted at all.
        """
        options = [o for o in self.state_options()
                   if o.strip().lower() not in ("", "select", "select state", "select an option")]
        if not options:
            return ""

        target = None
        if wanted:
            target = next((o for o in options
                           if o.strip().lower() == wanted.strip().lower()), None)
            if target is None:
                target = next((o for o in options
                               if wanted.strip().lower() in o.strip().lower()), None)
        chosen = target or options[0]
        self.first_visible(self.STATE).select_option(label=chosen)
        return chosen

    def fill_store(self, *, name: str, state: str | None = None,
                   terminals: int = 1, delivery_type: str | None = None,
                   notes: str = "", location: dict | None = None) -> dict:
        """Fill every required field, and report exactly what was entered.

        Returns the values it put in, so a caller can check the record the portal saves
        against what was actually typed rather than against what it meant to type. Those are
        two different claims and only the first one is worth asserting.

        Country and store id are deliberately not touched: both are disabled, the first
        fixed at United Arab Emirates and the second issued by the server on save.
        """
        place = {**DEFAULT_LOCATION, **(location or {})}

        self.narrate(f"Filling in the new store: {name}")
        self.type_text(self.STORE_NAME, name)
        self.type_text(self.STREET, place["streetAddress"])
        self.type_text(self.CITY, place["city"])

        chosen_state = self.pick_state(state or place.get("state"))

        self.type_text(self.LATITUDE, str(place["latitude"]))
        self.type_text(self.LONGITUDE, str(place["longitude"]))
        self.type_text(self.TERMINALS, str(terminals))

        if delivery_type:
            self.first_visible(self.DELIVERY_TYPE).select_option(label=delivery_type)
        if notes:
            self.type_text(self.DELIVERY_NOTES, notes)

        return {
            "storeName": name,
            "streetAddress": place["streetAddress"],
            "city": place["city"],
            "state": chosen_state,
            "latitude": str(place["latitude"]),
            "longitude": str(place["longitude"]),
            "numberOfTerminals": str(terminals),
            "country": "United Arab Emirates",
        }

    def values(self) -> dict:
        """Everything currently in the form, for asserting on before submitting."""
        return self.page.evaluate(
            """() => {
              const out = {};
              document.querySelectorAll('[formcontrolname]').forEach(el => {
                const key = el.getAttribute('formcontrolname');
                if (key) out[key] = (el.value !== undefined ? el.value : el.textContent) || '';
              });
              return out;
            }""") or {}

    def field_errors(self) -> list[str]:
        """The validation messages currently on screen.

        A field's error is rendered only when the control is ``invalid && touched``, so a
        value typed and left focused shows nothing at all. Anything asserting on a
        validation message must blur first, which :meth:`blur` exists for. Reading errors
        without blurring is the most likely way to report that this screen fails to validate
        something it validates perfectly well.
        """
        return [t for t in self.texts_of(self.FIELD_ERROR) if t]

    def blur(self) -> "AddStoreSidebar":
        """Take focus off the current field so its validation message can render."""
        self.page.keyboard.press("Tab")
        return self

    def submit_is_enabled(self) -> bool:
        target = self.page.locator(self.SUBMIT).first
        try:
            return target.is_enabled(timeout=2_000)
        except Exception:
            return False

    # ----------------------------------------------------------- submitting

    def submit(self) -> "AddStoreSidebar":
        self.narrate("Saving the new store")
        self.click(self.SUBMIT)
        return self

    def wait_for_success(self, timeout: float = 30_000) -> dict:
        """Wait for the confirmation and read the store it says was created.

        Returns the id and name the portal reports, which is what a caller should verify
        against rather than the values it typed. Those are two different claims: one is what
        the test asked for, the other is what the product says it did.
        """
        self.wait_visible(self.SUCCESS, timeout=timeout,
                          what="the store-created confirmation")
        return self.page.evaluate(
            """() => {
              const t = s => (s || '').replace(/\\s+/g, ' ').trim();
              const box = document.querySelector('.success-modal');
              if (!box) return {};
              const pick = sel => { const e = box.querySelector(sel); return e ? t(e.innerText) : ''; };
              return {
                title: pick('.success-title'),
                message: pick('.success-message'),
                store_id: pick('.store-id'),
                store_name: pick('.store-name'),
                raw: t(box.innerText),
              };
            }""") or {}

    def dismiss_success(self) -> "AddStoreSidebar":
        if self.is_visible(self.SUCCESS_DONE, timeout=3_000):
            self.click(self.SUCCESS_DONE)
        self.page.locator(self.SUCCESS).first.wait_for(state="hidden", timeout=10_000)
        # The confirmation was this step subject and it has gone. Saying so beats
        # leaving a stale handle, which produces a picture of somewhere else with a
        # note claiming the subject was merely not visible.
        from framework.reporting import recorder as rec
        rec.clear_focus()
        return self.settle()
