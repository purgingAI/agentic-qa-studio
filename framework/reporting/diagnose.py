"""Turn a raw failure into something a person can act on.

A stack trace tells an engineer roughly where the code stopped. It does not tell anyone
*what went wrong*, *whose problem it is*, or *what to do next* -- and those are the three
questions every reader of a test report actually has.

So every failure is classified into a layer:

    UI           the page did not present what the test needed
    API          a backend call failed or never answered
    DATA         the page worked, but the values in it are wrong or inconsistent
    TEST         the test or its locator is at fault, not the product
    ENVIRONMENT  the session, the browser or the connection got in the way

and rendered twice: a plain-language paragraph anyone can read, and the technical detail an
engineer needs. The classification is a *starting hypothesis*, not a verdict -- it says
"likely" for a reason, and the evidence that produced it is always shown alongside so the
reader can disagree.
"""
from __future__ import annotations

import re

UI = "UI"
API = "API"
DATA = "DATA"
TEST = "TEST"
ENVIRONMENT = "ENVIRONMENT"

#: Human labels for the layers, used in the report.
LAYER_LABEL = {
    UI: "User interface",
    API: "Backend / API",
    DATA: "Data quality",
    TEST: "Test or locator",
    ENVIRONMENT: "Environment",
}


def collect_network(driver, limit: int = 40) -> list[dict]:
    """Recent XHR/fetch calls with their status codes, newest last.

    Read from Chrome's performance log, which the driver factory enables. Anything that
    answered 4xx/5xx -- or never answered at all -- is the single most useful clue about
    whether a UI failure is really a backend failure.
    """
    import json

    requests: dict[str, dict] = {}
    try:
        for entry in driver.get_log("performance"):
            message = json.loads(entry["message"])["message"]
            method = message.get("method")
            params = message.get("params", {})

            if method == "Network.requestWillBeSent":
                url = params.get("request", {}).get("url", "")
                if not url.startswith("http") or re.search(
                    r"\.(js|css|png|svg|woff2?|ico|jpe?g|map)(\?|$)", url
                ):
                    continue
                requests[params.get("requestId", "")] = {
                    "method": params.get("request", {}).get("method", ""),
                    "url": url.split("?")[0],
                    "status": None,
                    "failed": False,
                    "error": "",
                }
            elif method == "Network.responseReceived":
                item = requests.get(params.get("requestId", ""))
                if item:
                    item["status"] = params.get("response", {}).get("status")
            elif method == "Network.loadingFailed":
                item = requests.get(params.get("requestId", ""))
                if item:
                    item["failed"] = True
                    item["error"] = params.get("errorText", "")
    except Exception:
        return []

    calls = [c for c in requests.values() if c["method"] != "OPTIONS"]
    return calls[-limit:]


def failing_calls(network: list[dict]) -> list[dict]:
    """Calls that errored, timed out, or answered with 4xx/5xx."""
    out = []
    for call in network or []:
        status = call.get("status")
        if call.get("failed"):
            out.append(call)
        elif status is None:
            out.append({**call, "error": "no response was received"})
        elif isinstance(status, int) and status >= 400:
            out.append(call)
    return out


#: exception name -> (layer, plain explanation, what to check)
_RULES = {
    "NoSuchElementException": (
        UI,
        "The page never showed the element the test was looking for.",
        [
            "Check whether the element genuinely renders in this state of the app.",
            "If the data behind it comes from an API call, check that call succeeded.",
            "If the page changed recently, the locator may need updating.",
        ],
    ),
    "TimeoutException": (
        UI,
        "The test waited for something to appear or to finish, and it never did.",
        [
            "Check whether a backend call was still pending or failed.",
            "Check whether the element only appears after another action.",
            "If the page is simply slow, the wait may need to be longer.",
        ],
    ),
    "ElementClickInterceptedException": (
        UI,
        "Something was covering the control, so the click landed on the wrong thing.",
        [
            "Usually a dialog, toast, cookie banner or sticky header sitting on top.",
            "Check whether a previous step left a modal open.",
            "If an overlay is expected here, the test should dismiss it first.",
        ],
    ),
    "ElementNotInteractableException": (
        UI,
        "The control exists but cannot be used -- it is hidden, disabled or off screen.",
        [
            "Check whether it should be enabled in this state.",
            "Check whether it is behind a collapsed section or an inactive tab.",
        ],
    ),
    "InvalidElementStateException": (
        UI,
        "The field exists but refused the input -- typically read-only or disabled.",
        [
            "Check whether the field is meant to be editable at this point.",
            "Some inputs are split into several boxes; typing into the wrapper fails.",
        ],
    ),
    "StaleElementReferenceException": (
        UI,
        "The page redrew itself midway, so the element the test held no longer exists.",
        [
            "Normal in Angular after data loads; the test should re-find the element.",
            "If it happens repeatedly the page may be re-rendering in a loop.",
        ],
    ),
    "SessionExpired": (
        ENVIRONMENT,
        "The portal logged the session out while the test was running.",
        [
            "The portal allows only one session per user -- another login ends this one.",
            "Check nobody else is signed in as the same user.",
        ],
    ),
    "WebDriverException": (
        ENVIRONMENT,
        "The browser itself failed, so the test could not continue.",
        [
            "Check the browser and driver versions still match.",
            "Check the machine did not run out of memory.",
        ],
    ),
}

