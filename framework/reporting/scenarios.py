"""Reading the scenarios out of a test file, without running it.

A test case here is a feature area, and the scenarios inside it are the individual checks --
TC_037 holds eight. Counting cases therefore understates the coverage by three or four
times, which is how a suite running 85 checks came to be described as 42 test cases.

This module answers the question "what does this file actually check?" from the source
alone. It lives in framework/ rather than studio/ because three separate things need the
same answer, and need to agree about it: the Studio screen, the run report, and the pipeline
summary. A title spelled one way on screen and another in the report is a title somebody has
to reconcile by hand.

Parsed with ast rather than imported, which means it costs milliseconds, needs no browser or
database, and still reports the scenarios in a module that cannot currently import.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path


#: Markers that change what a scenario means to somebody reading a report, with the plain
#: words to show instead of the marker name.
SCENARIO_MARKERS = {
    "bug_guard": "known defect",
    "spends_money": "spends real money",
    "accumulates": "leaves a record",
    "mutating": "changes data",
    "smoke": "smoke",
}


#: The product's own vocabulary, which a function name cannot spell. A name has no hyphens
#: and no capitals, so "in_store" arrives as "in store" and "iban" as "iban" -- both of
#: which read as mistakes to anybody meeting the term here for the first time.
#:
#: Listed rather than derived, because no rule distinguishes "in_store" (hyphenated) from
#: "store_list" (not), and a rule that guessed would be wrong in a way a reader could not
#: correct. Add a term when the product uses one; nothing here is clever.
GLOSSARY = {
    "in store": "in-store",
    "ecommerce": "e-commerce",
    "e commerce": "e-commerce",
    "multi beneficiary": "multi-beneficiary",
    "read only": "read-only",
    "sub admin": "Sub Admin",
    "store manager": "Store Manager",
    "biz app": "Biz App",
    # Screens, named the way the portal names them. A reader in another region matches
    # these titles against the UI in front of them, and "Store list" is nearly right --
    # which is harder to match than something obviously different.
    "store list": "Store List",
    "user management": "User Management",
    "business overview": "Business Overview",
    "company profile": "Company Profile",
    "merchant overview": "Merchant Overview",
    "partner id": "Partner ID",
    # A fixture, not a product term. Kept as code because that is what it is: the
    # alternative reads as English and means nothing -- "a test that names as role itself".
    "as role": "as_role",
    "iban": "IBAN",
    "pin": "PIN",
    "vat": "VAT",
    "otp": "OTP",
    "ui": "UI",
    "api": "API",
    "url": "URL",
    "pdf": "PDF",
    "csv": "CSV",
}

#: Longest first, so "sales channel" is never half-matched by a shorter entry.
_GLOSSARY_ORDER = sorted(GLOSSARY, key=len, reverse=True)


def humanise(function_name: str) -> str:
    """``test_an_invited_user_is_left_inactive`` -> ``An invited user is left inactive``.

    This app will be read by people in several regions who did not write these tests. A
    function name is precise and unreadable; the same words as a sentence are precise and
    readable, which is the whole difference between a report somebody acts on and one they
    skim.

    The product's own terms are spelled the way the product spells them -- see GLOSSARY.
    """
    words = function_name.removeprefix("test_").replace("_", " ").strip()
    if not words:
        return function_name
    for term in _GLOSSARY_ORDER:
        words = re.sub(rf"\b{re.escape(term)}\b", GLOSSARY[term], words)
    return words[:1].upper() + words[1:]


def _marker_names(node: ast.FunctionDef) -> list[str]:
    """Every pytest marker on this function, however it is written."""
    found = []
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        parts = []
        while isinstance(target, ast.Attribute):
            parts.append(target.attr)
            target = target.value
        if parts and isinstance(target, ast.Name) and target.id == "pytest":
            found.append(parts[0])
    return found


def _parametrisation(node: ast.FunctionDef) -> dict:
    """What varies between runs of this scenario, and how many runs that makes.

    ``{"varies_by": ["role"], "runs": 2, "values": ["store_manager", "sub_admin"]}``

    ``runs`` is None when the values are computed rather than written out --
    ``parametrize("role", sorted(MUST_REACH))`` cannot be counted without importing the
    module, and a number that is wrong the moment somebody adds a role is worse than
    "once per role". Reported as unknown rather than guessed.
    """
    varies_by: list[str] = []
    values: list[str] = []
    runs = 1
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        target = decorator.func
        if not (isinstance(target, ast.Attribute) and target.attr == "parametrize"):
            continue
        if decorator.args:
            names = decorator.args[0]
            if isinstance(names, ast.Constant) and isinstance(names.value, str):
                varies_by.extend(n.strip() for n in names.value.split(",") if n.strip())
        literal = (decorator.args[1] if len(decorator.args) > 1 else None)
        if isinstance(literal, (ast.List, ast.Tuple)) and runs is not None:
            these = [e.value for e in literal.elts
                     if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            if len(these) == len(literal.elts):
                values.extend(these)
            runs *= len(literal.elts)
        else:
            runs = None                  # computed -- knowable only by running pytest
    return {"varies_by": varies_by, "runs": runs, "values": values}


def _steps_in(node: ast.FunctionDef) -> list[str]:
    """The labels passed to ``with step(...)``, which narrate what the scenario does."""
    steps = []
    for child in ast.walk(node):
        if not isinstance(child, ast.With):
            continue
        for item in child.items:
            call = item.context_expr
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                    and call.func.id == "step" and call.args):
                first = call.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    steps.append(first.value)
                elif isinstance(first, ast.JoinedStr):
                    # An f-string. The literal parts carry the sense of it; each
                    # interpolated part becomes an ellipsis rather than a hole, so
                    # "Verify {role!r} is offered" reads as "Verify ... is offered"
                    # instead of "Verify  is offered".
                    literal = "".join(
                        v.value if isinstance(v, ast.Constant) and isinstance(v.value, str)
                        else "..."
                        for v in first.values
                    )
                    steps.append(re.sub(r"\s+", " ", literal).strip()
                                 or "(described at run time)")
    return steps


def scenarios_in(code_file: Path) -> list[dict]:
    """Every scenario in a test file, read from its source.

    Parsed rather than imported: it costs milliseconds, needs no browser, and a module that
    cannot import still reports its scenarios instead of vanishing from the count.
    """
    try:
        tree = ast.parse(code_file.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []

    module_markers = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets):
            for element in ast.walk(node.value):
                if isinstance(element, ast.Attribute):
                    module_markers.append(element.attr)

    out = []
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
            continue
        doc = ast.get_docstring(node) or ""
        markers = sorted(set(_marker_names(node)) | set(module_markers))
        varying = _parametrisation(node)
        out.append({
            "function": node.name,
            "title": humanise(node.name),
            "summary": doc.strip().splitlines()[0].strip() if doc.strip() else "",
            "steps": _steps_in(node),
            "markers": [m for m in markers if m in SCENARIO_MARKERS],
            "notes": sorted({SCENARIO_MARKERS[m] for m in markers
                             if m in SCENARIO_MARKERS}),
            "varies_by": varying["varies_by"],
            "runs": varying["runs"],
            "values": varying["values"],
        })
    return out
