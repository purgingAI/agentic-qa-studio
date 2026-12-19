"""Shared furniture for the Playwright engine.

A component is a widget that belongs to no single screen: the navigation rail, the plain
HTML table, and AG Grid, which Transactions, Settlements and Notifications all draw. Kept
apart from ``pages`` for the same reason the Selenium engine does: a page object owns one
route, a component owns something several routes render.
"""