#: The portal's own "you are signed in somewhere else" dialog. It covers the screen, so
#: the FIRST symptom is a click that cannot land -- which looks like a locator fault and is
#: not one. Matched on the class name the portal gives it, which appears verbatim in
#: Playwright's "intercepts pointer events" message.
#: The portal answering as a server rather than as an application. Reported as the
#: environment, because a 503 on screen was being diagnosed as
#: "FRAMEWORK -- no usable session token in this browser", which sends somebody to read
#: our session handling about a server that is simply not serving.
_PORTAL_DOWN = re.compile(
    r"\b50[234]\b|service temporarily unavailable|bad gateway|gateway timeout|"
    r"under maintenance", re.I)


_DUPLICATE_LOGIN = re.compile(
    r"duplicate-login-alert|duplicat\w* login|login from other devices", re.I)


#: Assertion text that points at data rather than presentation.
#: The application saying, in its own words, that a call behind the screen did not answer.
#: This is the product reporting a fault -- not a locator that missed, which is what the
#: default for an AssertionError would otherwise call it.
_APP_REPORTS_FAILURE = re.compile(
    r"fail\w* to (?:load|fetch|retrieve|get)|"
    r"(?:could|couldn't|can't|cannot|unable to) (?:not )?(?:load|fetch|retrieve)|"
    r"error (?:occurred|loading|fetching)|something went wrong|please try again",
    re.I,
)


_DATA_HINTS = re.compile(
    # "disagree", "differs", "off by" and the says/says shape were added after
    # "Business Overview says 35 stores and the Store List says 36" -- two screens counting
    # the same shops and disagreeing, which is the clearest data finding in the suite --
    # came out as "Test or locator" for want of the word "mismatch".
    r"\b(reconcil|mismatch|does not match|expected .* got|total|amount|count|"
    r"unknown|duplicate|out of|disagree\w*|differ\w*|off by)\b"
    r"|\bsays\b.{0,80}?\bsays\b",
    re.I,
)


