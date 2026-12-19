"""The Partner portal, kept deliberately apart from the merchant portal.

Same URL, same login form, a different product behind it. A partner signs in with their own
credentials and lands on ``#/partner/dashboard`` with merchants, commissions and a company
profile where a merchant has transactions, stores and payouts.

Separate on purpose, and not only as tidiness. The merchant portal's Sidebar component
carries its modules as a fixed list and raises ``ValueError: Unknown sidebar item 'Merchant
Overview'`` when asked to take a partner anywhere -- so the two genuinely are different
applications wearing the same URL, and a test suite that blurred them would be wrong about
both.

What a test uses::

    def test_something(partner):          # a PartnerApp, signed in, on its own context
        partner.dashboard.wait_ready()
        partner.commissions.rows()

The ``partner`` fixture lives in framework/pw/conftest.py beside ``app`` and ``as_role``.
"""
from framework.pw.partner.app import PartnerApp

__all__ = ["PartnerApp"]
