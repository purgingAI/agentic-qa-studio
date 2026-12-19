"""How a run configures itself, and how it accounts for its sign-ins.

Both are pure enough to check without a browser, and both decide things that are expensive
to get wrong.

The MODE decides whether a run paces itself for somebody watching or goes flat out for a
build, whether it writes junit.xml, and whether it withholds the tests that spend money or
leave records behind. Getting that wrong in a pipeline means either a build that moves real
money or a desk run nobody can follow.

The SIGN-IN LEDGER decides whether a run ends by telling you something is wrong. The portal
allows one session per user and throttles sign-ins, so the number matters -- but an alarm
that fires on a healthy run is worse than none, because people learn to skip the line. It
printed exactly that once: "2 sign-ins ... a session was invalidated mid-run" on a run where
both were expected.

The mode checks run the resolution in a subprocess, because Settings reads the environment
at import time and there is no honest way to re-resolve it inside a process that has already
imported it.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from framework.pw.conftest import SignInLedger

ROOT = Path(__file__).resolve().parents[1]

_RESOLVE = (
    "import json;"
    "from framework.config import settings;"
    "print(json.dumps({"
    "'pipeline': settings.pipeline,"
    "'headless': settings.headless,"
    "'pace': settings.pace,"
    "'slow_mo_ms': settings.slow_mo_ms}))"
)


def resolve(**env) -> dict:
    """What Settings resolves to under this environment, in a fresh process."""
    import os

    child = dict(os.environ)
    for key in ("P10_MODE", "P10_HEADLESS", "P10_PACE", "P10_SLOW_MO", "CI"):
        child.pop(key, None)
    child.update({k: str(v) for k, v in env.items()})
    out = subprocess.run([sys.executable, "-c", _RESOLVE], cwd=str(ROOT), env=child,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, f"resolving settings failed: {out.stderr[-400:]}"
    return json.loads(out.stdout.strip().splitlines()[-1])


# -------------------------------------------------------------------- mode


def test_a_desk_run_is_watchable():
    desk = resolve(P10_MODE="studio")
    assert desk["pipeline"] is False
    assert desk["headless"] is False, (
        "A run started from the Studio is headless, so nobody can watch what it does -- "
        "which is the entire reason the Studio exists."
    )
    assert desk["slow_mo_ms"] > 0, (
        "A desk run paces at 0ms. Actions become invisible, and the pacing is also what "
        "hides the read races this suite spent a day finding."
    )


def test_a_pipeline_run_is_fast_and_headless():
    build = resolve(P10_MODE="pipeline")
    assert build["pipeline"] is True
    assert build["headless"] is True, (
        "A pipeline run opens a visible browser. On a build agent there is no display, so "
        "it would fail before it started."
    )
    assert build["slow_mo_ms"] == 0, (
        f"A pipeline run paces at {build['slow_mo_ms']}ms. Pacing exists for somebody "
        "watching, and there is nobody."
    )


def test_a_bare_CI_variable_is_enough():
    """A build agent that sets nothing but CI must still be treated as one."""
    assert resolve(CI="true")["pipeline"] is True, (
        "CI=true did not put the run in pipeline mode, so an agent that sets only the "
        "conventional variable would run as if somebody were watching -- and would not "
        "withhold the tests that spend money."
    )


def test_an_explicit_setting_beats_the_mode():
    """A build can still ask for a headed run, which is how you debug one."""
    assert resolve(P10_MODE="pipeline", P10_HEADLESS="false")["headless"] is False, (
        "P10_HEADLESS=false was ignored in pipeline mode, so there is no way to watch a "
        "build reproduce a failure."
    )


# ------------------------------------------------------------- the ledger


def ledger(**fields) -> SignInLedger:
    made = SignInLedger()
    for key, value in fields.items():
        setattr(made, key, value)
    return made


def test_a_reused_session_costs_nothing_and_says_so():
    line = ledger(reused=True).lines()[0]
    assert "0 sign-ins" in line, line


def test_one_sign_in_is_not_alarming():
    line = ledger(sign_ins=1).lines()[0]
    assert "1 sign-in" in line
    assert "investigat" not in line.lower(), (
        f"A single sign-in raises an alarm: {line!r}. One is the normal cost of a cold run."
    )


@pytest.mark.parametrize("label,fields", [
    ("cold start plus the login test", dict(sign_ins=2, donated=True)),
    ("reused plus the login test", dict(sign_ins=1, reused=True, donated=True)),
    ("a renewal on a long run", dict(sign_ins=2, reused=True, renewals=1, donated=True)),
    ("repairs after a takeover", dict(sign_ins=3, reused=True, repairs=2, donated=True)),
# The label is the whole name. Without this pytest appends its own description of the
# second parameter -- a dict it cannot summarise -- and the case reads "cold start plus
# the login test-fields0".
], ids=lambda v: v if isinstance(v, str) else "")
def test_an_explained_run_does_not_cry_wolf(label, fields):
    """Every sign-in these runs made is accounted for, so none of them should alarm.

    This is the case that went wrong: a cold pipeline run printed "2 sign-ins ... a session
    was invalidated mid-run" when one was the start of the run and the other was the login
    test doing its job. An alarm that fires on a healthy run teaches people to skip the
    line, and this is the line that would tell them a session really had been taken over.
    """
    line = ledger(**fields).lines()[0]
    assert "nothing accounts for" not in line, (
        f"{label}: every sign-in is explained and the ledger still alarms:\n  {line}"
    )


def test_an_unexplained_sign_in_does_alarm():
    """The alarm has to fire when it should, or the quietening above is just silence."""
    line = ledger(sign_ins=3, reused=True, donated=True).lines()[0]
    assert "nothing accounts for" in line, (
        f"A session was taken over mid-run and the ledger said nothing:\n  {line}"
    )


def test_the_headline_counts_in_plain_english():
    assert "1 sign-in," in ledger(sign_ins=1, reused=True, donated=True).lines()[0]
    assert "2 sign-ins," in ledger(sign_ins=2, donated=True).lines()[0]
