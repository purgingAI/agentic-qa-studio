"""The Partner portal's screens.

A partner is not a merchant with different permissions -- it is a different product reached
through the same URL. Signing in with partner credentials lands on ``#/partner/dashboard``
and offers merchants, commissions and a company profile where a merchant has transactions,
stores and payouts. Nothing of the merchant's navigation applies.

That is not a judgement, it is measured. Asked to take a partner to Merchant Overview, the
merchant portal's own Sidebar component refuses::

    ValueError: Unknown sidebar item 'Merchant Overview'. Known items: Business Overview,
    Dashboard, Knowledge Hub, Manage Approvals, Notifications, Payouts, Settlements,
    Store List, Support, Transactions, VAT

It carries the merchant's modules as a fixed list. So the partner portal gets its own page
objects here rather than borrowed ones, which is also what Mira asked for.

The map, read from the live portal rather than guessed:

    /partner/dashboard          KPI cards, Quick Partner Metrics, Merchant Referral
                                Summary, Top 5 Merchants, Invite Merchant
    /partner/merchant-overview  the partner's merchants, with two tabs and an export
    /partner/commissions        one row per month, with a payout status
    /partner/profile            the partner's own company details and Partner ID
    /partner/support            contact cards
    /partner/knowledge-hub      the same content the merchant portal carries

One thing every test here has to respect: THIS partner has no merchants. Total Merchants
reads 0 and Merchant Overview says "No merchants found". A screen with nothing in it is the
normal case on this account, so a check that only works when there is data has to say so
and skip rather than fail.
"""
from __future__ import annotations

import re

from framework.pw.base_page import BasePage


class PartnerPage(BasePage):
    """What every partner screen shares."""

    #: Each screen lives under this. A route that does not exist redirects to one that
    #: does -- /partner/merchants lands on /partner/merchant-overview -- so arriving
    #: somewhere is not proof of having gone where you asked.
    HOME = "/partner/dashboard"

    #: The date control in the top bar. Its words differ by screen: "Month October 2026"
    #: on the dashboard, "Calendar All Time" on Merchant Overview, "Year 2026" on
    #: Commissions.
    FILTER = "div.navbar-date-filter"
    FILTER_TITLE = "div.navbar-date-filter .filter-title"
    FILTER_VALUE = "div.navbar-date-filter .filter-value"

    def landed_on(self) -> str:
        """The route actually reached, which is not always the one asked for."""
        return (self.page.url or "").split("#")[-1]

    def is_partner_portal(self) -> bool:
        return self.landed_on().startswith("/partner/")

    def date_filter(self) -> dict:
        """``{'title': 'Month', 'value': 'October 2026'}``, or empty where there is none.

        Two different markups behind the same top bar, which is why this reads rather than
        assumes. The dashboard and Merchant Overview use ``.filter-title`` / ``.filter-value``;
        Commissions uses a year selector of its own::

            <div class="navbar-date-filter"><div class="year-selector">
              <span class="year-label">Year</span><span class="year-value">2026</span>

        An earlier version knew only the first and waited thirty seconds on Commissions for
        an element that is not there.
        """
        if not self.is_visible(self.FILTER, timeout=1_500):
            return {}
        found = self.page.evaluate(
            r"""(sel) => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const bar = document.querySelector(sel);
              if (!bar) return {};
              const pick = (...names) => {
                for (const n of names) {
                  const el = bar.querySelector(n);
                  if (el && t(el.innerText)) return t(el.innerText);
                }
                return '';
              };
              return {
                title: pick('.filter-title', '.year-label'),
                value: pick('.filter-value', '.year-value'),
              };
            }""", self.FILTER) or {}
        return {"title": found.get("title", ""), "value": found.get("value", "")}