def diagnose(
    exc_type_name: str,
    message: str,
    *,
    console_errors: list[str] | None = None,
    network: list[dict] | None = None,
    step_title: str = "",
    url: str = "",
    bug_guard: bool = False,
) -> dict:
    """Classify a failure and describe it for both audiences."""
    console_errors = console_errors or []
    bad_calls = failing_calls(network or [])

    layer, plain, suggestions = _RULES.get(
        exc_type_name,
        (
            DATA if _DATA_HINTS.search(message or "") else TEST,
            "The test reached the right place but what it found was not what it expected.",
            [
                "Read the expectation in the failure message -- it states what was wanted "
                "and what was actually there.",
                "If the value is genuinely wrong, this is a product defect, not a test one.",
            ],
        ),
    )

    # The application stating its own failure. Checked before _PORTAL_DOWN so that a
    # genuinely unavailable server still outranks it: "Failed to load" from a rendered
    # Angular screen is a call that did not answer, which is the API layer; a 503 is not
    # the application at all, which is the environment.
    if _APP_REPORTS_FAILURE.search(message or ""):
        layer = API
        plain = (
            "The portal itself said it could not load what the screen is for. That is the "
            "product reporting a failure, not the test failing to find something -- the "
            "words in the failure message are the application's own."
        )
        suggestions = [
            "Read the quoted screen text in the failure: it is what a user would see.",
            "Check the call behind this screen in the network panel. The page rendered, "
            "so the route and the session are fine and something it asked for was not.",
            "This is a finding against the product. It needs no change to the test.",
        ]

    # The portal being down outranks everything, including the duplicate-login dialog:
    # nothing else that happened matters if the server was not serving.
    if _PORTAL_DOWN.search(message or ""):
        layer = ENVIRONMENT
        plain = (
            "The portal answered as an unavailable server rather than as the application "
            "-- a 503, a bad gateway or a maintenance page. Nothing here is a result "
            "about the product."
        )
        suggestions = [
            "Check the environment is up before reading anything else in this report.",
            "Re-run when it is back. Everything after the first failure of this kind was "
            "skipped rather than attempted.",
            "If it only happens under load, the suite may be asking for too much at once "
            "-- but the first thing to confirm is whether the service is healthy.",
        ]
        # A bug guard blocked by a dead portal did not confirm its defect.
        bug_guard = False

    # The duplicate-login dialog outranks everything below. It covers the screen, so the
    # symptom is always a click that could not land -- and reporting that as a locator
    # fault sends somebody to check a selector that is correct.
    if _DUPLICATE_LOGIN.search(message or ""):
        layer = ENVIRONMENT
        plain = (
            "The portal put up its duplicate-login dialog, which covers the screen, so no "
            "click could land. This is the portal refusing a second session for the same "
            "user -- not a problem with this test or with the page."
        )
        suggestions = [
            "Wait a minute and run again. The portal releases the previous session on its "
            "own, and signing in repeatedly while it is complaining makes it worse.",
            "Check nobody else is signed in as the same user, in another browser or on "
            "another machine.",
            "Back-to-back runs can trip it: the previous run's session may not have been "
            "released yet when the next one signs in.",
        ]
        # A bug guard that was blocked by this dialog did NOT confirm its defect, so the
        # bug-guard wording below must not claim it did.
        bug_guard = False

    # A failing backend call outranks the surface symptom: if the API did not answer, the
    # missing element is a consequence, not the cause.
    if bad_calls and layer in (UI, TEST):
        layer = API
        plain = (
            "A backend request failed, so the page could not show what the test needed. "
            "The user interface is reacting to that, not causing it."
        )
        suggestions = [
            "Start with the failing call listed below rather than the page.",
            "Check the service is up and the request was well formed.",
            "If the call returns 4xx, the request may be missing data or permissions.",
        ]

    # A bug guard is written to fail while the defect it describes is still present, so
    # its failure is a *result*, not a malfunction. Saying "the test could not complete"
    # here would be actively misleading -- it completed perfectly and found the bug.
    if bug_guard:
        layer = DATA if layer in (TEST,) else layer
        plain = (
            "This test exists to pin a defect that is already known and not yet fixed. It "
            "failing is the expected outcome and confirms the defect is still present -- "
            "the failure message below describes it. It will pass once the product is "
            "corrected."
        )
        suggestions = [
            "Read the failure message: it states the defect, what the product does now, "
            "and what it should do instead.",
            "Do not 'fix' this test. It turns green on its own when the defect is fixed.",
        ]

    headline = {
        UI: "The page did not show what was expected",
        API: "A backend call failed",
        DATA: "The data shown is not correct",
        TEST: "The test could not complete",
        ENVIRONMENT: "The environment interrupted the test",
    }[layer]
    if bug_guard:
        headline = "Known defect confirmed -- this test pins it deliberately"

    evidence = []
    if step_title:
        evidence.append(f"Failed during: {step_title}")
    if url:
        evidence.append(f"Page at the time: {url}")
    for call in bad_calls[:6]:
        status = call.get("status")
        detail = call.get("error") or (f"HTTP {status}" if status else "no response")
        evidence.append(f"{call.get('method', '')} {call.get('url', '')} -> {detail}")
    for line in console_errors[:3]:
        evidence.append(f"Browser console: {line[:200]}")

    return {
        "layer": layer,
        "layer_label": LAYER_LABEL[layer],
        "headline": headline,
        "what_happened": plain,
        "technical": f"{exc_type_name}: {(message or '').strip()[:1500]}",
        "evidence": evidence,
        "suggestions": suggestions,
        "failing_calls": bad_calls[:10],
        "confidence": "strong" if (bad_calls or bug_guard) else "likely",
        "bug_guard": bug_guard,
    }
