"""Let the existing reporting layer record a Playwright run.

Why an adapter rather than a second recorder
--------------------------------------------
``framework/reporting/recorder.py`` is the most carefully tuned file in this project. It
frames a step on its declared subject, waits for that subject to stop moving, rings it,
captures JPEG rather than PNG because it halves the report size, restores every scroll
position afterwards so the framing cannot leak into the next step, and masks secrets on the
way out. Most of that exists because a screenshot that did not show the thing the step was
about was the single loudest complaint this project has had.

Rewriting all of it for Playwright would mean re-earning those lessons. It talks to a
Selenium driver through five methods and one property, so it is cheaper and far safer to
give it something Playwright-shaped that answers to those six names.

What this deliberately does NOT do
----------------------------------
It does not go near the DevTools Protocol. An earlier attempt to inject a probe through CDP
crashed the browser mid-test and took a working run down with it. Playwright can take a JPEG
screenshot natively, so the one CDP call the recorder makes is served without CDP at all.
"""
from __future__ import annotations

import base64
from typing import Any

from playwright.sync_api import Page

from framework.reporting import recorder as rec


class PageAsDriver:
    """A Playwright Page wearing the small part of the Selenium interface the recorder uses.

    Six names, listed here so the coupling is visible rather than discovered:
    ``execute_script``, ``execute_cdp_cmd``, ``get_screenshot_as_base64``, ``current_url``,
    ``get_log`` and (through the recorder alone) nothing else.
    """

    def __init__(self, page: Page) -> None:
        self.page = page
        self._console: list[dict] = []
        # Console errors have to be collected as they happen. Selenium can be asked for a
        # log after the fact; Playwright pushes events, so anything not listened for is
        # simply gone. Both handlers are attached before the first navigation.
        page.on("console", self._on_console)
        page.on("pageerror", self._on_page_error)

    # ------------------------------------------------------------- console

    def _on_console(self, message) -> None:
        if message.type == "error":
            self._console.append({"level": "SEVERE", "message": message.text})

    def _on_page_error(self, error) -> None:
        self._console.append({"level": "SEVERE", "message": str(error)})

    def get_log(self, kind: str = "browser") -> list[dict]:
        """Drain the console buffer, the way Selenium's log endpoint does."""
        drained, self._console = self._console, []
        return drained

    # -------------------------------------------------------- running code

    def execute_script(self, script: str, *args: Any) -> Any:
        """Run a Selenium-style script body against this page.

        The recorder's scripts are written as Selenium expects them: a bare function BODY
        that reads its parameters from ``arguments`` and hands back a value with ``return``.
        An arrow function has neither of those, so the body is applied as a classic function
        instead, which gives it a real ``arguments`` object and makes ``return`` mean what it
        says. That is what makes the recorder work here unchanged rather than nearly.

        Element arguments survive: Playwright serialises an ElementHandle nested in the
        argument list into the real DOM node, which is exactly what the framing scripts want.
        """
        wrapped = "(args) => (function() {\n" + script + "\n}).apply(null, args)"
        return self.page.evaluate(wrapped, list(args))

    # ------------------------------------------------------------ pictures

    def execute_cdp_cmd(self, command: str, params: dict | None = None) -> dict:
        """Serve the one DevTools call the recorder makes, without using DevTools.

        The recorder asks for ``Page.captureScreenshot`` as JPEG because that roughly halves
        a report's size. Playwright takes JPEG natively, so this hands back the same shape
        of answer while keeping a CDP session -- which once crashed this browser -- out of
        the run entirely.
        """
        params = params or {}
        if command != "Page.captureScreenshot":
            raise NotImplementedError(
                f"{command} is not served here. Only Page.captureScreenshot is, and "
                "deliberately so: see this module's docstring."
            )
        shot = self.page.screenshot(
            type="jpeg" if params.get("format", "jpeg") == "jpeg" else "png",
            quality=params.get("quality", 70) if params.get("format", "jpeg") == "jpeg" else None,
            full_page=bool(params.get("captureBeyondViewport")),
        )
        return {"data": base64.b64encode(shot).decode("ascii")}

    def get_screenshot_as_base64(self) -> str:
        """The PNG fallback, for when the JPEG path fails."""
        return base64.b64encode(self.page.screenshot()).decode("ascii")

    # --------------------------------------------------------------- where

    @property
    def current_url(self) -> str:
        return self.page.url or ""


def attach(page: Page) -> PageAsDriver:
    """Point the active recorder at this page, and start a step's framing from nothing.

    Clearing the focus matters as much as attaching. The subject is module state that
    outlives a test, so without this the first screenshot of a run would be framed on
    whatever the previous test happened to touch last -- a picture of the right screen aimed
    at the wrong thing, which is harder to spot than no picture at all.
    """
    driver = PageAsDriver(page)
    rec.clear_focus()
    rec.attach_driver(driver)
    return driver