class PartnerDashboard(PartnerPage):
    """Partner Metrics -- what the partner earns and how their merchants are doing."""

    route = "/partner/dashboard"

    KPI_CARD = "div.kpi-card"
    SECTION_TITLE = "span.section-card__title, .section-card__header"
    METRIC_ROW = "div.metric-row"
    TOP_MERCHANTS = "table.merchants-table"
    INVITE = "button:has-text('Send Invite')"

    #: Today / This Week / This Month, which re-cut the figures.
    PERIOD = "button:has-text('Today'), button:has-text('This Week'), button:has-text('This Month')"

    def wait_ready(self) -> "PartnerDashboard":
        self.goto(self.route)
        self.wait_for(lambda: self.says("Total Merchants") or None, timeout=40_000,
                      what="the partner dashboard figures")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.KPI_CARD, timeout=10_000)

    def kpis(self) -> list[dict]:
        """The three headline cards, as ``[{'label', 'value', 'trend', 'badge'}]``."""
        return self.page.evaluate(
            r"""(sel) => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              return [...document.querySelectorAll(sel)].map(card => ({
                label: t((card.querySelector('.kpi-card__label') || {}).innerText),
                value: t((card.querySelector('.kpi-card__value') || {}).innerText),
                trend: t((card.querySelector('.kpi-card__trend') || {}).innerText),
                badge: t((card.querySelector('.kpi-card__badge') || {}).innerText),
              })).filter(c => c.label);
            }""", self.KPI_CARD) or []

    def kpi(self, label: str) -> dict | None:
        for card in self.kpis():
            if label.lower() in card["label"].lower():
                return card
        return None

    def quick_metrics(self) -> dict:
        """The Quick Partner Metrics list, as ``{'Total commission': '0.00', ...}``.

        A second statement of what the cards above say. The two are produced separately,
        so whether they agree is worth asking -- it is the one thing on this screen that
        can be checked without knowing what the right answer is.
        """
        return self.page.evaluate(
            r"""(sel) => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const out = {};
              document.querySelectorAll(sel).forEach(row => {
                const text = t(row.innerText);
                // "Total commission 0.00" -- the value is the last token.
                const m = text.match(/^(.*?)\s+([\d.,]+%?)$/);
                if (m) out[m[1].trim()] = m[2].trim();
              });
              return out;
            }""", self.METRIC_ROW) or {}

    def referral_summary(self) -> dict:
        """Total Referred / Activated / Under Review / Rejected-Closed / Conversion Rate.

        Values keep whatever the portal shows, including the "(0%)" beside a count, since
        whether the percentage agrees with the count is exactly what a check wants to ask.
        """
        body = self.body_text()
        wanted = ["Total Referred", "Activated", "Under Review", "Rejected/Closed",
                  "Conversion Rate"]
        out = {}
        for name in wanted:
            match = re.search(rf"{re.escape(name)}\s+([\d.,]+\s*(?:\([\d.]+%\))?|[\d.]+%)",
                              body)
            if match:
                out[name] = match.group(1).strip()
        return out

    def top_merchants(self) -> list[dict]:
        """The Top 5 Merchants table. Empty on a partner with no merchants."""
        return self.page.evaluate(
            r"""(sel) => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const table = document.querySelector(sel);
              if (!table) return [];
              const heads = [...table.querySelectorAll('th')].map(th => t(th.innerText));
              return [...table.querySelectorAll('tbody tr')]
                .filter(tr => !/no data/i.test(tr.innerText || ''))
                .map(tr => {
                  const cells = [...tr.querySelectorAll('td')];
                  const row = {};
                  heads.forEach((h, i) => { row[h] = cells[i] ? t(cells[i].innerText) : ''; });
                  return row;
                });
            }""", self.TOP_MERCHANTS) or []

    def top_merchant_columns(self) -> list[str]:
        return [c for c in self.texts_of(f"{self.TOP_MERCHANTS} th") if c.strip()]

    def says_no_merchant_data(self) -> bool:
        """Whether the Top 5 table is showing its empty state rather than being broken."""
        return bool(self.page.evaluate(
            "(sel) => { const t = document.querySelector(sel);"
            "  return !!t && /no data|no merchant/i.test(t.innerText || ''); }",
            self.TOP_MERCHANTS))

    def periods_offered(self) -> list[str]:
        return [t.strip() for t in self.texts_of(self.PERIOD) if t.strip()]

    def can_invite_a_merchant(self) -> bool:
        return self.is_visible(self.INVITE, timeout=2_000)


class PartnerMerchantOverview(PartnerPage):
    """The partner's merchants -- who they referred and how far each one has got."""

    route = "/partner/merchant-overview"

    TABLE = "table.user-table"
    SEARCH = "input[placeholder*='Merchant Name'], input[placeholder*='Search']"
    EXPORT = "button:has-text('Export')"
    TAB = ("button:has-text('Merchant Onboarding Overview'), "
           "button:has-text('Merchant Transaction Overview')")
    INVITED = "button:has-text('Merchant Invited')"

    def wait_ready(self) -> "PartnerMerchantOverview":
        self.goto(self.route)
        self.wait_visible(self.TABLE, timeout=40_000, what="the merchant table")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.TABLE, timeout=10_000)

    def columns(self) -> list[str]:
        return [c.strip() for c in self.texts_of(f"{self.TABLE} th") if c.strip()]

    def merchants(self) -> list[dict]:
        return self.page.evaluate(
            r"""(sel) => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const table = document.querySelector(sel);
              if (!table) return [];
              const heads = [...table.querySelectorAll('th')].map(th => t(th.innerText));
              return [...table.querySelectorAll('tbody tr')]
                .filter(tr => tr.querySelectorAll('td').length >= heads.length)
                .map(tr => {
                  const cells = [...tr.querySelectorAll('td')];
                  const row = {};
                  heads.forEach((h, i) => { row[h] = cells[i] ? t(cells[i].innerText) : ''; });
                  return row;
                });
            }""", self.TABLE) or []

    def is_empty(self) -> bool:
        return self.says("No merchants found") or not self.merchants()

    def tabs(self) -> list[str]:
        return [t.strip() for t in self.texts_of(self.TAB) if t.strip()]

    def can_search(self) -> bool:
        return self.is_visible(self.SEARCH, timeout=2_000)

    def can_export(self) -> bool:
        return self.is_visible(self.EXPORT, timeout=2_000)


