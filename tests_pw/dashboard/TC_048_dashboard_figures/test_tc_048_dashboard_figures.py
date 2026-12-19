"""TC_048 -- The Dashboard, which is the first screen and had no coverage at all.

From the master plan, Part 7.2: four P1 scenarios on the one screen every merchant opens
first, and nothing written against any of them.

    Total Incoming | Refunds | Settlements | Pending Approvals     the KPI cards
    Today / This Week / This Month                                 the period toggles
    the Biz Wallet balance, and the merchant it all belongs to

Every figure here is money or a count, and the screen's whole job is to be trusted at a
glance. That makes a BLANK the thing worth hunting: a card showing nothing is read as zero
by anybody skimming, and "zero refunds today" and "the refunds call failed" call for
opposite reactions.

So the checks are about figures being figures, about the screen saying what period and
whose money it is showing, and about the one number that appears twice -- Pending Approvals,
which Manage Approvals also states and which TC_005 already reconciles from the other side.

Values are never asserted against written-down numbers. They change every hour, and a test
that pinned them would fail for the one reason that means nothing.

Read-only.
"""
import pytest

from framework.pw.pages.dashboard_page import KPI_CARDS
from framework.reporting.recorder import step

pytestmark = [pytest.mark.P1]

#: The periods the plan records. Matched loosely -- the wording is the product's.
EXPECTED_PERIODS = ["today", "week", "month"]


@pytest.fixture
def dashboard(app):
    app.goto("/dashboard")
    app.dashboard.wait_ready()
    return app.dashboard


# ------------------------------------------------------------------ the figures

def test_every_headline_card_is_on_the_dashboard(dashboard):
    """Four cards, and a merchant opens this screen to read them."""
    with step("Read which cards are present"):
        present = dashboard.kpi_names_present()
        print(f"\n  present: {present}")

    with step(f"Verify all of {list(KPI_CARDS)} are there"):
        missing = [c for c in KPI_CARDS if c not in present]
        assert not missing, (
            f"The dashboard does not show {missing}. It shows: {present}"
        )


@pytest.mark.parametrize("card", KPI_CARDS)
def test_a_headline_card_states_a_number(dashboard, card):
    """A card with no figure is read as zero, and it may not be zero.

    This is the check that matters most on a screen whose numbers nobody verifies: it
    cannot tell a true zero from a missing one by looking at the value, so it asks whether
    there is a value at all.
    """
    with step(f"Read the {card} card"):
        found = dashboard.kpi(card)
        print(f"\n  {card}: {found['raw'][:70]!r}")
        print(f"      amount={found['amount']}  transactions={found['transactions']}")

    with step("Verify it carries a figure"):
        assert found["raw"].strip(), (
            f"The {card} card is on the dashboard and is empty. A merchant reads a blank "
            "as zero, and the difference between zero and 'this did not load' is the whole "
            "value of the screen."
        )
        assert found["amount"] is not None or found["transactions"] is not None, (
            f"The {card} card shows no number at all: {found['raw']!r}"
        )


def test_the_wallet_states_a_balance_and_a_status(dashboard):
    """The balance is the number the whole screen is about.

    It is also the one that can only come from an answered API call -- the shell renders
    the card either way -- which is why the session check elsewhere waits for it.
    """
    with step("Read the wallet"):
        balance = dashboard.wallet_balance()
        status = dashboard.wallet_status()
        print(f"\n  balance: {balance}   status: {status!r}")

    with step("Verify both are there"):
        assert balance is not None, (
            "The Biz Wallet shows no balance. Either the call did not answer or the "
            "merchant genuinely has nothing, and the screen gives no way to tell."
        )
        assert status.strip(), (
            "The wallet shows a balance and no status, so a merchant cannot tell whether "
            "the account is active."
        )


def test_the_dashboard_says_whose_money_it_is_showing(dashboard):
    """A merchant switcher means the figures belong to somebody in particular.

    Without the name on screen, a user with access to several merchants cannot tell which
    one they are looking at -- and every number here would be the right number for the
    wrong company.
    """
    with step("Read the merchant"):
        who = dashboard.merchant_name()
        print(f"\n  merchant: {who!r}")

    with step("Verify it is named"):
        assert who.strip(), (
            "The dashboard does not name the merchant its figures belong to. A user with "
            "access to more than one cannot tell whose money they are reading."
        )


