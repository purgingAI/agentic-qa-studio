"""Another user's profile -- the screen behind clicking a name in the role list.

    #/user-management-profile/<role>/<uuid>
    Settings > User Management > Sub-Admins > Profile

Not to be confused with ``user_profile_page.py``, which is the signed-in user's own
settings. This one is what a merchant Admin sees when they open somebody else:

    Personal Details   Full Name, Role, Email, Phone number
    Stores             the stores assigned to them, with platform badges
    Login History      "No login history available." until they have signed in
    Permissions        "Manage what this user can access and modify."
                       a platform tab, then a Capability / Status table:
                         Initiate Refund (L1)   Yes
                         Approve Refund (L2)    Yes

The permissions table is the part worth reading carefully. It is the only place in the
portal that states, in one view, what a particular person may actually do -- so it is where
a merchant looks before deciding whether somebody's access is right, and where a wrong
answer costs the most.

Read from the live markup rather than mirrored from a similar screen.
"""
from __future__ import annotations

import re

from framework.pw.base_page import BasePage


class ManagedUserProfile(BasePage):
    """One user's profile, as an administrator sees it."""

    route = "/user-management-profile"

    ROOT = "div.profile-container, div.user-profile, main"

    #: Sections are laid out as a label beside its value rather than as a table, so the
    #: pairs are read from the text rather than from a row structure.
    SECTION_HEADING = "h1, h2, h3, h4, .section-title"

    #: The permissions block, read from the live markup. It is NOT a <table> -- there is no
    #: <table> anywhere on this page. It is a div grid with ``ump-`` classes::
    #:
    #:     div.ump-perm-table
    #:       div.ump-perm-row.ump-perm-head   Capability | Status
    #:       div.ump-perm-row                 Initiate Refund (L1) | Yes
    #:
    #: The first version of this looked for a table whose header said "Capability", found
    #: none, and reported that the profile "lists no capability at all" -- which would have
    #: been a serious finding about a screen that was displaying them perfectly.
    PERMISSION_ROW = "div.ump-perm-table div.ump-perm-row:not(.ump-perm-head)"
    PERMISSION_NAME = "span.ump-perm-col-cap"
    PERMISSION_STATUS = "span.ump-perm-col-status"

    #: The platform tabs above the capability list. Real tabs, so the selected one is
    #: readable from aria-selected rather than from a class name.
    PLATFORM_TAB = "div.ump-segmented button[role='tab'], button.ump-segment"

    def wait_ready(self) -> "ManagedUserProfile":
        self.wait_for(lambda: ("user-management-profile" in (self.page.url or "")) or None,
                      timeout=20_000, what="the user's profile to open")
        self.wait_for(lambda: self.body_text() or None, timeout=20_000,
                      what="the profile to render")
        return self.settle()

    def is_loaded(self) -> bool:
        return "user-management-profile" in (self.page.url or "")

    def user_id(self) -> str:
        """The uuid in the route, which is the only stable identifier on this screen."""
        match = re.search(r"/user-management-profile/[^/]+/([0-9a-f-]+)",
                          self.page.url or "")
        return match.group(1) if match else ""

    # --------------------------------------------------------------- the details

    def details(self) -> dict:
        """The Personal Details pairs, as ``{'Full Name': 'Auto Tester', ...}``.

        Read by walking the rendered text between the known labels, because the markup
        puts each label and value in sibling elements with no shared row -- so there is no
        structure to key on, only order.
        """
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const wanted = ['Full Name', 'Role', 'Email', 'Phone number', 'Phone Number'];
              const out = {};
              const nodes = [...document.querySelectorAll('div, span, p, li, label')]
                .filter(e => e.children.length === 0);
              nodes.forEach((node, i) => {
                const label = t(node.innerText);
                if (!wanted.includes(label)) return;
                // The value is the next leaf with text that is not itself a label.
                for (let j = i + 1; j < Math.min(i + 6, nodes.length); j++) {
                  const value = t(nodes[j].innerText);
                  if (value && !wanted.includes(value)) { out[label] = value; break; }
                }
              });
              return out;
            }""") or {}

    def shows(self, value: str) -> bool:
        """Whether a value appears anywhere on the profile."""
        return bool(value) and value.lower() in self.body_text().lower()

    def assigned_stores(self) -> list[str]:
        """The stores named in the Stores section."""
        return [s for s in self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const all = [...document.querySelectorAll('div, span, li, h3, h4')];
              const head = all.find(e => t(e.innerText) === 'Stores');
              if (!head) return [];
              // Everything between Stores and the next section heading.
              const stop = ['Login History', 'Permissions', 'Personal Details'];
              const out = [];
              let node = head.nextElementSibling;
              while (node && !stop.includes(t(node.innerText))) {
                const text = t(node.innerText);
                if (text && !stop.some(s => text.startsWith(s))) out.push(text);
                node = node.nextElementSibling;
              }
              return out;
            }""") or [] if s]

    def has_login_history(self) -> bool:
        """Whether this user has ever signed in, as the profile reports it."""
        return "no login history" not in self.body_text().lower()

    # --------------------------------------------------------------- permissions

    def permission_platforms(self) -> list[str]:
        """The platforms the permissions section can be read for."""
        return [t.strip() for t in self.texts_of(self.PLATFORM_TAB) if t.strip()]

    def selected_permission_platform(self) -> str:
        """Which platform's capabilities are currently on screen.

        Read from ``aria-selected`` rather than from a class, because that is the portal's
        own statement of which tab is chosen and it is what a screen reader is told.
        """
        return (self.page.evaluate(
            r"""(selector) => {
              const tab = [...document.querySelectorAll(selector)]
                .find(b => b.getAttribute('aria-selected') === 'true');
              return tab ? (tab.innerText || '').replace(/\s+/g, ' ').trim() : '';
            }""", self.PLATFORM_TAB) or "")

    def choose_permission_platform(self, name: str) -> "ManagedUserProfile":
        """Switch the capability list to another platform, and wait until it has."""
        import re as _re
        self.page.locator(self.PLATFORM_TAB).filter(
            has_text=_re.compile(rf"^\s*{_re.escape(name)}\s*$")
        ).first.click()
        self.wait_for(
            lambda: (self.selected_permission_platform().lower() == name.lower()) or None,
            timeout=8_000,
            what=f"the permissions to switch to {name!r}",
        )
        return self.settle()

    def permissions(self) -> list[dict]:
        """The capability list, as ``[{'capability': ..., 'status': ...}]``.

        The only place in the portal that states what one person may actually do, which is
        where a merchant looks before deciding whether somebody's access is right.

        Read from the div grid the portal actually renders. There is no ``<table>`` on this
        page at all -- an earlier version looked for one, found none, and concluded the
        profile listed no capabilities, which would have been a serious finding about a
        screen that was displaying them correctly.
        """
        return self.page.evaluate(
            r"""(sel) => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              return [...document.querySelectorAll(sel.row)].map(row => {
                const cap = row.querySelector(sel.name);
                const status = row.querySelector(sel.status);
                return {capability: cap ? t(cap.innerText) : '',
                        status: status ? t(status.innerText) : ''};
              }).filter(r => r.capability);
            }""",
            {"row": self.PERMISSION_ROW, "name": self.PERMISSION_NAME,
             "status": self.PERMISSION_STATUS}) or []

    def status(self) -> str:
        """The user's own status as the profile shows it -- Invited, Active, Disabled."""
        for word in ("Invited", "Active", "Disabled", "Inactive", "Expired"):
            if re.search(rf"\b{word}\b", self.body_text()):
                return word
        return ""
