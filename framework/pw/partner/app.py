"""The facade a partner test works through.

Deliberately NOT the merchant's App. The two portals share a URL and nothing else that
matters: the merchant's facade offers transactions, payouts, stores and approvals, none of
which a partner has, and its sidebar component refuses partner navigation outright. One
facade carrying both would mean every screen on it existed for only half its callers, and a
test would have no way of knowing which half it was in.

So a partner test asks for ``partner`` and gets this, and nothing it can reach belongs to
the other portal.
"""
from __future__ import annotations

from functools import cached_property

from playwright.sync_api import Page

from framework.pw.partner.pages import (
    PartnerCommissions,
    PartnerCompanyProfile,
    PartnerDashboard,
    PartnerMerchantOverview,
    PartnerPage,
)


class PartnerApp:
    """Every screen the Partner portal has, on one signed-in partner tab."""

    def __init__(self, page: Page) -> None:
        self.page = page

    @cached_property
    def any_page(self) -> PartnerPage:
        """The navigation and waiting every partner screen shares."""
        return PartnerPage(self.page)

    @cached_property
    def dashboard(self) -> PartnerDashboard:
        return PartnerDashboard(self.page)

    @cached_property
    def merchants(self) -> PartnerMerchantOverview:
        return PartnerMerchantOverview(self.page)

    @cached_property
    def commissions(self) -> PartnerCommissions:
        return PartnerCommissions(self.page)

    @cached_property
    def company_profile(self) -> PartnerCompanyProfile:
        return PartnerCompanyProfile(self.page)

    # ------------------------------------------------------------------ navigation

    def goto(self, hash_route: str) -> "PartnerApp":
        """Go anywhere, including somewhere a partner is not supposed to be.

        Needed in both directions: to reach a partner screen, and to try a MERCHANT route
        and find out what the portal does about it. The second is the more interesting
        question and there is nowhere else to ask it from.
        """
        self.any_page.goto(hash_route)
        return self

    def landed_on(self) -> str:
        return self.any_page.landed_on()

    def rail(self) -> list[str]:
        """What the partner's navigation offers, read without the merchant's component.

        The merchant Sidebar knows a fixed list of merchant modules and rejects everything
        else, so it cannot answer this question for a partner. Read from the rail itself.
        """
        return [t for t in self.page.evaluate(
            r"""() => {
              const rail = document.querySelector(
                'div.sidebar .sidebar-wrapper, sidebar-cmp, app-sidebar, aside, nav');
              if (!rail) return [];
              return [...rail.querySelectorAll('a, li, [routerlink]')]
                .map(el => (el.innerText || '').replace(/\s+/g, ' ').trim())
                .filter(t => t && t.length < 34)
                .filter((s, i, a) => a.indexOf(s) === i);
            }""") or [] if t]

    def entitlements(self) -> list[dict]:
        """What the portal STORED for this partner: ``[{'name', 'route', 'type'}]``.

        Read from the localStorage menu the login response writes. It is the same storage
        the merchant portal uses, because it is written by the server rather than by either
        application -- and it carries more than a list of names::

            {"nodeName": "Company Profile",
             "nodeInfo": {"type": "sub-menu", "menuLink": "/partner/profile"}}

        The route is the useful part. It means "is this partner entitled to X" and "where
        does X live" have one answer instead of two, and a check can follow the portal's
        own link rather than a route guessed here. The first version of this reader looked
        for keys called name/label/title and found none, because the key is nodeName.
        """
        return [e for e in self.page.evaluate(
            r"""() => {
              const raw = localStorage.getItem('menuItemsFormatted')
                       || localStorage.getItem('menuItems') || '';
              if (!raw) return [];
              try {
                const found = [];
                const walk = node => {
                  if (!node) return;
                  if (Array.isArray(node)) return node.forEach(walk);
                  if (typeof node !== 'object') return;
                  if (typeof node.nodeName === 'string' && node.nodeName.trim()) {
                    const info = node.nodeInfo || {};
                    found.push({
                      name: node.nodeName.trim(),
                      route: (info.menuLink || '').trim(),
                      type: (info.type || '').trim(),
                    });
                  }
                  Object.values(node).forEach(walk);
                };
                walk(JSON.parse(raw));
                const seen = new Set();
                return found.filter(e => !seen.has(e.name) && seen.add(e.name));
              } catch (e) { return []; }
            }""") or [] if e.get("name")]

    def entitled_modules(self) -> list[str]:
        """Just the names, for a caller that only wants to know what is granted."""
        return [e["name"] for e in self.entitlements()]

    def route_for(self, module: str) -> str:
        """Where the portal itself says a module lives, or "" when it does not say.

        Following the portal's own link beats guessing a route: /partner/company-profile
        looks obvious and does not exist, while the real one is /partner/profile.
        """
        for entry in self.entitlements():
            if entry["name"].strip().lower() == module.strip().lower():
                return entry["route"]
        return ""
