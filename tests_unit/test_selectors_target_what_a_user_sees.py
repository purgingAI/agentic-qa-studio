"""A selector must not be able to match something the user cannot see.

Three timeouts in one full run, two different screens, one mistake.

TC_057 spent thirty seconds trying to type into

    <input type="text" tabindex="-1" aria-hidden="true" class="autofill-decoy"
           autocomplete="username" name="email">

which is the portal's own decoy against password managers. The selector ended in
``input[type='text']`` and ``.first`` took the decoy. It is invisible by design, so the
fill could never succeed, and the check reported a thirty-second timeout -- which reads as
the product being slow rather than as our selector being wrong.

TC_054 did the same one layer down: ``input[placeholder='Search']`` matched a HIDDEN input
belonging to the grid's column chooser, and waited fifteen seconds for it to appear before
reporting the Search box missing.

Neither is exotic and both will be written again, because ``input[type='text']`` reads like
a reasonable thing to type. What makes them expensive is the disguise: an element that
exists but is invisible produces a TIMEOUT, and a timeout is the one failure that looks
like the environment rather than the test.

So a broad input selector has to say it wants a visible one. Narrow selectors are left
alone -- ``input[formcontrolname='email']`` names one field and needs no help.
"""
import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCES = sorted(list((ROOT / "framework" / "pw").rglob("*.py"))
                 + list((ROOT / "tests_pw").rglob("test_*.py")))

#: Selector fragments that match a whole class of element rather than one field, so they
#: can and do pick up something invisible.
BROAD = (
    "input[type='text']",
    'input[type="text"]',
    "input[type='search']",
    'input[type="search"]',
    "input[placeholder='Search']",
    'input[placeholder="Search"]',
)

#: What makes a broad selector safe: it asks for a visible element, or it excludes the
#: things that are invisible by design.
GUARDS = (
    ":visible", "aria-hidden", "autofill-decoy", ":not(",
    # AG Grid's column chooser, named deliberately and known to be hidden. A check may
    # want to assert it exists; none should use it to look for a transaction.
    "Search columns",
)


def _string_literals(path: Path):
    """Every string in a file, with its line, read rather than regexed.

    A comment mentioning input[type='text'] -- and the ones explaining this very rule do --
    is not a selector, and a regex over the raw text cannot tell the difference.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value


def _offenders():
    found = []
    for path in SOURCES:
        for line, text in _string_literals(path):
            if not any(fragment in text for fragment in BROAD):
                continue
            if any(guard in text for guard in GUARDS):
                continue
            found.append((path.relative_to(ROOT), line, " ".join(text.split())[:110]))
    return found


OFFENDERS = _offenders()


def test_there_are_selectors_to_check():
    """A scan finding nothing would pass for the wrong reason."""
    seen = sum(1 for p in SOURCES for _, t in _string_literals(p)
               if "input[" in t)
    assert seen > 5, f"only {seen} input selectors found; the scan is looking in the wrong place"


def test_a_broad_input_selector_asks_for_a_visible_element():
    """Asserted as one list rather than parametrised over the offenders.

    Parametrising means a clean codebase gives pytest nothing to run, so the check reports
    as skipped with no reason -- which is precisely what this suite was just taught not to
    do. This runs every time and says what it looked at.
    """
    listed = "\n".join(f"    {path}:{line}\n        {text}"
                       for path, line, text in OFFENDERS)
    assert not OFFENDERS, (
        f"{len(OFFENDERS)} selector(s) can match an element the user cannot see:\n"
        f"{listed}\n"
        "  The portal puts an aria-hidden input.autofill-decoy on its screens to confuse "
        "password managers, and the Transactions grid keeps a hidden 'Search columns' "
        "input beside the visible one. Matching either produces a TIMEOUT rather than a "
        "miss, which reads as the product being slow rather than as our selector being "
        "wrong -- it cost thirty seconds a run in TC_057 and fifteen in TC_054.\n"
        "  Add :visible, or exclude them by name: "
        "input[type='text']:not(.autofill-decoy):not([aria-hidden='true']):visible"
    )


def test_finding_a_row_goes_through_the_filter_not_a_search_box():
    """The real fix, pinned. :visible was a workaround and this is the thing itself.

    Neither Transactions nor Manage Approvals has a free-text search box. Both offer the
    same component -- choose a column, then enter a value -- and choosing the column is
    what makes the value box exist. Adding :visible to a selector for a box that is never
    going to appear fails exactly as reliably as leaving it out; it just fails for a
    reason that sounds more considered.

    Measured from the screens themselves:
      Transactions     only text input is AG Grid's column chooser, inside Customize
      Manage Approvals one readonly "Enter Value" input, plus the autofill decoy
      both             div.filter-value-area appears once a field is chosen
    """
    transactions = (ROOT / "framework" / "pw" / "pages" / "transactions_page.py"
                    ).read_text(encoding="utf-8")

    assert "choose_filter_field(field)" in transactions, (
        "search() no longer chooses a column first. Without that step the value box does "
        "not exist on the page, and the check waits for it until it times out."
    )
    assert "div.filter-value-area input[placeholder='Enter Value']" in transactions, (
        "the filter's value input is no longer named, so search() is typing somewhere else"
    )
    assert "Search columns" in transactions, (
        "the column chooser is no longer documented as what it is -- the next person will "
        "take it for the screen's search box, which is how this went wrong twice"
    )

    approvals = (ROOT / "tests_pw" / "manage_approvals" / "TC_057_approvals_queue"
                 / "test_tc_057_approvals_queue.py").read_text(encoding="utf-8")
    assert "filter-value-area" in approvals, (
        "TC_057 no longer uses the queue's filter value box"
    )
    assert "Filter by Transaction ID" in approvals, (
        "TC_057 no longer chooses the column before typing. Its value box is readonly "
        "until a column is chosen, so filling it would wait thirty seconds and time out."
    )
