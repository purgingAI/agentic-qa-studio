"""Which layer a failure is blamed on, pinned case by case.

The report prints "likely cause" beside every failure, and somebody reads it to decide
whether to open a ticket, go and look at the test, or wait for the environment. A wrong
one wastes that person's time in a specific direction:

    blamed on the test, really the product   -> a real defect gets closed as our fault
    blamed on the product, really the test   -> an engineer is sent to look at nothing

Both have happened here. TC_P04's "Failed to load profile data" -- the portal stating its
own failure in plain words -- was filed under "Test or locator", and the 35-versus-36 store
count, which is the clearest data finding in the suite, under the same.

Each case below is a message this suite has really produced.
"""
import pytest

from framework.reporting.diagnose import API, DATA, ENVIRONMENT, LAYER_LABEL, diagnose

CASES = [
    (
        "the app states its own failure",
        "The partner's company profile shows 'Failed to load profile data'. This is the "
        "only screen holding their trade licence.",
        API,
    ),
    (
        "the app states it another way",
        "The screen says 'Something went wrong, please try again'.",
        API,
    ),
    (
        "an unavailable server outranks it",
        "The portal answered 503 Service Temporarily Unavailable rather than the app.",
        ENVIRONMENT,
    ),
    (
        "two screens disagreeing, stated plainly",
        "Business Overview says 35 stores and the Store List says 36, a difference of 1.",
        DATA,
    ),
    (
        "two figures off by one",
        "The footer is off by one against the rows it is showing.",
        DATA,
    ),
    (
        "a reconciliation",
        "The settlement total does not match the sum of its transactions.",
        DATA,
    ),
]


@pytest.mark.parametrize("label,message,expected", CASES,
                         ids=[c[0].replace(" ", "_") for c in CASES])
def test_a_failure_is_blamed_on_the_right_layer(label, message, expected):
    actual = diagnose("AssertionError", message)["layer"]
    assert actual == expected, (
        f"{label!r} was blamed on {LAYER_LABEL[actual]!r}, expected "
        f"{LAYER_LABEL[expected]!r}.\n"
        f"  message: {message}\n"
        "  Somebody reads this line to decide whether to open a ticket against the "
        "product, come and look at the test, or wait for the environment."
    )


def test_the_app_stating_a_failure_is_not_blamed_on_the_test():
    """The specific regression: the words are the application's, not ours."""
    result = diagnose(
        "AssertionError",
        "The partner's company profile shows 'Failed to load profile data'.",
    )
    assert result["layer"] == API
    assert "product reporting a failure" in result["what_happened"], (
        "the explanation no longer says whose failure this is, which is the whole point "
        f"of the rule: {result['what_happened']!r}"
    )


def test_a_genuine_locator_fault_is_still_called_one():
    """The rule must not swallow the case it was carved out of.

    An ordinary assertion about something the screen did not show is still ours to look at
    first -- otherwise every failure becomes a product defect and the label stops meaning
    anything.
    """
    result = diagnose("AssertionError", "The sidebar does not list the Payouts module.")
    assert result["layer"] not in (API, ENVIRONMENT), (
        f"an ordinary assertion was blamed on {LAYER_LABEL[result['layer']]!r}"
    )
