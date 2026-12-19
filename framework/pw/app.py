"""The application facade for the Playwright engine.

Same shape as the Selenium one, so a converted test reads almost identically and the
migration stays a mechanical change rather than a rewrite of intent.

Every screen is a cached_property, so a test that never opens Payouts never builds a
PayoutPage, and one that reads the Store List twice gets the same object both times.

GENERATED. This file is rebuilt from the page objects present under framework/pw/pages and
framework/pw/components, because eight people converting screens in parallel each adding a
line here is eight chances to overwrite one another. Add a page object and regenerate;
do not hand-edit.
"""
from __future__ import annotations

from functools import cached_property

from playwright.sync_api import Page

from framework.pw.base_page import BasePage
from framework.pw.components.ag_grid import AgGrid
from framework.pw.components.html_table import HtmlTable
from framework.pw.components.sidebar import Sidebar
from framework.pw.pages.add_store_sidebar import AddStoreSidebar
from framework.pw.pages.beneficiaries_page import BeneficiariesPage
from framework.pw.pages.dashboard_page import DashboardPage
from framework.pw.pages.login_page import LoginPage
from framework.pw.pages.managed_user_profile import ManagedUserProfile
from framework.pw.pages.manage_approvals_page import ManageApprovalsPage
from framework.pw.pages.create_payout_page import CreatePayoutPage
from framework.pw.pages.payout_history_page import PayoutHistoryPage
from framework.pw.pages.notifications_page import NotificationsPage
from framework.pw.pages.payout_page import PayoutPage
from framework.pw.pages.upcoming_payments import UpcomingPaymentsCalendar
from framework.pw.pages.refund_page import AuthPopup
from framework.pw.pages.refund_page import RefundPanel
from framework.pw.pages.refund_page import TransactionDetailDrawer
from framework.pw.pages.role_table_page import RoleTablePage
from framework.pw.pages.settlements_page import SettlementsPage
from framework.pw.pages.store_detail_panel import StoreDetailPanel
from framework.pw.pages.store_list_page import StoreListPage
from framework.pw.pages.transactions_page import TransactionsPage
from framework.pw.pages.user_management_page import UserManagementPage
from framework.pw.pages.user_profile_page import UserProfilePage
from framework.pw.pages.user_roles_page import UserRolesPage
from framework.pw.pages.vat_page import BusinessOverviewPage, VatInvoicePage


class App:
    def __init__(self, page: Page) -> None:
        self.page = page

    @cached_property
    def _any_page(self) -> BasePage:
        """A bare page object, for the navigation and waiting every screen shares."""
        return BasePage(self.page)

    @cached_property
    def add_store(self) -> AddStoreSidebar:
        return AddStoreSidebar(self.page)

    @cached_property
    def ag_grid(self) -> AgGrid:
        return AgGrid(self.page)

    @cached_property
    def approvals(self) -> ManageApprovalsPage:
        return ManageApprovalsPage(self.page)

    @cached_property
    def auth_popup(self) -> AuthPopup:
        return AuthPopup(self.page)

    @cached_property
    def beneficiaries(self) -> BeneficiariesPage:
        return BeneficiariesPage(self.page)

    @cached_property
    def dashboard(self) -> DashboardPage:
        return DashboardPage(self.page)

    @cached_property
    def html_table(self) -> HtmlTable:
        return HtmlTable(self.page)

    @cached_property
    def login(self) -> LoginPage:
        return LoginPage(self.page)

    @cached_property
    def notifications(self) -> NotificationsPage:
        return NotificationsPage(self.page)

    @cached_property
    def vat(self) -> VatInvoicePage:
        return VatInvoicePage(self.page)

    @cached_property
    def business_overview(self) -> BusinessOverviewPage:
        return BusinessOverviewPage(self.page)

    @cached_property
    def payout(self) -> PayoutPage:
        return PayoutPage(self.page)

    @cached_property
    def payout_history(self) -> PayoutHistoryPage:
        return PayoutHistoryPage(self.page)

    @cached_property
    def create_payout(self) -> CreatePayoutPage:
        return CreatePayoutPage(self.page)

    @cached_property
    def upcoming_payments(self) -> UpcomingPaymentsCalendar:
        return UpcomingPaymentsCalendar(self.page)

    @cached_property
    def profile(self) -> UserProfilePage:
        return UserProfilePage(self.page)

    @cached_property
    def refund(self) -> RefundPanel:
        return RefundPanel(self.page)

    @cached_property
    def settlements(self) -> SettlementsPage:
        return SettlementsPage(self.page)

    @cached_property
    def sidebar(self) -> Sidebar:
        return Sidebar(self.page)

    @cached_property
    def managed_user(self) -> ManagedUserProfile:
        return ManagedUserProfile(self.page)

    @cached_property
    def role_table(self) -> RoleTablePage:
        return RoleTablePage(self.page)

    @cached_property
    def store_list(self) -> StoreListPage:
        return StoreListPage(self.page)

    @cached_property
    def store_panel(self) -> StoreDetailPanel:
        return StoreDetailPanel(self.page)

    @cached_property
    def transactions(self) -> TransactionsPage:
        return TransactionsPage(self.page)

    @cached_property
    def tx_detail(self) -> TransactionDetailDrawer:
        return TransactionDetailDrawer(self.page)

    @cached_property
    def user_management(self) -> UserManagementPage:
        return UserManagementPage(self.page)

    @cached_property
    def user_roles(self) -> UserRolesPage:
        return UserRolesPage(self.page)

    def goto(self, hash_route: str) -> "App":
        """Navigate, then wait the way every other wait in this framework waits.

        Through BasePage.settle rather than wait_for_load_state directly: settle treats a
        page that never goes quiet as information rather than as a failure, which matters
        because several of these screens poll, and it still notices a bounce back to login.
        """
        self._any_page.goto(hash_route)
        return self

    @property
    def url(self) -> str:
        return self.page.url or ""
