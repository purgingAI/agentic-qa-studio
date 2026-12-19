"""Readable names for the offline checks, which are parametrised over files and folders.

Every case used to exist twice -- once under ``tests`` for Selenium and once under
``tests_pw`` for Playwright -- with the same folder name in both. ``ids=lambda p: p.name``
gave pytest two parameters called ``TC_002_sidebar_navigation``, so it disambiguated them
the only way it can, by appending a number:

    Every check contains a verdict (test_tc_002_sidebar_navigation.py0)

209 of the offline checks were named that way. The ``0`` is not a version, a count, or an
index into anything a reader can see -- it means "the first of two things I could not tell
apart" -- and it is the difference between a report somebody can scan and one they give up
on.

Naming the engine says the true thing in the same space:

    Every check contains a verdict (pw/TC_002_sidebar_navigation)

Selenium has since been retired, so that particular collision is gone. The naming stays:
it says which engine ran a check, which is worth knowing on its own, and it costs nothing.
Falls back to the bare name when a path is not under a suite root, so it is safe to use for
every parametrised id rather than only the ones that collide today -- the next collision
should not have to be noticed first.
"""
from pathlib import Path

#: Suite root -> what to call it in a test name. The directory names are an implementation
#: detail of this repository; "pw" and "selenium" are what the engines are called
#: everywhere a person reads about them.
ENGINE_OF_ROOT = {
    "tests_pw": "pw",
    "tests_unit": "offline",
}


def _case_part(relative: Path) -> str:
    """The case folder within a suite, given a path relative to that suite's root.

    Decided from the name rather than from the filesystem: these ids are built during
    collection, sometimes for paths that are being reasoned about rather than read, and a
    helper that answers differently depending on whether a file happens to exist would be
    worse than one that is merely wrong.
    """
    parts = list(relative.parts)
    if parts and parts[-1].endswith(".py"):
        # tests_pw/user_management/TC_044_role_table_filter/test_tc_044.py -> the case.
        # The file inside a case folder repeats the folder's name, so it says nothing the
        # folder does not; a loose file at the suite root keeps its own stem.
        parts = parts[:-1] or [Path(relative.parts[-1]).stem]
    return parts[-1] if parts else relative.name


def case_id(path) -> str:
    """``pw/TC_002_sidebar_navigation`` -- which engine, and which case."""
    path = Path(path)
    for parent in (path, *path.parents):
        engine = ENGINE_OF_ROOT.get(parent.name)
        if engine is None:
            continue
        relative = path.relative_to(parent)
        if not relative.parts:
            return engine
        return f"{engine}/{_case_part(relative)}"
    return path.stem if path.name.endswith(".py") else path.name
