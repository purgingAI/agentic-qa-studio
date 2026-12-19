"""User Management (``#/user-management``) and the Invite User dialog, on Playwright.

There is no table on this screen. Users are grouped client-side into ``div.role-section``
cards, each showing at most five people with a ``VIEW ALL (n)`` link for the rest.

Three things about it are worth knowing before writing a test against it, because each one
has already produced a wrong conclusion somewhere in this project:

* **The section count is not a data field.** ``VIEW ALL (n)`` renders ``allUsers.length``
  while the card renders ``allUsers.slice(0, 5)``. A section with twelve users showing five
  rows is correct. Requiring the two to match reported every populated role as broken.
* **The section title is uppercased by CSS.** ``inner_text()`` gives "SUB ADMIN" and
  ``text_content()`` gives "Sub Admin", so titles are compared case-insensitively here.
* **The row action menu is rendered into ``document.body``**, not inside the row, because
  the dropdown is configured with ``container: "body"``. Looking for it inside the user card
  finds nothing.

The Invite dialog is two steps: pick a role, then fill a form whose shape depends on that
role. Viewer is the cheapest role to invite -- no phone field, fewest mandatory blocks --
and Cashier is deliberately not supported here: it takes a different backend path and a
success pops a dialog carrying a live PIN.
"""
from __future__ import annotations

from framework.config import settings
import re

from framework.pw.base_page import BasePage

#: What a successful invitation looks like.
INVITED_TITLE = "Invitation Sent"
INVITED_DISMISS = "Go Back to User Management"

#: What a repeated invitation looks like. Not an error in the test: it means the address is
#: already known, which is the normal state of a fixed test address after its first run.
#:
#: There are two wordings, and only one of them is in the bundle. An address that already
#: has a user gives "A user with same email ID exist."; an address that has been invited but
#: not yet accepted gives "Invitation has already been sent to this email", which is the one
#: a re-run of this suite actually meets. Matching only the documented wording made a
#: correct refusal look like the portal saying something nobody expected.
DUPLICATE_TITLE = "Unable to invite"
#: What the portal says when the invite endpoint refuses the token. Recognised separately
#: because it is neither success nor a duplicate refusal, and because it does not merely
#: fail: the app cleans its storage on a 401, so the signed-in user is logged out by it.
TOKEN_REJECTED_PHRASES = (
    "unable to verify token",
    "invalid token",
    "token expired",
)

DUPLICATE_PHRASES = (
    "a user with same email id exist",
    "invitation has already been sent",
    "already exists",
    "already been invited",
)

#: Letters and single spaces only. Taken from the dialog's own namePattern, and worth having
#: here because it rules out every name this suite would otherwise generate: a run stamp or
#: an index makes the field invalid, and the message is "Name must contain alphabets only".
NAME_PATTERN = r"^[A-Za-z]+(?: [A-Za-z]+)*$"

#: Roles this merchant is expected to carry. Quoted in a failure message and never asserted
#: against: the check that matters is against UNRESOLVED below. The component's own
#: getRoleLabel also knows Approver, and a merchant may carry a role this suite has never
#: met, so failing on an unfamiliar name would report somebody's configuration as a defect.
KNOWN_ROLES = ("Admin", "Sub Admin", "Cashier", "Viewer", "Store Manager")

#: The label the screen ends up with when a user arrives carrying no role at all.
#:
#: Read from the component rather than guessed: processLoadedUsers takes
#: ``role: u.role || u.roleName || ""`` straight from the get-list response, canonicalRole
#: falls back with ``(role || "unknown")``, and getRoleLabel has no entry for that key so it
#: title-cases it. Nothing here is a lookup, so nothing here can fail to find anything.
UNRESOLVED = "Unknown"


