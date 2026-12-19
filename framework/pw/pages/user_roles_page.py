"""User Roles (``#/user-roles``), on the Playwright engine.

A read-only permission matrix: one column per role, one row per action, and a Yes or No at
every intersection. That is what a role is on this screen -- a name plus a set of granted
actions.

Read-only is not an assumption, it is what the shipped code does. ``createBizRole``,
``onPermissionSelectionChange``, ``isRolePermissionEditable`` and ``getPermissionCount``
each appear exactly once in the whole bundle, at their own definitions, with no call site in
any template. ``canCreate`` is computed on init and then never used. So there is no Create,
Edit or Delete Role control to test, and a test looking for one would be testing a feature
that has not shipped.

The API behind it is tree-shaped -- portal, menu, sub-menu and action nodes with parent
links -- and the component flattens it: it keeps only ``type === "action"`` nodes, drops
anything whose name begins "UM", and labels each one ``"<nodeName> <parentName>"``. So the
rows are actions, never a hierarchy, however the data arrives.

One trap worth stating. The Platform control offers OpenWallet Biz Online and OpenWallet Biz App, and
only the first loads anything: choosing the App opens a coming-soon dialog and returns
without touching the matrix. A test that switches platform and then asserts the matrix
changed would be asserting against a dialog.
"""
from __future__ import annotations

from framework.pw.base_page import BasePage

#: The platform that actually has data. The other opens a coming-soon dialog.
PORTAL_PLATFORM = "OpenWallet Biz Online"
APP_PLATFORM = "OpenWallet Biz App"

#: Roles the product itself does not treat as real. The invite dialog drops any role
#: whose normalised name contains one of these, so they cannot be given to anybody --
#: which means an empty permission row for one of them says nothing about the product.
NOT_REAL_ROLES = ("merchantadmin", "testing")


def is_a_real_role(name: str) -> bool:
    normalised = (name or "").lower().replace(" ", "").replace("-", "").replace("_", "")
    return bool(normalised) and not any(bad in normalised for bad in NOT_REAL_ROLES)


#: The only two values a permission cell may hold.
GRANTED = "Yes"
DENIED = "No"


class UserRolesPage(BasePage):
    name = "User Roles"
    route = "/user-roles"

    ROOT = "div.main-container.user-roles-page"
    TABLE = "table.user-table.roles-table"
    ROLE_HEADER = "table.roles-table thead th.role-col"
    ROW = "table.roles-table tbody tr"
    ACTION_CELL = "td.feature-col"
    PERMISSION = "td.role-col span.permission-label"

    PLATFORM_TOGGLE = "div.platform-toggle div.segmented-control"
    PLATFORM_BUTTON = "div.platform-toggle div.segmented-control button.segment"

    def wait_ready(self) -> "UserRolesPage":
        self.wait_visible(f"{self.ROW}", timeout=40_000,
                          what="a row in the roles matrix")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.TABLE, timeout=15_000)

    # ----------------------------------------------------------------- read

    def roles(self) -> list[str]:
        """The role names across the top, in the order the matrix shows them."""
        self.focus(self.TABLE)
        return [r for r in self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              return Array.from(document.querySelectorAll(
                'table.roles-table thead th.role-col')).map(th => t(th.innerText));
            }""") or [] if r]

    def matrix(self) -> list[dict]:
        """Every row, as ``{'action': str, 'permissions': {role: 'Yes'|'No'}}``.

        Roles are keyed by the header text at the same column index, so a row whose cells do
        not line up with the headers shows as a shorter dictionary rather than as silently
        shifted values. That distinction matters here: a permission matrix that is off by one
        column grants the wrong people the wrong things and looks entirely normal.
        """
        self.focus(self.TABLE)
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const headers = Array.from(document.querySelectorAll(
                'table.roles-table thead th.role-col')).map(th => t(th.innerText));
              return Array.from(document.querySelectorAll('table.roles-table tbody tr'))
                .map(tr => {
                  const action = tr.querySelector('td.feature-col');
                  const cells = Array.from(tr.querySelectorAll('td.role-col'));
                  const permissions = {};
                  cells.forEach((td, i) => {
                    const label = td.querySelector('span.permission-label');
                    if (i < headers.length) {
                      permissions[headers[i]] = label ? t(label.innerText) : '';
                    }
                  });
                  return {
                    action: action ? t(action.innerText) : '',
                    cells: cells.length,
                    permissions: permissions,
                  };
                })
                .filter(row => row.action);
            }""") or []

    def actions(self) -> list[str]:
        return [row["action"] for row in self.matrix()]

    def permissions_for(self, role: str) -> dict:
        """Every action, and whether this role may do it."""
        return {row["action"]: row["permissions"].get(role, "")
                for row in self.matrix()}

    def granted_to(self, role: str) -> list[str]:
        return [action for action, value in self.permissions_for(role).items()
                if value == GRANTED]

    # -------------------------------------------------------------- platform

    def platforms(self) -> list[str]:
        return [t for t in self.texts_of(self.PLATFORM_BUTTON) if t]

    def selected_platform(self) -> str:
        return self.page.evaluate(
            r"""() => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const on = document.querySelector(
                'div.platform-toggle div.segmented-control button.segment.active');
              return on ? t(on.innerText) : '';
            }""") or ""

    def choose_platform(self, name: str) -> "UserRolesPage":
        """Switch platform. Note that only OpenWallet Biz Online actually loads anything."""
        self.narrate(f"Switching platform to {name}")
        self.click(f"{self.PLATFORM_BUTTON}:has-text('{name}')")
        return self.settle()
