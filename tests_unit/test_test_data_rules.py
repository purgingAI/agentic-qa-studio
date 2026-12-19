"""The rules the portal imposes on the data this suite generates.

No browser needed: these are the string rules the forms enforce, and every one of them has
already cost a run.

  * the beneficiary name field keeps letters, digits and spaces only, so a generated name
    carrying a run stamp like ``0930-1412`` is stored as ``09301412`` -- and a test that
    searches the list for what it typed finds nothing and cannot clean up after itself.
  * the IBAN field strips everything that is not alphanumeric, so a grouped IBAN is accepted
    and silently compacted.
  * the Invite User dialog validates names against ``^[A-Za-z]+(?: [A-Za-z]+)*$``, which
    rejects every other name this module generates.
  * every generated value must carry the marker, because ``is_ours`` is what stands between
    a cleanup routine and somebody's real data.

The point of testing these offline is that the rules belong to the PORTAL, and our
generators have to agree with them. When they disagree the failure shows up a long way away
-- as a row that cannot be found, or a form that will not submit -- and takes a browser and
twenty minutes to diagnose. Here it takes a millisecond.
"""
import re

import pytest

from framework import testdata
from framework.pw.pages.beneficiaries_page import sanitize_iban, sanitize_name

#: What the Invite User dialog accepts, quoted from the component.
INVITE_NAME_RULE = re.compile(r"^[A-Za-z]+(?: [A-Za-z]+)*$")


# --------------------------------------------------------------- the marker


def test_everything_generated_carries_the_marker():
    """``is_ours`` guards every deletion, so anything we create must answer to it."""
    generated = {
        "store_name": testdata.store_name(),
        "person_name": testdata.person_name(),
        "beneficiary_name": testdata.beneficiary_name(),
        "invite_name": testdata.invite_name(),
        "email": testdata.email(),
    }
    unmarked = {k: v for k, v in generated.items() if not testdata.is_ours(v)}
    assert not unmarked, (
        f"These generated values do not carry the {testdata.MARKER!r} marker: {unmarked}. "
        "Nothing without it is ever deleted, so whatever they create would be left behind "
        "for good."
    )


def test_is_ours_refuses_a_name_that_is_not_ours():
    """The guard has to say no, or it protects nothing."""
    for theirs in ("Mira", "Dana", "Corner Bakery", "Acme Trading LLC", ""):
        assert not testdata.is_ours(theirs), (
            f"{theirs!r} is treated as test data. Anything is_ours accepts can be deleted "
            "by a cleanup routine, and these are real records."
        )


# ------------------------------------------------- what the forms will keep


def test_a_beneficiary_name_survives_the_field_unchanged():
    """A name the field rewrites is a row the suite can never find again.

    The field keeps letters, digits and spaces. If a generated name loses characters on the
    way in, the test that later searches the list for what it typed finds nothing, and the
    beneficiary it created cannot be cleaned up.
    """
    name = testdata.beneficiary_name()
    assert sanitize_name(name) == name, (
        f"beneficiary_name() produces {name!r}, which the field stores as "
        f"{sanitize_name(name)!r}. The row would be unfindable by the name that was typed."
    )


def test_a_run_stamped_name_would_NOT_survive_it():
    """Shows the trap the rule above exists to avoid, rather than just asserting the rule.

    person_name() carries a run stamp with a hyphen, and the field strips it. This is why
    beneficiary_name() is deliberately plainer.
    """
    stamped = testdata.person_name()
    assert "-" in stamped, (
        f"person_name() no longer carries a hyphen ({stamped!r}), so this test is pinning a "
        "trap that no longer exists and should be revisited."
    )
    assert sanitize_name(stamped) != stamped, (
        "person_name() now survives the beneficiary field unchanged. If that is deliberate "
        "it is good news, and beneficiary_name() no longer needs to be a special case."
    )


def test_the_invite_name_is_one_the_dialog_accepts():
    name = testdata.invite_name()
    assert INVITE_NAME_RULE.match(name), (
        f"invite_name() produces {name!r}, which the Invite User dialog rejects with "
        '"Name must contain alphabets only, with single spaces". The form will not submit.'
    )


def test_a_grouped_iban_compacts_to_the_stored_one():
    """The field accepts a spaced IBAN and silently removes the spacing."""
    grouped = "AE53 0260 0053 6105 8137 544"
    assert sanitize_iban(grouped) == testdata.IBAN, (
        f"A grouped IBAN stores as {sanitize_iban(grouped)!r}, which is not "
        f"{testdata.IBAN!r}. A test typing it grouped would then fail to find its own row."
    )


def test_the_configured_ibans_are_already_compact():
    for label in ("IBAN", "IBAN_ALTERNATE"):
        value = getattr(testdata, label)
        assert sanitize_iban(value) == value, (
            f"testdata.{label} is {value!r} and the field would store "
            f"{sanitize_iban(value)!r}."
        )


# ------------------------------------------------------- invitation addresses


def test_an_invitation_address_is_always_new():
    """Re-inviting a known address signs the administrator out.

    The portal answers a duplicate invitation with "Unable to verify token", and because
    that arrives as a 401 the app clears storage and ends the session. So two draws must not
    collide in practice.
    """
    draws = {testdata.email() for _ in range(200)}
    assert len(draws) > 150, (
        f"200 draws produced only {len(draws)} distinct addresses. Collisions here do not "
        "merely repeat a test: a duplicate invitation signs the admin out mid-run."
    )


def test_an_invitation_address_is_plus_addressed_to_the_real_inbox():
    address = testdata.email()
    local, _, domain = address.partition("@")
    assert "+" in local, (
        f"{address!r} is not plus-addressed, so the invitation would not reach the inbox "
        "it is meant to."
    )
    assert domain == testdata.EMAIL_DOMAIN, f"{address!r} is not on {testdata.EMAIL_DOMAIN}"
    assert testdata.MARKER in local, f"{address!r} does not carry the marker"


def test_the_random_part_stays_inside_its_range():
    for _ in range(200):
        number = float(testdata.email().split(testdata.MARKER)[1].split("@")[0])
        assert testdata.EMAIL_NUMBER_FROM <= number <= testdata.EMAIL_NUMBER_TO, (
            f"An address was generated with {number}, outside "
            f"{testdata.EMAIL_NUMBER_FROM}..{testdata.EMAIL_NUMBER_TO}"
        )


def test_an_address_can_still_be_pinned_when_a_test_needs_the_same_one_twice():
    assert testdata.email(1) == testdata.email(1), (
        "email(1) is not stable, so a test that needs to name the same address twice "
        "cannot."
    )


@pytest.mark.parametrize("value", ["", None])
def test_the_sanitisers_do_not_fall_over_on_nothing(value):
    assert sanitize_name(value) == ""
    assert sanitize_iban(value) == ""
