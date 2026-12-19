"""The refund-history parser, pinned against the strings that broke it.

No browser, no portal, no session. These run in milliseconds and would have caught the worst
false finding this suite has produced.

What happened: an earlier parser split the history on "Payment Successful" and "Refund
Issued" only, so a "Refund Initiated" entry was not a boundary and got glued onto the end of
the payment entry. The rule "take the LAST money-shaped token", which exists to skip the
clock time, then read the payment amount off the wrong entry --

    Payment Successful 29 September - 02:04 PM 50.00
    Refund Initiated   29 September - 03:16 PM - 1.00

came back as one entry worth 1.00, and TC_017 reported that transaction 1000000000000042
had been refunded 4.00 against an original payment of 1.00, and called it money leaving the
account that never came in. The payment was 50.00 and nothing was wrong.

Every string below is the portal's real format, taken from what was captured at the time.
Note what it is NOT: there is no year. A first attempt at these tests invented
"12 Aug 2026, 10:22 AM" and matched nothing, because the pattern allows at most twelve
non-digit characters between the month and the time. Inventing data for a parser tests your
imagination rather than the parser.
"""
import pytest

from framework.pw.pages.refund_page import parse_refund_history

#: The exact pairing that produced the false finding.
THE_REGRESSION = (
    "Complete refund history\n"
    "Payment Successful 29 September - 02:04 PM 50.00\n"
    "Refund Initiated 29 September - 03:16 PM - 1.00\n"
)


def labelled(entries, label):
    return [e for e in entries if e["label"] == label]


def test_a_payment_and_an_initiated_refund_are_two_entries():
    """The regression. One entry here means the payment amount is read off the wrong row."""
    entries = parse_refund_history(THE_REGRESSION)
    assert len(entries) == 2, (
        f"The two history lines parsed as {len(entries)} entry/entries: {entries}. When "
        "they merge, the payment reads as the refund's amount and the test built on it "
        "reports money leaving the account that never came in."
    )


def test_the_payment_keeps_its_own_amount():
    entries = parse_refund_history(THE_REGRESSION)
    payment = labelled(entries, "Payment Successful")
    assert payment, f"No 'Payment Successful' entry was parsed from: {entries}"
    assert payment[0]["amount"] == 50.0, (
        f"The payment parsed as {payment[0]['amount']}, not 50.00. This is exactly the "
        "misreading that reported a balanced account as over-refunded."
    )


def test_a_negative_entry_keeps_its_sign():
    entries = parse_refund_history(THE_REGRESSION)
    initiated = labelled(entries, "Refund Initiated")
    assert initiated, f"No 'Refund Initiated' entry was parsed from: {entries}"
    assert initiated[0]["amount"] == -1.0, (
        f"A refund of -1.00 parsed as {initiated[0]['amount']}. Money leaving must not read "
        "as money arriving."
    )


def test_initiated_and_issued_are_told_apart():
    """Only "Refund Issued" is money that has actually gone.

    A reconciliation that counted "Refund Initiated" as well would double-count a refund
    that is still in flight, and report the account as over-refunded.
    """
    block = (
        "Complete refund history\n"
        "Payment Successful 29 September - 02:04 PM 50.00\n"
        "Refund Initiated 29 September - 03:16 PM - 1.00\n"
        "Refund Issued 29 September - 03:20 PM - 1.00\n"
    )
    entries = parse_refund_history(block)
    assert len(entries) == 3, f"Expected three entries, got {entries}"
    issued = sum(abs(e["amount"] or 0) for e in entries if e["label"] == "Refund Issued")
    assert issued == 1.0, (
        f"The refunds actually issued total {issued}, not 1.00. Counting Initiated as well "
        "double-counts a refund still in flight."
    )


def test_the_heading_is_not_mistaken_for_an_entry():
    """"Complete refund history" sits above the entries and carries no date or amount."""
    entries = parse_refund_history(THE_REGRESSION)
    assert not labelled(entries, "Complete refund history"), (
        f"The heading was parsed as an entry: {entries}"
    )
    assert all(e["when"] for e in entries), (
        f"An entry was parsed with no date and time: {entries}"
    )


def test_thousands_separators_are_read():
    block = "Payment Successful 29 September - 02:04 PM 1,250.00\n"
    entries = parse_refund_history(block)
    assert entries, f"A payment of 1,250.00 parsed as nothing: {entries}"
    assert entries[0]["amount"] == 1250.0, (
        f"1,250.00 parsed as {entries[0]['amount']}. A comma must not truncate an amount -- "
        "reading 1,250.00 as 1.00 would understate a payment by three orders of magnitude."
    )


@pytest.mark.parametrize("block", ["", "   ", "Complete refund history", "no entries here"])
def test_nothing_in_means_nothing_out(block):
    """An empty history is an empty list, not an exception and not a phantom entry."""
    assert parse_refund_history(block) == []


def test_a_drawer_that_never_loaded_parses_as_empty():
    """None is what a read of an absent drawer returns, and it must not raise.

    The caller decides what an empty history means. This function's job is to not invent
    one.
    """
    assert parse_refund_history(None) == []
