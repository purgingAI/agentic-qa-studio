"""Every method a page object calls on itself has to exist.

This is the mistake that has cost this suite the most time, and it is invisible in a run.
The shape:

    def failed_to_load(self) -> bool:
        return self.FAILED.lower() in self._text().lower()      # there is no _text()

It reads perfectly. The name is plausible, the neighbouring pages have something like it,
and Python says nothing until the line executes. When it does, the AttributeError is raised
inside a predicate passed to ``wait_for``, which treats any exception as "not ready yet" and
keeps waiting -- so the failure surfaces forty seconds later as

    AssertionError: the company details ... never appeared within the time allowed

while the screen it prints underneath says, in full, "Failed to load profile data". Seven
TC_P04 checks errored that way for twenty-eight minutes of a full run, and the report said
the partner's profile could not be read, which was true for entirely the wrong reason.

The cause behind the cause was two vocabularies: the partner pages read a screen with
``_body()`` and the rest of the suite with ``body_text()``. A page object written in one
half and a test written in the other cannot agree, and neither is wrong on its own. Both
now live on BasePage.

So this resolves every ``self.<name>`` in every page object against what the class actually
has, including what its ``__init__`` sets and everything it inherits. It needs no browser
and no portal: it is true or false from the source.
"""
import ast
import importlib
import inspect
import pkgutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

#: Where page objects live. Nothing else is scanned -- a conftest or a helper module has
#: different rules about what self is.
PACKAGES = ["framework.pw.pages", "framework.pw.partner"]
MODULES = ["framework.pw.base_page"]


def _page_object_modules():
    found = list(MODULES)
    for package in PACKAGES:
        module = importlib.import_module(package)
        for info in pkgutil.iter_modules(module.__path__):
            if not info.name.startswith("_"):
                found.append(f"{package}.{info.name}")
    return sorted(set(found))


def _self_names(node, want_store):
    """Attribute names used on ``self`` inside a class body."""
    out = set()
    for sub in ast.walk(node):
        if (isinstance(sub, ast.Attribute)
                and isinstance(sub.value, ast.Name)
                and sub.value.id == "self"):
            stored = isinstance(sub.ctx, (ast.Store, ast.Del))
            if stored == want_store:
                out.add(sub.attr)
    return out


def _instance_attributes_anywhere():
    """Every name any page object assigns to ``self``.

    Collected across all of them rather than per class, because an attribute set in a base
    class's ``__init__`` -- ``self.page`` -- is used by every subclass and belongs to none
    of their class bodies. Erring towards accepting a name is right here: the point is to
    catch a method that exists NOWHERE, and a false accusation would be worse than a miss.
    """
    assigned = set()
    for name in _page_object_modules():
        module = importlib.import_module(name)
        tree = ast.parse(Path(inspect.getfile(module)).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                assigned |= _self_names(node, want_store=True)
    return assigned


ASSIGNED = _instance_attributes_anywhere()


def _classes():
    for name in _page_object_modules():
        module = importlib.import_module(name)
        tree = ast.parse(Path(inspect.getfile(module)).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            cls = getattr(module, node.name, None)
            if inspect.isclass(cls):
                yield f"{name}.{node.name}", cls, node


CLASSES = list(_classes())


def test_there_are_page_objects_to_check():
    """A scan that found nothing would pass for the wrong reason."""
    assert len(CLASSES) > 15, (
        f"only {len(CLASSES)} page object class(es) found -- the scan is looking in the "
        "wrong place and everything below it is passing vacuously"
    )


@pytest.mark.parametrize("label,cls,node", CLASSES, ids=[c[0] for c in CLASSES])
def test_every_method_a_page_calls_on_itself_exists(label, cls, node):
    """``self.something()`` must resolve, or it fails forty seconds later as a timeout."""
    missing = sorted(
        name for name in _self_names(node, want_store=False)
        if not hasattr(cls, name) and name not in ASSIGNED
    )
    assert not missing, (
        f"{label} calls {missing} on itself and {'they do' if len(missing) > 1 else 'it does'} "
        "not exist.\n"
        "  Python raises AttributeError only when the line runs, and if it runs inside a "
        "wait_for() predicate the exception is read as 'not ready yet' -- so this surfaces "
        "as a timeout saying the screen never showed what was expected, which is a finding "
        "against the product for a fault in the test.\n"
        f"  What {cls.__name__} does have, nearest first: "
        f"{sorted(n for n in dir(cls) if not n.startswith('__'))[:14]}"
    )


def test_one_vocabulary_for_reading_a_screen():
    """Every page object reads a screen by the same names.

    Two halves of this suite had two sets -- ``_body()`` on the partner pages,
    ``body_text()`` everywhere else -- and a test written against one, used on a page from
    the other, raised AttributeError that a wait swallowed. Neither half was wrong alone,
    which is what made it survive review.
    """
    from framework.pw.base_page import BasePage

    for name in ("body_text", "says", "headings"):
        assert hasattr(BasePage, name), (
            f"BasePage lost {name}(), so page objects will grow private copies of it again"
        )

    offenders = []
    for label, cls, _ in CLASSES:
        if not issubclass(cls, BasePage):
            continue
        for alias in ("_body", "_text", "_body_text", "page_text"):
            if alias in vars(cls):
                offenders.append(f"{label}.{alias}")
    assert not offenders, (
        f"These are private spellings of body_text(): {offenders}. A test written against "
        "body_text() and a page offering only this one miss each other, and the "
        "AttributeError is swallowed by whatever wait is running at the time."
    )