class UserManagementPage(BasePage):
    name = "User Management"
    route = "/user-management"

    ROOT = "app-user-management div.main-container"
    SECTION = "div.role-section"
    SECTION_TITLE = "div.role-section span.role-section-title"
    VIEW_ALL = "div.role-section a.role-view-all"
    USER_CARD = "div.role-users-list div.user-card"
    LOADING = "div.table-empty"
    EMPTY = "div.empty-state div.empty-state-text"

    INVITE_TRIGGER = "button.invite-user-trigger"

    DIALOG = "div.invite-dialog"
    DIALOG_BACKDROP = "div.invite-dialog-backdrop"
    ROLE_TRIGGER = "div.invite-dialog div.role-dropdown div.custom-dropdown-trigger"
    ROLE_OPTION = "div.custom-dropdown-panel div.custom-dropdown-option"
    CONTINUE = "div.invite-dialog div.dialog-actions button.primary-button"
    CANCEL = "div.invite-dialog div.dialog-actions button.secondary-button"
    FULL_NAME = "div.invite-dialog input[formcontrolname='fullName']"
    EMAIL = "div.invite-dialog input[formcontrolname='email']"
    SUBMIT = "div.invite-dialog div.dialog-actions button[type='submit'].primary-button"
    FIELD_ERROR = "div.invite-dialog div.invalid-feedback"

    #: Both outcomes of submitting arrive as a MatDialog on this panel class.
    ALERT = "div.alert-dialog-panel, .alert-dialog-panel"

    # --------------------------------------------------------------- readiness

    def wait_ready(self) -> "UserManagementPage":
        self.wait_visible(self.SECTION, timeout=40_000, what="a role section")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.INVITE_TRIGGER, timeout=15_000)

    def is_still_loading(self) -> bool:
        return self.is_visible(self.LOADING, timeout=1_000)

    # -------------------------------------------------------------- reading

    def sections(self) -> list[dict]:
        """Every role section, with what it advertises and the users it renders."""
        self.focus(self.ROOT)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const num = s => { const m = (s || '').match(/\((\d+)\)/); return m ? +m[1] : null; };
              return Array.from(document.querySelectorAll('div.role-section')).map(sec => {
                const title = sec.querySelector('span.role-section-title');
                const viewAll = sec.querySelector('a.role-view-all');
                const users = Array.from(sec.querySelectorAll('div.user-card')).map(card => {
                  const pick = sel => { const e = card.querySelector(sel); return e ? t(e.innerText) : ''; };
                  const badge = card.querySelector('div.user-status-badge');
                  return {
                    name: pick('div.user-name'),
                    email: pick('div.user-email'),
                    role: pick('div.user-role-badge'),
                    status: pick('div.user-status-badge'),
                    status_class: badge ? (badge.className || '').toString() : '',
                  };
                });
                return {
                  // textContent, not innerText: CSS uppercases the title, so innerText
                  // would report SUB ADMIN where the data says Sub Admin.
                  title: t(title ? title.textContent : ''),
                  advertised: num(viewAll ? viewAll.textContent : ''),
                  users: users,
                };
              });
            }""") or []

    #: The pins on a user card, one per assigned store. UNVERIFIED: the cards measured on
    #: 30 September carried no pins, so this is either newer than that reading or not yet
    #: built. Several shapes are tried because the design shows an icon rather than markup.
    STORE_PIN = ("div.user-card .store-pin, div.user-card .assigned-store, "
                 "div.user-card [class*=store-pin], div.user-card [class*=location]")

    def assigned_stores_for(self, email: str) -> list[dict]:
        """The stores pinned to this user's card, as ``[{'label', 'store_id'}]``.

        Returns an empty list when the card carries no pins, rather than raising. Whether
        that means "this user holds no stores" or "the portal does not show pins yet" is the
        caller's to say -- and the two need very different reports.

        The tooltip is read from whatever the pin carries: a title attribute, an aria-label,
        or adjacent tooltip text. The design renders it on hover as
        "LuLu Hypermarket - Al Qusais | Store ID: 1010".
        """
        return self.page.evaluate(
            r"""({pinSelector, email}) => {
                  const t = s => (s || '').replace(/\s+/g, ' ').trim();
                  const cards = Array.from(document.querySelectorAll('div.user-card'));
                  const card = cards.find(c => {
                    const e = c.querySelector('div.user-email');
                    return e && t(e.innerText).toLowerCase() === email.toLowerCase();
                  });
                  if (!card) return null;
                  return Array.from(card.querySelectorAll(pinSelector)).map(pin => {
                    const label = pin.getAttribute('title')
                               || pin.getAttribute('aria-label')
                               || t(pin.innerText)
                               || t(pin.nextElementSibling ? pin.nextElementSibling.innerText : '');
                    const id = (label.match(/Store ID:\s*([A-Za-z0-9-]+)/) || [])[1] || '';
                    return {label: t(label), store_id: id};
                  });
                }""",
            {"pinSelector": self.STORE_PIN, "email": email}) or []

    def card_shows_store_pins(self) -> bool:
        """Whether ANY user card carries store pins at all.

        Asked once, so a test can tell "this user has no stores" from "the portal does not
        show assigned stores on a card" -- which is the difference between a finding about
        a user and a finding about the feature.
        """
        return bool(self.page.locator(self.STORE_PIN).count())

    def users(self) -> list[dict]:
        return [u for section in self.sections() for u in section["users"]]

    FILTER_FIELD_TRIGGER = "div.filter-field-selector button.filter-input-container"
    FILTER_FIELD_OPTION = "div.dropdown-menu-panel button.dropdown-item"
    FILTER_VALUE = "input[placeholder='Enter Value']"
    FILTER_BADGE = "div.badge-row span.badge span.badge-text"
    CLEAR_FILTERS = "div.badge-meta a.link"

    def filter_by(self, field: str, value: str) -> "UserManagementPage":
        """Narrow the list by one field, so a user beyond the preview can be found.

        This matters more than it looks. Each role card renders at most five users and links
        to VIEW ALL for the rest, so reading the cards answers "is this user in the first
        five of their role", not "does this user exist". A test that invited somebody and
        then looked at the cards reported that the portal had confirmed an invitation for a
        user it had not created -- when the user was there, sixth in their section.
        """
        self.narrate(f"Filtering users by {field}: {value}")
        self.click(self.FILTER_FIELD_TRIGGER)
        self.page.locator(self.FILTER_FIELD_OPTION).first.wait_for(
            state="visible", timeout=8_000)
        self.click(f"{self.FILTER_FIELD_OPTION}:text-is({self._quoted(field)})")
        self.type_text(self.FILTER_VALUE, value)
        self.press("Enter")
        return self.settle()

    def clear_filters(self) -> "UserManagementPage":
        if self.is_visible(self.CLEAR_FILTERS, timeout=2_000):
            self.click(self.CLEAR_FILTERS)
        return self.settle()

    def find_anywhere_by_email(self, email: str) -> dict | None:
        """Find a user by address whether or not they fall inside a preview card.

        Filters first, reads second. Falls back to reading the cards unfiltered if the
        filter control is not available, so the caller still gets an answer.
        """
        found = self.find_by_email(email)
        if found is not None:
            return found
        if not self.is_visible(self.FILTER_FIELD_TRIGGER, timeout=2_000):
            return None

        self.filter_by("Email", email)
        # Wait for the filtered grid rather than reading on the next statement. Measured:
        # read immediately it returns nothing, given three seconds it returns the user --
        # which turned a successful invitation into a report that the portal had lost it.
        found = self.wait_for(lambda: self.find_by_email(email), timeout=8_000, poll=400)

        # Restored with a real page RELOAD. Two earlier attempts at this did nothing:
        # clear_filters() leaves the grid filtered (nineteen users before, two after
        # filtering, still two after clearing), and navigating to settings.route() is a
        # no-op because this portal uses hash routing -- going to the URL the page is
        # already on does not re-render the component. So every read that followed, down
        # to the one in the failure message, was of a filtered list presented as the whole.
        self.page.reload(wait_until="commit")
        self.wait_ready()
        return found

    def wait_for_user_by_email(self, email: str, timeout: float = 45_000) -> dict | None:
        """Find a user, allowing for one that has only just been created.

        A separate method rather than a wait inside find_anywhere_by_email, because every
        other caller is asking "is this here or not" and should not pay for a poll.

        The waiting is needed, and it is not brief. An invitation the portal confirms as
        sent is not immediately findable: measured, a lookup straight after the confirmation
        returns nothing, twenty seconds of polling still returns nothing, and the same
        lookup minutes later returns the user with status Invited. So the budget is
        generous on purpose -- asking once, or asking briefly, turns a successful invitation
        into a report that the portal lost it.

        How long it actually took is narrated when it is more than a few seconds, because
        that number is worth knowing and nobody has measured it precisely yet.
        """
        # Each attempt starts from a freshly loaded screen. Polling find_anywhere_by_email
        # directly does not work: every call applies a filter and clears it again, and
        # calling that in a tight loop leaves the grid filtered rather than restored -- the
        # failure message then reported one user out of nineteen, which sent the reader
        # looking in the wrong place entirely.
        import time as _time

        started = _time.monotonic()
        deadline = started + timeout / 1000.0
        attempt = 0
        while True:
            attempt += 1
            found = self.find_anywhere_by_email(email)
            if found is not None:
                waited = _time.monotonic() - started
                if waited > 5:
                    # Worth saying out loud: it tells whoever reads the run how long this
                    # portal takes to make a new user queryable, which is the number this
                    # method exists to absorb.
                    self.narrate(f"{email} became findable after {waited:.0f}s "
                                 f"({attempt} attempts)")
                return found
            if _time.monotonic() >= deadline:
                return None
            _time.sleep(5.0)
            self.page.reload(wait_until="commit")
            self.wait_ready()

    def find_by_email(self, email: str) -> dict | None:
        wanted = (email or "").strip().lower()
        for user in self.users():
            if (user.get("email") or "").strip().lower() == wanted:
                return user
        return None

    def role_titles(self) -> list[str]:
        return [s["title"] for s in self.sections()]

    def unresolved_sections(self) -> list[str]:
        """The section titles the portal could not name, e.g. ``['Unknown']``.

        Case-insensitive because the two readings of this heading disagree: CSS applies
        text-transform: uppercase, so the screen says UNKNOWN while the data says Unknown.
        sections() reads textContent for that reason, and this compares in a way that does
        not care which of the two a reader happens to be looking at.

        Framing is left to sections(), which rings the whole container: a heading that only
        exists because of the users beneath it is better evidence with them in shot.
        """
        return [t for t in self.role_titles()
                if t.strip().upper() == UNRESOLVED.upper()]

    def unresolved_users(self) -> list[dict]:
        """The users whose role came back from the API empty in both fields.

        The role badge is styled text-transform: none, so unlike the section heading it is
        rendered in the data's own casing. Compared case-insensitively anyway, so that the
        two answers can never disagree with each other.
        """
        return [u for u in self.users()
                if (u.get("role") or "").strip().lower() == UNRESOLVED.lower()]

    #: How many users a role section shows before it stops and offers VIEW ALL.
    #: Read from the component, which builds each card from allUsers.slice(0, 5) and renders
    #: VIEW ALL (n) where n is allUsers.length.
    PREVIEW_LIMIT = 5

    def counts_match_rows(self) -> list[str]:
        """Sections whose advertised count disagrees with what the card promises.

        This used to require the advertised count to EQUAL the rows rendered, and it
        reported a defect on every role with six or more users. That was wrong, and the
        finding it produced was a false accusation against the product.

        What the screen actually promises, from the component itself: each card is a preview
        of at most five users, built from allUsers.slice(0, 5), with a link reading
        VIEW ALL (n) where n is the full count. A section with twelve users showing five
        rows and VIEW ALL (12) is therefore behaving exactly as designed.

        So the contract worth checking is the one the product makes:

          * up to the preview limit, every user is shown
          * beyond it, exactly the preview limit is shown, never more
          * the advertised count is never LOWER than the rows rendered, which would mean
            the header is under-reporting and is a real defect
        """
        problems = []
        for section in self.sections():
            advertised = section.get("advertised")
            actual = len(section.get("users", []))
            if advertised is None:
                continue
            if actual > advertised:
                problems.append(
                    f"{section['title']}: header says "
                    f"({advertised}) but {actual} rows render, so the header under-reports"
                )
            elif advertised <= self.PREVIEW_LIMIT and actual != advertised:
                problems.append(
                    f"{section['title']}: header says ({advertised}), which is within the "
                    f"{self.PREVIEW_LIMIT}-row preview, so all {advertised} should render "
                    f"and only {actual} do"
                )
            elif advertised > self.PREVIEW_LIMIT and actual != self.PREVIEW_LIMIT:
                problems.append(
                    f"{section['title']}: header says ({advertised}), so the card should "
                    f"preview exactly {self.PREVIEW_LIMIT} rows and offer VIEW ALL, but "
                    f"{actual} render"
                )
        return problems

    # --------------------------------------------------------------- inviting

    def can_invite(self) -> bool:
        return self.is_visible(self.INVITE_TRIGGER, timeout=3_000)

    def open_invite(self) -> "UserManagementPage":
        self.narrate("Opening Invite User")
        self.click(self.INVITE_TRIGGER)
        self.wait_visible(self.DIALOG, timeout=15_000, what="the Invite User dialog")
        return self

    def role_dropdown_is_open(self) -> bool:
        return self.is_visible(self.ROLE_OPTION, timeout=1_000)

    def open_role_dropdown(self) -> "UserManagementPage":
        """Open the role picker, unless it is already open.

        The guard matters because this is a toggle. Calling it twice -- which a test
        does naturally when it reads the options and then picks one -- would close the
        dropdown again and leave the next click landing on nothing.
        """
        if not self.role_dropdown_is_open():
            self.click(self.ROLE_TRIGGER)
            self.page.locator(self.ROLE_OPTION).first.wait_for(
                state="visible", timeout=10_000)
        return self

    def close_role_dropdown(self) -> "UserManagementPage":
        """Shut the role picker, by toggling its trigger.

        Not Escape. This is a custom div dropdown rather than a native control or a CDK
        overlay, so it has no keyboard dismissal at all; pressing its trigger again is what
        closes it.
        """
        if self.role_dropdown_is_open():
            self.click(self.ROLE_TRIGGER)
            try:
                self.page.locator(self.ROLE_OPTION).first.wait_for(
                    state="hidden", timeout=5_000)
            except Exception:
                pass
        return self

    def invite_role_options(self) -> list[str]:
        """The roles offered, which are NOT the same as the sections on the page.

        Admin is dropped, and so is anything whose normalised name contains
        merchantadmin or testing. So a role visible as a section may not be invitable.
        """
        self.open_role_dropdown()
        return [t for t in self.texts_of(self.ROLE_OPTION) if t]

    def choose_role(self, role: str) -> "UserManagementPage":
        offered = self.invite_role_options()
        match = next((o for o in offered
                      if o.strip().lower() == role.strip().lower()), None)
        if match is None:
            raise AssertionError(
                f"The role {role!r} is not offered when inviting. Offered: {offered}"
            )
        self.click(f"{self.ROLE_OPTION}:text-is({self._quoted(match)})")
        self.narrate(f"Inviting a {match}")
        return self

    @staticmethod
    def _quoted(value: str) -> str:
        escaped = (value or "").replace(chr(92), chr(92) * 2).replace("'", chr(92) + "'")
        return "'" + escaped + "'"

    def continue_to_form(self) -> "UserManagementPage":
        self.click(self.CONTINUE)
        self.wait_visible(self.FULL_NAME, timeout=15_000, what="the invite form")
        return self

    PLATFORM_OPTION = "div.invite-dialog div.detail-field label.checkbox-option"
    POWERS_FIELD = "div.invite-dialog div.powers-field"
    POWER_MODULE = "div.invite-dialog div.powers-field input[formcontrolname='enabled']"
    POWER_ACTION = "div.invite-dialog div.powers-field label.checkbox-option"
    PHONE = "div.invite-dialog input[formcontrolname='phone']"

    def platform_options(self) -> list[str]:
        """The platforms this role may be given. Empty means the role cannot be invited.

        Worth reading rather than assuming. Viewer looks like the cheapest role to invite
        and on this merchant it offers none at all, so the form reports "No platforms are
        available for this role" and can never be submitted.
        """
        return [t for t in self.texts_of(
            "div.invite-dialog div.detail-field:not(.powers-field) label.checkbox-option")
            if t]

    #: The platform checkboxes ONLY. Scoped away from the store dropdown, which lives in a
    #: detail-field of its own: a selector written at detail-field level sweeps in all
    #: thirty-three store checkboxes and reports them as platforms.
    PLATFORM_OPTION = ("div.invite-dialog div.detail-field:not(.powers-field) "
                       "> label.checkbox-option, "
                       "div.invite-dialog div.detail-field:not(.powers-field) "
                       "> div > label.checkbox-option")

    def platform_states(self) -> list[dict]:
        """Each platform with whether it is ticked -- which platform_options() never said.

        The form arrives with one already ticked, so "which are offered" and "which are
        chosen" are different questions and only the second one answers whether a rule
        about choosing has been exercised.
        """
        return self.page.evaluate(
            r"""(selector) => {
                  const t = s => (s || '').replace(/\s+/g, ' ').trim();
                  const dialog = document.querySelector('div.invite-dialog');
                  if (!dialog) return [];
                  const seen = new Set();
                  return Array.from(dialog.querySelectorAll(selector))
                    .filter(label => !label.closest('.assign-store-dropdown'))
                    .map(label => {
                      const box = label.querySelector('input[type=checkbox]');
                      return {label: t(label.innerText),
                              checked: box ? !!box.checked : null,
                              disabled: box ? !!box.disabled : null};
                    })
                    .filter(p => p.label && !seen.has(p.label) && seen.add(p.label));
                }""", self.PLATFORM_OPTION) or []

    def chosen_platforms(self) -> list[str]:
        return [p["label"] for p in self.platform_states() if p["checked"]]

    def set_platform(self, label: str, on: bool) -> "UserManagementPage":
        """Tick or untick one platform, by clicking its label.

        The input is hidden by CSS and the label is what a person presses, which is also the
        only thing Playwright can click without forcing.
        """
        current = {p["label"]: p["checked"] for p in self.platform_states()}
        if label not in current:
            raise AssertionError(
                f"The form offers no platform called {label!r}. It offers: "
                f"{sorted(current)}"
            )
        if current[label] == on:
            return self
        self.narrate(f"{'Ticking' if on else 'Unticking'} the {label} platform")
        self.click(f"{self.PLATFORM_OPTION}:has-text({self._quoted(label)})")
        return self

    def clear_platforms(self) -> list[str]:
        """Untick every platform, and return what remains ticked.

        Returning the remainder rather than nothing: a platform that refuses to untick is
        worth seeing, and a caller asserting "no platform chosen" needs to know it really
        got there.
        """
        for state in self.platform_states():
            if state["checked"] and not state["disabled"]:
                self.set_platform(state["label"], False)
        return self.chosen_platforms()

    def choose_first_platform(self) -> str:
        """Tick the first platform offered, and say which it was.

        The label is clicked rather than the input. These checkboxes are hidden by CSS and
        the label is what a person presses, which is also the only thing Playwright can
        click without forcing.
        """
        options = self.platform_options()
        if not options:
            return ""
        target = ("div.invite-dialog div.detail-field:not(.powers-field) "
                  f"label.checkbox-option:has-text({self._quoted(options[0])})")
        self.click(target)
        return options[0]

    def has_powers_block(self) -> bool:
        return self.is_visible(self.POWERS_FIELD, timeout=1_500)

    def grant_first_power(self) -> str:
        """Enable the first permission module, which Sub Admin requires.

        The module toggle is the only control here carrying a formControlName; its
        individual actions are bound by key. Enabling the module is what the form counts as
        a power being assigned.
        """
        if not self.has_powers_block():
            return ""
        labels = [t for t in self.texts_of(self.POWER_ACTION) if t]
        if not labels:
            return ""
        self.click(f"{self.POWER_ACTION}:has-text({self._quoted(labels[0])})")
        return labels[0]

    STORE_FIELD = "div.invite-dialog div.assign-store-dropdown"
    STORE_TRIGGER = "div.invite-dialog div.assign-store-dropdown div.custom-dropdown-trigger"
    #: EVERY option, including the Select All control. Use STORE_ROW for the stores alone.
    STORE_OPTION = "div.invite-dialog div.assign-store-dropdown label.checkbox-option"
    #: The stores themselves. They live inside div.checkbox-column; Select All is a direct
    #: child of the panel. Structure rather than wording, because "Select All" is a copy
    #: decision -- shortened to "All" it would silently become a store again, which is the
    #: bug this distinction exists to prevent.
    STORE_ROW = ("div.invite-dialog div.assign-store-dropdown "
                 "div.checkbox-column label.checkbox-option")
    STORE_SELECT_ALL = ("div.invite-dialog div.assign-store-dropdown "
                        "div.custom-dropdown-panel > label.checkbox-option")
    STORE_SEARCH = "div.invite-dialog div.assign-store-dropdown input.store-search-input"
    STORE_CREATE_LINK = "div.invite-dialog div.assign-store-dropdown button.create-store-link"

    def has_store_field(self) -> bool:
        return self.is_visible(self.STORE_FIELD, timeout=1_500)

    def assigned_store_text(self) -> str:
        return self.text_of(
            "div.invite-dialog div.assign-store-dropdown .custom-dropdown-value, "
            "div.invite-dialog div.assign-store-dropdown .dropdown-display",
            timeout=2_000) if self.has_store_field() else ""

    def assign_first_store(self) -> str:
        """Pick the first store offered, and say which it was.

        Not marked with an asterisk, and required anyway. The field is cleared and disabled
        when the Sales Channel is E-commerce, so for an in-store user it must be answered
        before the form will submit -- and nothing on screen says so: the submit button
        simply stays grey with no validation message anywhere.
        """
        if not self.has_store_field():
            return ""
        self.click(self.STORE_TRIGGER)
        try:
            self.page.locator(self.STORE_OPTION).first.wait_for(
                state="visible", timeout=8_000)
        except Exception:
            return ""
        options = [t for t in self.texts_of(self.STORE_OPTION) if t]
        if not options:
            return ""
        self.click(f"{self.STORE_OPTION}:has-text({self._quoted(options[0])})")
        # Shut the picker, or it covers the footer and the submit click lands on a store.
        self.click(self.STORE_TRIGGER)
        return options[0]

    #: The Sales Channel control. Verified against the live DOM: the options render as
    #: ``div.custom-dropdown-option`` inside ``div.custom-dropdown-panel``.
    #:
    #: The first version of this guessed ``label.checkbox-option`` by mirroring the store
    #: dropdown, which is a different control. The guess cost five failures in TC_040 that
    #: all read as product defects: the options list came back EMPTY for every role, and an
    #: empty list is indistinguishable from "this role has no scope to choose".
    CHANNEL_FIELD = "div.invite-dialog div.sales-channel-dropdown"
    CHANNEL_TRIGGER = ("div.invite-dialog div.sales-channel-dropdown "
                       "div.custom-dropdown-trigger")
    CHANNEL_OPTION = ("div.invite-dialog div.sales-channel-dropdown "
                      "div.custom-dropdown-panel div.custom-dropdown-option")
    #: The panel, so opening and closing can wait for the state they intend rather than
    #: sampling an option that is still fading out. Same lesson as the store picker.
    CHANNEL_PANEL = ("div.invite-dialog div.sales-channel-dropdown "
                     "div.custom-dropdown-panel")

    def has_sales_channel(self) -> bool:
        return self.is_visible(self.CHANNEL_FIELD, timeout=1_500)

    def sales_channel_is_enabled(self) -> bool:
        """Whether the channel can be changed at all.

        It is fixed for some roles -- a Store Manager's trigger renders as
        ``custom-dropdown-trigger disabled`` -- which is sensible and must be READABLE
        rather than fatal. Without this, clicking it waited the full thirty seconds for an
        element that was never going to accept the click.
        """
        if not self.has_sales_channel():
            return False
        return not bool(self.page.evaluate(
            r"""(sel) => {
                  const el = document.querySelector(sel);
                  if (!el) return true;
                  const trigger = el.querySelector('.custom-dropdown-trigger') || el;
                  return /\bdisabled\b/.test((el.className || '').toString())
                      || /\bdisabled\b/.test((trigger.className || '').toString());
                }""", self.CHANNEL_FIELD))

    def sales_channel(self) -> str:
        """Which channel is selected, e.g. ``In-store only``."""
        if not self.has_sales_channel():
            return ""
        return self.text_of(
            "div.invite-dialog div.sales-channel-dropdown .custom-dropdown-value, "
            "div.invite-dialog div.sales-channel-dropdown .dropdown-display",
            timeout=2_000)

    def channel_picker_is_open(self) -> bool:
        return self.is_visible(self.CHANNEL_PANEL, timeout=500)

    def open_channel_picker(self) -> "UserManagementPage":
        """Open the channel dropdown and wait until the panel is really there."""
        if not self.channel_picker_is_open():
            self.click(self.CHANNEL_TRIGGER)
            self.wait_for(lambda: self.channel_picker_is_open() or None, timeout=8_000,
                          what="the Sales Channel dropdown to open")
        return self

    def close_channel_picker(self) -> "UserManagementPage":
        """Shut it, and do not return until it has gone -- see open_store_picker."""
        if self.channel_picker_is_open():
            self.click(self.CHANNEL_TRIGGER)
            self.wait_for(lambda: (not self.channel_picker_is_open()) or None,
                          timeout=8_000)
        return self

    def sales_channel_options(self) -> list[str]:
        """The channels on offer. Opens the dropdown to read them, and closes it again.

        Three on this merchant: "In-store only", "E-commerce" and "In-store and
        E-commerce". Returned verbatim rather than normalised, because which words the
        portal uses is the product's decision and a caller that wants to match loosely can.

        Waits for the panel before reading. An earlier version toggled the trigger and read
        immediately, which returned a short or empty list whenever the read won the race --
        and an empty list reads as "this role has no scope to choose", which is a very
        different and much more alarming statement.
        """
        if not self.has_sales_channel() or not self.sales_channel_is_enabled():
            # Fixed for this role. An empty list says "nothing to choose from", which is
            # what the caller needs to know; clicking it would hang for thirty seconds.
            return []
        self.open_channel_picker()
        self.wait_for(lambda: [t for t in self.texts_of(self.CHANNEL_OPTION) if t] or None,
                      timeout=6_000, what="the Sales Channel options")
        options = [t.strip() for t in self.texts_of(self.CHANNEL_OPTION) if t.strip()]
        self.close_channel_picker()
        return options

    def choose_sales_channel(self, name: str) -> "UserManagementPage":
        """Pick a channel. This is what opens or closes the store assignment.

        Choosing E-commerce clears and disables Assign Store, so a caller switching to it
        should not expect its earlier store choices to survive.
        """
        if not self.has_sales_channel():
            raise AssertionError(
                "The invite form shows no Sales Channel control, so the store-assignment "
                "rule cannot be exercised."
            )
        if not self.sales_channel_is_enabled():
            raise AssertionError(
                f"The Sales Channel is fixed at {self.sales_channel()!r} for this role and "
                f"cannot be changed to {name!r}. For some roles the portal decides it, "
                "which is not a fault -- the caller should ask "
                "sales_channel_is_enabled() first."
            )
        self.narrate(f"Setting the Sales Channel to {name}")
        self.open_channel_picker()
        offered = self.wait_for(
            lambda: [t.strip() for t in self.texts_of(self.CHANNEL_OPTION) if t.strip()]
            or None,
            timeout=6_000, what="the Sales Channel options",
        )
        # Exact, not :has-text. "E-commerce" is a substring of "In-store and E-commerce",
        # so a substring match could select the combined scope while the caller asked for
        # the online-only one -- and every assertion after that would be about the wrong
        # thing while looking perfectly healthy.
        wanted = next((o for o in offered if o.lower() == name.lower()), None)
        if wanted is None:
            wanted = next((o for o in offered if name.lower() in o.lower()), None)
        if wanted is None:
            self.close_channel_picker()
            raise AssertionError(
                f"No Sales Channel called {name!r} is offered. On offer: {offered}"
            )
        self.page.locator(self.CHANNEL_OPTION).filter(
            has_text=re.compile(rf"^\s*{re.escape(wanted)}\s*$")
        ).first.click()

        # Prove it took. A click that lands on a closing panel does nothing at all, and the
        # failure then surfaces as a confusing assertion in whatever the test checks next.
        self.wait_for(
            lambda: (self.sales_channel().strip().lower() == wanted.lower()) or None,
            timeout=6_000,
            what=f"the Sales Channel to become {wanted!r} (it reads "
                 f"{self.sales_channel()!r})",
        )
        return self.settle()

    def store_field_is_enabled(self) -> bool:
        """Whether Assign Store can be used at all.

        Separate from has_store_field(): the field can be present and disabled, which is
        exactly what happens on E-commerce, and the two mean different things to a caller.
        """
        if not self.has_store_field():
            return False
        return bool(self.page.evaluate(
            r"""(sel) => {
                  const el = document.querySelector(sel);
                  if (!el) return false;
                  if (el.getAttribute('aria-disabled') === 'true') return false;
                  if (/\bdisabled\b/.test((el.className || '').toString())) return false;
                  return getComputedStyle(el).pointerEvents !== 'none';
                }""", self.STORE_FIELD))

    #: The panel itself. Asking whether THIS is open is a different question from whether
    #: an option happens to be visible: an option is still visible while the panel animates
    #: shut, and a picker asked to open at that moment concludes it already is, clicks
    #: nothing, and leaves the next click waiting thirty seconds for a panel that has gone.
    STORE_PANEL = "div.invite-dialog div.assign-store-dropdown div.custom-dropdown-panel"

    def store_picker_is_open(self) -> bool:
        return self.is_visible(self.STORE_PANEL, timeout=500)

    def open_store_picker(self) -> "UserManagementPage":
        """Open the store dropdown and wait until it really is open."""
        if not self.has_store_field():
            raise AssertionError(
                "The invite form shows no Assign Store field, so no store can be assigned. "
                "The field is cleared and disabled when the Sales Channel is E-commerce."
            )
        if not self.store_picker_is_open():
            self.click(self.STORE_TRIGGER)
            self.wait_for(lambda: self.store_picker_is_open() or None, timeout=8_000,
                          what="the store picker to open")
        self.wait_for(lambda: self.store_options() or None, timeout=8_000,
                      what="the list of stores to assign")
        return self

    def close_store_picker(self) -> "UserManagementPage":
        """Shut the picker, and do not return until it has gone.

        Left open it covers the footer and swallows the submit click. Returning while it is
        still closing is just as bad in the other direction: the next open sees a visible
        option, decides the panel is already up, and clicks nothing.
        """
        if self.store_picker_is_open():
            self.click(self.STORE_TRIGGER)
            self.wait_for(lambda: (not self.store_picker_is_open()) or None, timeout=8_000)
        return self

    def store_options(self) -> list[str]:
        """The stores the modal offers, without the Select All control among them.

        Read from div.checkbox-column, which holds the stores; Select All sits outside it.
        Taking it for a store made "tick the first two" press Select All and end up with
        all thirty-three assigned.
        """
        return [t for t in self.texts_of(self.STORE_ROW) if t]

    def search_stores(self, text: str) -> list[str]:
        """Type into the picker's search box and return what it narrows to.

        Worth having: this merchant has thirty-three stores and the design puts a search
        box above them, so finding one by scrolling is not the intended path.
        """
        self.open_store_picker()
        box = self.page.locator(self.STORE_SEARCH).first
        box.fill("")
        box.fill(text)
        # The list filters as you type, so wait for it to settle rather than reading the
        # unfiltered list that is still on screen.
        self.wait_for_stable(self.store_options, timeout=6_000, by=str)
        return self.store_options()

    def clear_store_search(self) -> "UserManagementPage":
        if self.is_visible(self.STORE_SEARCH, timeout=1_000):
            self.page.locator(self.STORE_SEARCH).first.fill("")
            self.wait_for_stable(self.store_options, timeout=6_000, by=str)
        return self

    def picker_offers_create_store(self) -> bool:
        """Whether the picker offers to create a store without leaving the invitation."""
        self.open_store_picker()
        found = self.is_visible(self.STORE_CREATE_LINK, timeout=1_500)
        self.close_store_picker()
        return found

    def assigned_stores(self) -> list[str]:
        """The stores currently ticked, read from the checkboxes themselves.

        Read from the inputs rather than from the dropdown's summary text, because the
        summary abbreviates -- "2 stores selected" says how many and not which, and the
        claim being checked is that the right ones were linked.
        """
        return self.page.evaluate(
            r"""(selector) => {
                  const t = s => (s || '').replace(/\s+/g, ' ').trim();
                  return Array.from(document.querySelectorAll(selector))
                    .filter(label => {
                      const box = label.querySelector('input[type=checkbox]');
                      return box && box.checked;
                    })
                    .map(label => t(label.innerText))
                    .filter(Boolean);
                }""", self.STORE_ROW) or []

    def assign_stores(self, names: list[str]) -> list[str]:
        """Tick each named store, and return the ones actually ticked afterwards.

        Returns what IS selected rather than what was asked for, so a caller can tell a
        store that silently refused to tick from one that worked.
        """
        self.open_store_picker()
        offered = self.store_options()
        for name in names:
            if name not in offered:
                raise AssertionError(
                    f"The invite form does not offer a store called {name!r}. It offers: "
                    f"{offered}"
                )
            self.click(f"{self.STORE_ROW}:has-text({self._quoted(name)})")
        chosen = self.assigned_stores()
        self.close_store_picker()
        return chosen

    def assign_stores_by_count(self, how_many: int = 2) -> list[str]:
        """Tick the first N stores offered, whichever they are.

        For a test that needs "more than one store" rather than any particular pair.
        """
        self.open_store_picker()
        offered = self.store_options()
        if len(offered) < how_many:
            self.close_store_picker()
            raise AssertionError(
                f"Only {len(offered)} store(s) are offered, so {how_many} cannot be "
                f"assigned: {offered}"
            )
        return self.assign_stores(offered[:how_many])

    def has_select_all_stores(self) -> bool:
        """Whether the picker offers a Select All.

        Asked of the option list rather than a selector of its own: it is rendered as
        another checkbox-option, so looking for it there is both simpler and exactly how
        the picker actually builds it.
        """
        self.open_store_picker()
        found = self.is_visible(self.STORE_SELECT_ALL, timeout=1_500)
        self.close_store_picker()
        return found

    def select_all_stores(self) -> dict:
        """Tick every store, and report HOW -- ``{'stores': [...], 'used_select_all': bool}``.

        Reporting which path it took means the caller no longer has to ask
        has_select_all_stores() first. That second question opened and closed the picker on
        its own, and the open-close-open that followed is what made a Select All click wait
        thirty seconds for a panel that was still going away.

        Falls back to ticking each store in turn when there is no Select All, so the outcome
        is the same and the missing control is reported rather than fatal.
        """
        self.open_store_picker()
        if self.is_visible(self.STORE_SELECT_ALL, timeout=1_500):
            self.click(self.STORE_SELECT_ALL)
            chosen = self.assigned_stores()
            self.close_store_picker()
            return {"stores": chosen, "used_select_all": True}
        offered = self.store_options()
        self.close_store_picker()
        return {"stores": self.assign_stores(offered), "used_select_all": False}

    def fill_invite(self, *, full_name: str, email: str,
                    phone: str | None = None,
                    platform: bool = True, power: bool = True,
                    store: bool = True) -> "UserManagementPage":
        """Fill everything the form needs, for whichever role is selected.

        Which blocks exist depends on the role, so each is offered rather than assumed:
        Store Manager wants a platform and a phone number, Sub Admin wants a power as well,
        and Viewer cannot be invited at all because it has no platform to give.

        The switches exist so a test can leave one field unanswered and see what the form
        does about it. Without them this method quietly filled in the very thing a
        validation test was trying to omit: a test cleared the platforms, called this, and
        had one ticked again on the way through -- then reported that the form submits with
        no platform chosen, which was false and read as serious.

        Each defaults to True, so every existing caller is unaffected.
        """
        if platform:
            self.choose_first_platform()
        if power:
            self.grant_first_power()
        if store:
            self.assign_first_store()
        self.type_text(self.FULL_NAME, full_name)
        self.type_text(self.EMAIL, email)
        if phone and self.is_visible(self.PHONE, timeout=1_500):
            self.type_text(self.PHONE, phone)
        # Blur, so any validation message actually renders: the dialog gates each message on
        # the control being invalid AND touched, so a field left focused shows nothing and a
        # test reads that as "the form accepted it".
        self.press("Tab")
        return self

    def form_state(self) -> list[dict]:
        """Every block of the invite form and whether it has been answered.

        Exists so a disabled submit button can say WHY. A form that reports no validation
        errors and still refuses to submit is the least informative failure a test can hit,
        and this screen produces it routinely because its mandatory blocks are checkbox
        groups and dropdowns that say nothing at all until they are touched.
        """
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const vis = e => { const r = e.getBoundingClientRect(); return !!(r.width && r.height); };
              const dlg = document.querySelector('div.invite-dialog');
              if (!dlg) return [];
              return Array.from(dlg.querySelectorAll('div.detail-field')).map(b => {
                const label = b.querySelector('label.field-label, .field-label');
                const name = label ? t(label.innerText) : t(b.innerText).slice(0, 30);
                const boxes = Array.from(b.querySelectorAll('input[type=checkbox]'));
                const texts = Array.from(b.querySelectorAll('input[type=text], input[type=email], input[type=tel]'));
                const dropdown = b.querySelector('.custom-dropdown-value, .dropdown-display');
                return {
                  label: name,
                  required: /\*/.test(name),
                  checkboxes: boxes.length,
                  checked: boxes.filter(i => i.checked).length,
                  values: texts.map(i => i.value || ''),
                  dropdown: dropdown ? t(dropdown.innerText) : null,
                  answered: boxes.some(i => i.checked)
                            || texts.some(i => (i.value || '').trim())
                            || !!(dropdown && t(dropdown.innerText)
                                  && !/^select/i.test(t(dropdown.innerText))),
                };
              });
            }""") or []

    def unanswered_required_blocks(self) -> list[str]:
        return [b["label"] for b in self.form_state()
                if b["required"] and not b["answered"]]

    def form_values(self) -> dict:
        """What the dialog's text fields currently hold.

        The same dialog serves "Invite user" and "Manage User". For the second it arrives
        blank and is filled in a moment later, so a caller that reads it the instant it
        opens gets empty strings -- which reads as "the form did not load this user" and
        is a very different claim from "the form has not loaded yet".
        """
        return self.page.evaluate(
            r"""() => {
                  const dialog = document.querySelector('div.invite-dialog');
                  if (!dialog) return {};
                  const out = {};
                  dialog.querySelectorAll('input[formcontrolname]').forEach(el => {
                    out[el.getAttribute('formcontrolname')] = el.value || '';
                  });
                  return out;
                }""") or {}

    def wait_for_form_to_load(self, timeout: float = 10_000) -> dict:
        """Wait until the dialog has been populated, and say what it holds.

        Populated means an identifying field has a value. "Manage User" opens blank and
        fills in afterwards; without this wait a test reports the blank frame, and a blank
        edit form is an alarming thing to report about a product that is behaving.
        """
        return self.wait_for(
            lambda: (self.form_values() if (self.form_values().get("email")
                                            or self.form_values().get("fullName"))
                     else None),
            timeout=timeout, what="the form to be filled in with the user's details",
        )

    def invite_errors(self) -> list[str]:
        return [t for t in self.texts_of(self.FIELD_ERROR) if t]

    def submit_is_enabled(self) -> bool:
        try:
            return self.page.locator(self.SUBMIT).first.is_enabled(timeout=3_000)
        except Exception:
            return False

    def submit_invite(self, timeout: float = 45_000) -> dict:
        """Send the invitation and report what the portal said.

        Returns ``{'sent', 'duplicate', 'title', 'message'}``. A duplicate is reported
        rather than raised: a fixed test address is already known after its first run, and
        that is the normal state of affairs rather than a failure.
        """
        self.narrate("Sending the invitation")
        self.click(self.SUBMIT)
        try:
            self.page.locator(self.ALERT).first.wait_for(state="visible", timeout=timeout)
        except Exception:
            return {"sent": False, "duplicate": False, "token_rejected": False,
                    "title": "", "message": "no dialog appeared after submitting"}
        said = self.alert_text()
        # Read first, then close. Left open, this dialog's backdrop covers the page and
        # every later click waits thirty seconds for an element it can see and cannot
        # reach -- which reads as "the invitation failed" about an invitation that worked.
        self.dismiss_alert()
        return {
            "sent": INVITED_TITLE.lower() in said.lower(),
            "duplicate": any(phrase in said.lower() for phrase in DUPLICATE_PHRASES)
                         or DUPLICATE_TITLE.lower() in said.lower(),
            "token_rejected": any(phrase in said.lower()
                                  for phrase in TOKEN_REJECTED_PHRASES),
            "title": said.split("\n")[0] if said else "",
            "message": said,
        }

    #: The backdrop the dialog puts over the page. Named separately from the panel because
    #: it is the backdrop that blocks clicks and it outlives the panel by a frame or two.
    #: Scoped to the ALERT's own backdrop. The invite dialog is a cdk overlay too, so
    #: waiting for every .cdk-overlay-backdrop to go would be waiting for a dialog this
    #: never opened. The live markup gives the alert both classes:
    #: class="cdk-overlay-backdrop alert-dialog-backdrop cdk-overlay-backdrop-showing"
    ALERT_BACKDROP = ".alert-dialog-backdrop"

    def alert_text(self) -> str:
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const box = document.querySelector('.alert-dialog-panel');
              return box ? t(box.innerText) : '';
            }""") or ""

    def dismiss_alert(self) -> "UserManagementPage":
        """Close the confirmation dialog, and prove its backdrop has gone.

        The backdrop is the part that matters. It covers the whole page, so while it is
        there every later click waits thirty seconds for an element it can see and cannot
        reach -- and the failure surfaces wherever the test happened to go next. TC_037
        invited a Store Manager successfully and then reported "could not invite a Store
        Manager", because the step that failed was the one AFTER the invitation.

        Which is also why this no longer swallows the timeout. A dismiss that quietly did
        not work hands the next step a page it cannot use and no idea why; saying so here
        costs one honest failure instead of one misleading one.
        """
        if not self.is_visible(self.ALERT, timeout=500):
            return self

        # The named buttons first, then whatever the panel offers. The labels are the
        # portal's and they change -- "Go Back to User Management" is one of them -- so a
        # list of known words cannot be the only way out.
        for label in (INVITED_DISMISS, "Close", "OK", "Done", "Cancel"):
            selector = f".alert-dialog-panel button:has-text('{label}')"
            if self.is_visible(selector, timeout=800):
                self.click(selector)
                break
        else:
            any_button = ".alert-dialog-panel button"
            if self.is_visible(any_button, timeout=800):
                self.narrate("Closing the dialog with its only button")
                self.page.locator(any_button).first.click()
            else:
                self.press("Escape")

        try:
            self.page.locator(self.ALERT).first.wait_for(state="hidden", timeout=10_000)
        except Exception:
            pass

        # The backdrop, which outlives the panel by a frame or two and is what actually
        # blocks the next click. Scoped to the ALERT's own backdrop: the invite dialog is
        # a cdk overlay too, and waiting for every cdk backdrop to go would be waiting for
        # a dialog this method was never asked to close.
        if self.is_visible(self.ALERT_BACKDROP, timeout=300):
            self.page.keyboard.press("Escape")
        self.wait_for(
            lambda: (not self.is_visible(self.ALERT_BACKDROP, timeout=300)) or None,
            timeout=10_000,
            what="the confirmation dialog's backdrop to clear. It covers the whole page, "
                 "so nothing can be clicked until it does",
        )
        return self.settle()

    def dialog_is_open(self) -> bool:
        return self.is_visible(self.DIALOG, timeout=1_000)

    def secondary_button_text(self) -> str:
        """Whether the left-hand button currently says Cancel or Back.

        It is the same element throughout, and on the second step it steps BACKWARDS
        rather than closing. Clicking it there and assuming the dialog has gone leaves
        a backdrop over the whole page, and the next thing the test tries to click is
        blocked by an overlay it cannot see.
        """
        return (self.text_of(self.CANCEL, timeout=2_000)
                if self.is_visible(self.CANCEL, timeout=1_500) else "")

    def cancel_invite(self) -> "UserManagementPage":
        """Close the dialog, whatever step it is on, and prove it has gone.

        Three things have to be true for this to work, and each was learned by watching
        it fail:

        * the role dropdown must be shut first, or it covers the footer and the click
          lands on a role option instead of the button
        * the secondary button is Back on the second step, not Cancel, so pressing it
          once does not necessarily close anything
        * the dialog is opened with disableClose, so Escape does nothing at all

        The backdrop is the reliable way out: the component closes on a backdrop click
        anywhere outside the dialog itself, so this clicks its top-left corner.
        """
        self.close_role_dropdown()

        for _ in range(3):
            if not self.dialog_is_open():
                return self
            label = self.secondary_button_text()
            if label and "cancel" in label.lower():
                self.click(self.CANCEL)
            elif label:
                self.click(self.CANCEL)      # Back: step out, then try again
            else:
                break
            try:
                self.page.locator(self.DIALOG).first.wait_for(
                    state="hidden", timeout=3_000)
                return self
            except Exception:
                continue

        if self.dialog_is_open() and self.is_visible(self.DIALOG_BACKDROP, timeout=1_000):
            # Away from the dialog, which is centred: the handler ignores any click whose
            # target is inside .invite-dialog.
            self.page.locator(self.DIALOG_BACKDROP).first.click(
                position={"x": 5, "y": 5})
        try:
            self.page.locator(self.DIALOG).first.wait_for(state="hidden", timeout=8_000)
        except Exception:
            pass
        return self