# ------------------------------------------------------------------ the period

def test_the_dashboard_offers_the_three_periods(dashboard):
    """Today, This Week, This Month -- the figures mean different things under each."""
    with step("Read the period toggles"):
        periods = dashboard.period_buttons()
        print(f"\n  periods: {periods}")

    with step(f"Verify it offers {EXPECTED_PERIODS}"):
        assert periods, (
            "The dashboard offers no period toggles, so a merchant can only ever see one "
            "slice of their figures."
        )
        lowered = " ".join(periods).lower()
        missing = [p for p in EXPECTED_PERIODS if p not in lowered]
        assert not missing, (
            f"The dashboard offers no {missing} period. It offers: {periods}"
        )


def test_exactly_one_period_is_shown_as_chosen(dashboard):
    """Every figure on the screen means something different depending on the answer.

    With none marked, a merchant reading "Total Incoming 12,400" has no idea whether that
    is today or this month -- and the two differ by a factor of thirty.
    """
    with step("Read which period is selected"):
        chosen = dashboard.selected_period()
        periods = dashboard.period_buttons()
        print(f"\n  selected: {chosen!r} of {periods}")

    with step("Verify one is marked"):
        assert chosen.strip(), (
            f"No period is marked as chosen among {periods}. Every figure on this screen "
            "means something different depending on which it is."
        )
        assert any(chosen.strip().lower() == p.strip().lower() for p in periods), (
            f"The selected period {chosen!r} is not one of the ones offered: {periods}"
        )


def test_changing_the_period_changes_what_is_selected(app, dashboard):
    """A toggle that changes nothing is a toggle that hides the other periods.

    Checked on what the screen says is chosen rather than on the figures: a merchant with
    no activity this week legitimately sees the same zeroes under two periods, and a test
    that demanded different numbers would fail on correct behaviour.
    """
    with step("Read the periods and the current one"):
        periods = dashboard.period_buttons()
        before = dashboard.selected_period()
        other = next((p for p in periods
                      if p.strip().lower() != before.strip().lower()), None)
        print(f"\n  starting on {before!r}, switching to {other!r}")
        if other is None:
            pytest.skip(f"Only one period is offered ({periods}), so nothing to switch to.")

    try:
        with step(f"Choose {other!r}"):
            dashboard.select_period(other)
            app.page.wait_for_timeout(2_000)
            after = dashboard.selected_period()
            print(f"  now on {after!r}")

        with step("Verify the screen followed"):
            assert after.strip().lower() == other.strip().lower(), (
                f"{other!r} was chosen and the dashboard still shows {after!r} as "
                "selected, so a merchant cannot tell which period their figures cover."
            )
    finally:
        # Put it back. The next check shares this tab, and leaving the dashboard on a
        # different period would change the figures it reads.
        if before.strip():
            try:
                dashboard.select_period(before)
            except Exception:
                pass


# ------------------------------------------------------------------ against other screens

def test_pending_approvals_is_not_contradicted_by_manage_approvals(app, dashboard):
    """The one figure on this screen that is also stated somewhere else.

    TC_005 reconciles the same pair from the Manage Approvals side. Checking it from here
    too is not duplication: this one proves the DASHBOARD's copy is right, and a card that
    quietly stopped updating would pass over there and fail here.
    """
    with step("Read the dashboard's figure"):
        card = dashboard.kpi("Pending Approvals")
        on_dashboard = card["amount"] if card["amount"] is not None else card["transactions"]
        print(f"\n  dashboard says: {card['raw'][:60]!r} -> {on_dashboard}")
        if on_dashboard is None:
            pytest.skip(f"The Pending Approvals card states no number: {card['raw']!r}")

    with step("Read what Manage Approvals says"):
        app.goto("/manage-approvals")
        app.approvals.wait_ready()
        pending = app.approvals.pending_count()
        print(f"  manage approvals says: {pending}")
        if pending is None:
            pytest.skip(
                "Manage Approvals states no pending count to compare against -- it shows "
                "the word 'Pending' with no number, which TC_005 covers."
            )

    with step("Verify they agree"):
        assert int(on_dashboard) == int(pending), (
            f"The dashboard says {int(on_dashboard)} approvals are pending and Manage "
            f"Approvals says {int(pending)}. A merchant is told two different things about "
            "the same queue, one click apart."
        )