class PartnerCommissions(PartnerPage):
    """What the partner is owed, month by month.

    The one screen on this account with real data: nine rows, January to September 2026.
    """

    route = "/partner/commissions"

    TABLE = "table.user-table"
    ROW = "table.user-table tbody tr"
    STATUS_BADGE = "span.status-badge, .status-badge"

    def wait_ready(self) -> "PartnerCommissions":
        self.goto(self.route)
        self.wait_visible(self.TABLE, timeout=40_000, what="the commission table")
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.TABLE, timeout=10_000)

    def columns(self) -> list[str]:
        return [c.strip() for c in self.texts_of(f"{self.TABLE} th") if c.strip()]

    def rows(self) -> list[dict]:
        """Every commission row, keyed by column heading."""
        return self.page.evaluate(
            r"""(sel) => {
              const t = s => (s || '').replace(/\s+/g, ' ').trim();
              const table = document.querySelector(sel);
              if (!table) return [];
              const heads = [...table.querySelectorAll('th')].map(th => t(th.innerText));
              return [...table.querySelectorAll('tbody tr')]
                .filter(tr => tr.querySelectorAll('td').length >= 2)
                .map(tr => {
                  const cells = [...tr.querySelectorAll('td')];
                  const row = {};
                  heads.forEach((h, i) => { row[h] = cells[i] ? t(cells[i].innerText) : ''; });
                  row._clickable = tr.className.includes('clickable');
                  return row;
                });
            }""", self.TABLE) or []

    def statuses(self) -> list[str]:
        return [s.strip() for s in self.texts_of(self.STATUS_BADGE) if s.strip()]

    def year(self) -> str:
        """The year the table is showing, from the top-bar filter."""
        return (self.date_filter().get("value") or "").strip()


class PartnerCompanyProfile(PartnerPage):
    """The partner's own company details, and their Partner ID."""

    route = "/partner/profile"

    DETAIL_ROW = "div.detail-row"
    SECTION = "h2, h3, .section-title"

    #: What the screen says when the call behind it did not answer.
    FAILED = "Failed to load profile data"

    def failed_to_load(self) -> bool:
        """Whether the portal itself says it could not fetch the profile.

        Worth asking before waiting forty seconds for details that are not coming. The
        screen states this plainly, and a check that timed out instead would report "the
        company details never appeared" -- true, and useless, because it hides the portal
        having already explained why.
        """
        return self.FAILED.lower() in self.body_text().lower()

    def wait_ready(self) -> "PartnerCompanyProfile":
        """Open the profile, allowing for the portal failing to fetch it.

        Does NOT raise when the fetch fails: that is a finding for a test to report, not
        a fixture error. A fixture that blew up here would take every check in TC_P04 down
        with it as an ERROR, and errors read as "the suite is broken" rather than as "the
        product could not load this".
        """
        self.goto(self.route)
        self.wait_for(
            lambda: (self.is_visible(self.DETAIL_ROW, timeout=500)
                     or self.failed_to_load()) or None,
            timeout=40_000,
            what="the company details, or the portal saying it could not load them",
        )
        return self.settle()

    def is_loaded(self) -> bool:
        return self.is_visible(self.DETAIL_ROW, timeout=10_000)

    def details(self) -> dict:
        """Every ``Label: Value`` pair on the page.

        The rows render as one element holding both, so they are split on the first colon
        rather than read from separate cells -- an address with a colon in it keeps the
        rest of itself.
        """
        pairs = self.page.evaluate(
            r"""(sel) => [...document.querySelectorAll(sel)]
                 .map(e => (e.innerText || '').replace(/\s+/g, ' ').trim())
                 .filter(Boolean)""", self.DETAIL_ROW) or []
        out = {}
        for text in pairs:
            label, sep, value = text.partition(":")
            if sep and label.strip():
                out[label.strip()] = value.strip()
        return out

    def sections(self) -> list[str]:
        return [s.strip() for s in self.texts_of(self.SECTION) if s.strip()]

    def partner_id(self) -> str:
        return self.details().get("Partner ID", "")

    def status(self) -> str:
        return self.details().get("Status", "")
