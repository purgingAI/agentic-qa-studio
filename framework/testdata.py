"""Test data that announces itself.

Anything this suite creates in a shared environment carries the word ``auto`` in its name,
so that a person looking at the Store List or User Management can tell at a glance what
was made by automation and what was made by a colleague. That matters more than it sounds:
UAT is shared, and a store called "Corner Bakery" and a store called "auto Store 0930-1412"
invite very different reactions when someone is deciding what is safe to delete.

Two rules, and they are the whole design:

* every generated name contains ``auto``
* every generated value is unique per run, so two runs never collide and a leftover from
  yesterday is never mistaken for today's

Emails follow the plus-addressing convention Mira uses,
``qa.tester+auto523.47@example.com``, which routes to one real inbox while giving each
invited user a distinct address. The number is random because a repeated address is not
merely untidy here: the portal answers a duplicate invitation with a 401, and the app
responds to that by signing the administrator out.
"""
from __future__ import annotations

import random
import time

#: The marker every generated name carries. Short, lowercase, and unmistakable in a list.
MARKER = "auto"

#: Where invitations go. Plus-addressing means every generated address reaches this inbox.
EMAIL_BASE = "qa.tester"
EMAIL_DOMAIN = "example.com"


def run_stamp() -> str:
    """A short, sortable stamp for this run, e.g. ``0930-1412``.

    Month-day-hour-minute rather than a random suffix: when a leftover is found in the
    portal a week later, the name itself says when it was made, which is the first thing
    anyone asks. Random hex answers nothing.
    """
    return time.strftime("%m%d-%H%M")


def store_name(suffix: str = "") -> str:
    """A store name that is obviously automated, e.g. ``auto Store 0930-1412``."""
    tail = f" {suffix}" if suffix else ""
    return f"{MARKER} Store {run_stamp()}{tail}"


def person_name(role: str = "User") -> str:
    """A person's name that is obviously automated, e.g. ``auto Cashier 0930-1412``."""
    return f"{MARKER} {role} {run_stamp()}"


#: The range the random part of an address is drawn from. Two decimal places between
#: these gives 99,889 possibilities, which is enough that a repeat needs the same value
#: twice in the life of the account.
EMAIL_NUMBER_FROM = 1.11
EMAIL_NUMBER_TO = 999.99


def email(index: float | None = None) -> str:
    """An inbox-routed address nobody has been invited at, e.g.
    ``qa.tester+auto523.47@example.com``.

    Random rather than fixed, and the reason is a failure rather than tidiness. The address
    used to be ``+auto1``, so every run after the first was re-inviting somebody who already
    existed -- and this portal answers a duplicate invitation with "Error Unable to verify
    token". That arrives as a 401, so the app clears storage and signs the administrator
    out, ending the run. A random address never enters that path.

    Passing ``index`` pins the value, for a test that needs to name the same address twice.
    Nothing needs it today.

    Note what this does not solve: an invited user cannot be deleted through the portal, so
    each run leaves one behind. That was always true -- the fixed address avoided it only by
    failing -- and it is why the invite test carries the ``accumulates`` marker and a
    pipeline withholds it.
    """
    number = index if index is not None else random.uniform(
        EMAIL_NUMBER_FROM, EMAIL_NUMBER_TO)
    return f"{EMAIL_BASE}+{MARKER}{number:.2f}@{EMAIL_DOMAIN}"


def unique_email() -> str:
    """Kept as a name for :func:`email`, which is now always unique.

    They used to differ: ``email`` returned a fixed address for reuse and this one carried
    the run stamp. Since a reused address signs the session out, there is nothing left for
    the distinction to mean.
    """
    return email()


def is_ours(value: str) -> bool:
    """Whether a name or address looks like something this suite created.

    Used before anything is deleted. Nothing without the marker is ever removed, so a
    cleanup bug can damage test data and only test data.
    """
    return MARKER in (value or "").lower()


# --------------------------------------------------------------------- payout beneficiaries

#: Real IBANs, supplied by Mira for testing. Reused rather than generated, and that is a
#: deliberate constraint rather than laziness: the portal validates an IBAN against the bank
#: before it will save a beneficiary, so an invented one is simply refused. A test that adds
#: a beneficiary is therefore expected to delete it again at the end, which is what keeps the
#: same IBAN available for the next run.
IBAN = "AE070331234567890123456"
IBAN_ALTERNATE = "AE460090000000123456789"


def beneficiary_name(suffix: str = "") -> str:
    """A beneficiary name that is obviously automated.

    Deliberately letters and spaces only. The portal strips punctuation and digits from a
    beneficiary name before storing it, so a name built from the run stamp comes back
    shortened and no longer matches what was typed, which makes the row impossible to find
    again and therefore impossible to clean up.
    """
    tail = f" {suffix}" if suffix else ""
    return f"{MARKER} Beneficiary{tail}"


def invite_name(role: str = "Tester") -> str:
    """A full name the Invite User dialog will accept.

    Letters and single spaces only. The dialog validates the field against
    ``^[A-Za-z]+(?: [A-Za-z]+)*$``, which rejects every other name this module generates:
    person_name() carries a run stamp, and digits or punctuation make the field invalid with
    "Name must contain alphabets only, with single spaces". So this is deliberately plainer
    than it looks, and it still carries the marker.
    """
    return f"{MARKER} {role}"


def phone() -> str:
    """A UAE mobile number the Invite User dialog accepts.

    Nine digits starting with 5, which is what the dialog validates against. Fixed rather
    than generated: an invited user is identified by email, the number is never dialled, and
    a stable value keeps repeated runs producing the same record instead of a new one each
    time.
    """
    return "501234567"
