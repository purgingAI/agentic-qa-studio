"""Step recording and evidence capture.

The idea
--------
A test is written as a series of ``with step("...")`` blocks. Each block times itself,
captures a screenshot, and records whether it passed. When something raises inside a
block, that block is marked failed and we capture extra forensics -- the screenshot at
the moment of failure, the current URL, and any SEVERE browser console entries.

The test author writes no reporting code at all. They write steps; the evidence appears.
"""
from __future__ import annotations

import base64
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field, asdict
from typing import Any

from framework.config import settings

#: The recorder for the test currently executing. The pytest plugin swaps this in and out.
_ACTIVE: "Recorder | None" = None

#: The element the test last interacted with. Screenshots re-centre on it, so the picture
#: always shows the thing the step was about rather than wherever the page happened to be.
_FOCUS = None


def set_focus(element) -> None:
    global _FOCUS
    _FOCUS = element


def clear_focus() -> None:
    global _FOCUS
    _FOCUS = None


#: Brings the step's subject to the middle of the screen at capture time.
#:
#: This is deliberately stronger than the plain ``scrollIntoView`` it replaces. Measured on
#: the live portal, ``scrollIntoView({block:'center'})`` centres perfectly on the Profile
#: page -- but the portal also has a sticky sidebar header, a fixed user card, and the
#: narration pill pinned to the bottom of the viewport, any of which can sit over the very
#: element the screenshot exists to show.
#:
#: It returns a verdict rather than nothing, so Python can say in the report when framing
#: did not work instead of quietly shipping a picture of the wrong thing.
_FRAME_JS = r"""
  const el = arguments[0];
  if (!el || !el.getBoundingClientRect) return {found: false, why: 'not-an-element'};
  const rect = () => el.getBoundingClientRect();

  // Remember every scroll position this is about to change, so the capture can put the
  // page back exactly as the test left it.
  //
  // This is not tidiness. Framing scrolls an ancestor to centre the subject, and that
  // scroll SURVIVES the screenshot into the next step. On the Store List it pushed the
  // page's own "Enter Value" filter out of its clipping container: is_displayed() went
  // false, and the next step timed out waiting 30s for a control that had been on screen
  // moments before. Capturing evidence must never change what the page is doing.
  const saved = [[window, window.scrollX, window.scrollY]];
  for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
    if (n.scrollHeight > n.clientHeight + 2 || n.scrollWidth > n.clientWidth + 2) {
      saved.push([n, n.scrollLeft, n.scrollTop]);
    }
  }
  window.__p10_scrollSave = saved;

  let r = rect();
  if (!r.width && !r.height) return {found: false, why: 'not-rendered'};

  // A fixed element is already wherever it is going to be; scrolling cannot move it.
  const fixed = (() => {
    for (let n = el; n && n !== document.body; n = n.parentElement) {
      if (getComputedStyle(n).position === 'fixed') return true;
    }
    return false;
  })();

  if (!fixed) {
    el.scrollIntoView({block: 'center', inline: 'nearest'});

    // scrollIntoView moves the nearest scrollable ancestor, which is not always the one
    // that needed to move. Nudge the inner scroller AND the window, in that order, rather
    // than one or the other.
    const wantY = window.innerHeight / 2;
    for (let pass = 0; pass < 2; pass++) {
      r = rect();
      const dy = (r.top + r.height / 2) - wantY;
      if (Math.abs(dy) < 8) break;

      let box = null;
      for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
        const oy = getComputedStyle(n).overflowY;
        if (/(auto|scroll|overlay|hidden)/.test(oy) && n.scrollHeight > n.clientHeight + 2) {
          box = n; break;
        }
      }
      if (box) {
        const limit = box.scrollHeight - box.clientHeight;
        box.scrollTop = Math.max(0, Math.min(limit, box.scrollTop + dy));
      } else {
        window.scrollBy(0, dy);
      }
    }
  }

  // Push clear of any sticky or fixed furniture sitting over the subject -- the sidebar
  // header, the fixed user card, or the step-narration pill along the bottom.
  r = rect();
  if (!fixed && r.top >= 0 && r.top < window.innerHeight) {
    const mid = Math.min(Math.max(r.left + r.width / 2, 1), window.innerWidth - 1);
    const probeY = Math.min(Math.max(r.top + r.height / 2, 1), window.innerHeight - 1);
    for (const node of (document.elementsFromPoint(mid, probeY) || [])) {
      if (node === el || el.contains(node) || node.contains(el)) continue;
      const cs = getComputedStyle(node);
      if (cs.position !== 'fixed' && cs.position !== 'sticky') continue;
      const nr = node.getBoundingClientRect();
      if (!nr.height || nr.height > window.innerHeight * 0.5) continue;
      if (nr.bottom > r.top) window.scrollBy(0, -((nr.bottom - r.top) + 16));
      break;
    }
  }

  r = rect();
  const visibleH = Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
  return {
    found: true,
    fixed: fixed,
    top: Math.round(r.top),
    left: Math.round(r.left),
    height: Math.round(r.height),
    // How much of the subject actually made it into frame. Anything under ~0.5 means the
    // element is taller than the viewport, which is worth knowing but not worth retrying.
    visibleFraction: r.height ? Math.round((visibleH / r.height) * 100) / 100 : 0,
  };
"""

#: Rings the subject so a reader can see at a glance what the step was about, and hides the
#: narration pill for the duration of the capture so it cannot sit over page content.
#:
#: The ring is one absolutely-positioned element appended to <body>, so it cannot reflow the
#: page or change what any assertion would find. It is removed immediately after the frame
#: is taken.
_MARK_JS = r"""
  const el = arguments[0];
  const r = el.getBoundingClientRect();
  const pad = 6;

  // Belt and braces: never leave two rings on the page, whatever happened last time.
  const stale = document.getElementById('__p10_focus_ring');
  if (stale) stale.remove();

  // Position the ring the same way the subject is positioned.
  //
  // getBoundingClientRect() is viewport-relative. For a normal element, adding the page
  // scroll converts that to document coordinates, which is what position:absolute wants.
  // For a FIXED subject -- every modal, drawer and the refund authentication popup -- there
  // is no such conversion: it stays put while the document scrolls beneath it, so adding
  // the scroll offset pushes the ring that far off the element. On a scrolled page the ring
  // landed somewhere else entirely, circling the wrong thing.
  let isFixed = false;
  for (let n = el; n && n !== document.body; n = n.parentElement) {
    if (getComputedStyle(n).position === 'fixed') { isFixed = true; break; }
  }
  const offsetX = isFixed ? 0 : window.scrollX;
  const offsetY = isFixed ? 0 : window.scrollY;

  const ring = document.createElement('div');
  ring.id = '__p10_focus_ring';
  ring.style.cssText = [
    isFixed ? 'position:fixed' : 'position:absolute',
    'left:' + (r.left + offsetX - pad) + 'px',
    'top:' + (r.top + offsetY - pad) + 'px',
    'width:' + (r.width + pad * 2) + 'px',
    'height:' + (r.height + pad * 2) + 'px',
    'border:3px solid #ea5e22',
    'border-radius:10px',
    'box-shadow:0 0 0 3px rgba(234,94,34,.20)',
    'pointer-events:none',
    'z-index:2147483646'
  ].join(';');
  document.body.appendChild(ring);

  const pill = document.getElementById('__p10_narration');
  if (pill) pill.style.display = 'none';
  return true;
"""

_UNMARK_JS = r"""
  const ring = document.getElementById('__p10_focus_ring');
  if (ring) ring.remove();
  const pill = document.getElementById('__p10_narration');
  if (pill) pill.style.display = '';

  // Put every scroll position back where the test had it.
  const saved = window.__p10_scrollSave;
  if (saved) {
    for (const [node, left, top] of saved) {
      try {
        if (node === window) window.scrollTo(left, top);
        else { node.scrollLeft = left; node.scrollTop = top; }
      } catch (e) { /* a detached node is nothing to restore */ }
    }
    delete window.__p10_scrollSave;
  }
"""

#: Screenshot policy: "always" | "on-failure" | "never"
SCREENSHOT_MODE = "always"

#: JPEG quality for embedded evidence. 65 keeps UI text legible at a fraction of PNG size.
JPEG_QUALITY = 65

#: Anything matching these keys is masked before it can reach a report.
_SECRET_HINTS = ("password", "passwd", "pwd", "token", "secret", "authorization", "apikey", "api_key")


def mask_secrets(text: str) -> str:
    """Best-effort redaction so credentials never land in a shareable report."""
    if not text:
        return text
    import re

    out = text
    for hint in _SECRET_HINTS:
        out = re.sub(
            rf"({hint}['\"]?\s*[:=]\s*['\"]?)([^\s,'\"}}\)]{{3,}})",
            r"\1********",
            out,
            flags=re.IGNORECASE,
        )
    # Long opaque strings look like JWTs / bearer tokens.
    out = re.sub(r"\b(eyJ[A-Za-z0-9_\-\.]{20,})\b", "eyJ***redacted***", out)
    return out


@dataclass
class Step:
    index: int
    title: str
    status: str = "passed"          # passed | failed
    duration: float = 0.0
    screenshot: str | None = None   # base64 PNG
    url: str | None = None
    error: str | None = None
    detail: str | None = None
    diagnosis: dict | None = None
    #: Set when the screenshot could not be framed on the step's subject, so a reader knows
    #: the picture is showing the page rather than the thing the step was about.
    focus_note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Recorder:
    """Collects the evidence for one test."""

    test_id: str = ""
    steps: list[Step] = field(default_factory=list)
    driver: Any = None
    logs: list[str] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    diagnosis: dict | None = None
    #: True when the test carries @pytest.mark.bug_guard, i.e. it fails on
    #: purpose to pin a defect the product has not fixed yet.
    bug_guard: bool = False
    #: Why the last screenshot could not be framed, if it could not be.
    focus_note: str | None = None
    _counter: int = 0

    # ------------------------------------------------------------- capture

    def screenshot(self) -> str | None:
        """Capture the viewport as a ready-to-embed data URI.

        We ask Chrome for JPEG through the DevTools Protocol rather than taking Selenium's
        PNG. Measured on this project at 1920x1080: a 7-step report drops from 1499 KB to
        741 KB, so roughly half, at ~105 KB per frame with no meaningful loss when reading
        a UI screenshot.

        That still adds up. A 60-test suite averaging 7 steps would land near 45 MB, so
        for large suites run with ``--screenshots on-failure``, which keeps the forensics
        that matter and drops the rest.

        Before capturing, the step's subject is framed, allowed to stop moving, and ringed.
        A screenshot that does not show the thing the step was about is close to useless to
        whoever reads the report -- which was exactly the complaint that prompted this.
        """
        if not self.driver:
            return None

        self.focus_note = None
        marked = self._frame_and_mark()

        # One try/finally around BOTH capture paths. With the finally on the fallback alone,
        # a successful CDP capture returned before the marker was ever removed, and the
        # rings accumulated -- three steps in, a screenshot carried three of them.
        try:
            try:
                result = self.driver.execute_cdp_cmd(
                    "Page.captureScreenshot",
                    {"format": "jpeg", "quality": JPEG_QUALITY,
                     "captureBeyondViewport": False},
                )
                if result and result.get("data"):
                    return "data:image/jpeg;base64," + result["data"]
            except Exception:
                pass
            try:
                return "data:image/png;base64," + self.driver.get_screenshot_as_base64()
            except Exception:
                return None
        finally:
            if marked:
                self._unmark()

    # ------------------------------------------------- framing the subject

    def _frame_and_mark(self) -> bool:
        """Centre the step's subject, wait for it to settle, and ring it.

        Returns True when a marker was drawn and therefore needs removing afterwards.

        Everything here is best-effort: framing must never fail a test. But unlike before,
        a failure is *recorded* rather than silently swallowed -- a report that quietly
        shows the wrong part of the page is worse than one that says it could not aim.
        """
        from selenium.common.exceptions import (
            JavascriptException,
            StaleElementReferenceException,
        )

        if _FOCUS is None:
            self.focus_note = ("This step declared no subject, so the screenshot shows "
                               "the page as it stood.")
            return False

        try:
            verdict = self.driver.execute_script(_FRAME_JS, _FOCUS)
        except StaleElementReferenceException:
            # The element the step acted on has been removed -- a dropdown that closed, a
            # drawer that shut, or a navigation. Nothing to aim at, and saying so beats
            # pretending the framing worked.
            self.focus_note = ("The element this step acted on had left the page by the "
                               "time the screenshot was taken, so the view is unframed.")
            return False
        except (JavascriptException, Exception):
            self.focus_note = "The screenshot could not be framed on this step's subject."
            return False

        if not isinstance(verdict, dict) or not verdict.get("found"):
            self.focus_note = "This step's subject was not visible when the screenshot ran."
            return False

        # Seed the stability check with the position framing just measured, so a still
        # page confirms itself in one sample instead of three.
        self._settle_on(_FOCUS, seed=(verdict.get("top"), verdict.get("left")))

        try:
            self.driver.execute_script(_MARK_JS, _FOCUS)
        except Exception:
            pass
        # True whenever framing ran, not merely when the ring was drawn: the scroll
        # positions saved by _FRAME_JS have to be restored either way.
        return True

    def _settle_on(self, element, budget: float = 0.45, seed=None) -> None:
        """Wait until the subject stops moving, or the budget runs out.

        Polled synchronously rather than through requestAnimationFrame: Chrome throttles
        rAF to a near-standstill when its window is occluded, which is the normal state of
        a headful Selenium run sitting behind the editor. A rAF-based wait would hang there
        until the script timeout.

        ``seed`` is the position :data:`_FRAME_JS` already measured. Passing it in means the
        common case -- a page that is not moving at all -- needs ONE more sample rather than
        three, saving two 60ms sleeps on every framed step. Across 114 framed steps that is
        about 14 seconds a run spent confirming something already known. It carries only the
        subject's own position, which zip() handles: the first comparison checks what the
        seed knows about and the ones after it check the content too.

        Both axes are compared. Sampling only ``top`` calls a subject that slides in from
        the side "still": the store detail panel and the refund drawer animate horizontally,
        which is exactly when a capture is most likely to catch them mid-flight.
        """
        deadline = time.time() + budget
        previous = seed
        still = 0
        while time.time() < deadline:
            try:
                # The subject's own position, AND the bottom of whatever is inside it.
                #
                # A container can be perfectly still while its content is still arriving:
                # .ag-root-wrapper never moves, and the virtualised rows inside it travel
                # for a few frames after the scroll that centred the grid. Sampling only
                # the wrapper called that "settled" and the capture caught the redraw --
                # the same settlement row drawn twice, a few pixels apart, which reads as
                # the portal rendering wrongly.
                #
                # The last element child is the general version of "the content moved":
                # whatever sits at the bottom of a container is what shifts when its
                # contents reflow, and on a subject with no children it costs nothing.
                now = self.driver.execute_script(
                    "const e = arguments[0];"
                    "const r = e.getBoundingClientRect();"
                    "const tail = e.lastElementChild;"
                    "const t = tail ? tail.getBoundingClientRect() : r;"
                    "return [Math.round(r.top * 10) / 10, Math.round(r.left * 10) / 10,"
                    "        Math.round(t.top * 10) / 10, Math.round(t.left * 10) / 10];",
                    element)
            except Exception:
                return
            if previous is not None and all(
                    abs(a - b) < 1.0 for a, b in zip(now, previous)):
                still += 1
                if still >= 2:      # two consecutive quiet samples is enough
                    return
            else:
                still = 0
            previous = now
            time.sleep(0.06)

    def _unmark(self) -> None:
        try:
            self.driver.execute_script(_UNMARK_JS)
        except Exception:
            pass

    def current_url(self) -> str | None:
        try:
            return self.driver.current_url if self.driver else None
        except Exception:
            return None

    def collect_console(self) -> None:
        if not self.driver:
            return
        try:
            for entry in self.driver.get_log("browser"):
                if entry.get("level") == "SEVERE":
                    message = mask_secrets(entry.get("message", ""))[:500]
                    if message not in self.console_errors:
                        self.console_errors.append(message)
        except Exception:
            pass

    # --------------------------------------------------------------- record

    def log(self, message: str) -> None:
        stamped = f"{time.strftime('%H:%M:%S')}  {mask_secrets(str(message))}"
        self.logs.append(stamped)
        print(stamped, flush=True)

    def add(self, step: Step) -> None:
        self.steps.append(step)

    def next_index(self) -> int:
        self._counter += 1
        return self._counter

    def to_dict(self) -> dict[str, Any]:
        return {
            "steps": [s.to_dict() for s in self.steps],
            "logs": self.logs,
            "console_errors": self.console_errors,
            "diagnosis": self.diagnosis,
        }


# ------------------------------------------------------------------ plumbing


def set_active(recorder: Recorder | None) -> None:
    global _ACTIVE
    _ACTIVE = recorder


def active() -> Recorder | None:
    return _ACTIVE


def attach_driver(driver) -> None:
    if _ACTIVE is not None:
        _ACTIVE.driver = driver


def log(message: str) -> None:
    """Write a line into the report's log for the current test."""
    if _ACTIVE is not None:
        _ACTIVE.log(message)
    else:
        print(message, flush=True)


# ---------------------------------------------------------------- public API


@contextmanager
def step(title: str, detail: str | None = None):
    """Record one visible step of a test.

    Usage::

        with step("Open Store List from the sidebar"):
            app.sidebar.go_to("Store List")

    Everything inside the block is timed. On the way out we take a screenshot and record
    the result. If the block raises, the step is marked failed, forensics are captured,
    and the exception continues to propagate so pytest still fails the test.
    """
    recorder = _ACTIVE
    started = time.perf_counter()

    if recorder is None:  # running outside the plugin (e.g. a quick manual script)
        print(f"  -> {title}", flush=True)
        yield
        return

    index = recorder.next_index()
    recorder.log(f"STEP {index}: {title}")

    # Show the step name in the browser so a screen recording explains itself.
    if recorder.driver is not None:
        try:
            recorder.driver.execute_script(
                """
                const msg = arguments[0];
                let el = document.getElementById('__p10_narration');
                if (!el) {
                  el = document.createElement('div');
                  el.id = '__p10_narration';
                  el.style.cssText = [
                    'position:fixed','left:50%','bottom:28px','transform:translateX(-50%)',
                    'z-index:2147483647','max-width:78vw','padding:11px 20px',
                    'background:linear-gradient(90deg,#ffbb07 0%,#ea5e22 45%,#ef1a23 100%)',
                    'color:#fff','font:500 14px/1.35 Outfit,Helvetica Neue,Arial,sans-serif',
                    'border-radius:9999px','box-shadow:0 6px 22px rgba(0,0,0,.28)',
                    'pointer-events:none','letter-spacing:.2px','text-align:center'
                  ].join(';');
                  document.body.appendChild(el);
                }
                el.textContent = msg;
                """,
                f"{index}. {title}",
            )
        except Exception:
            pass

    record = Step(index=index, title=title, detail=detail)

    # Hold on the caption before anything moves, so a viewer can read what is about to
    # happen. This is the pause that makes a run followable: slowing every individual
    # action just stretches the same blur, whereas a beat at the boundary between one
    # intent and the next is where the eye actually needs time. Zero unless the run was
    # started in presentation pace.
    if settings.step_pause_ms > 0:
        time.sleep(settings.step_pause_ms / 1000.0)

    # The subject is NOT cleared here, and that is deliberate.
    #
    # It used to be, to stop a step framing whatever "the previous step, or the previous
    # TEST, last touched". The previous test is a real problem and is handled where the
    # recorder is built, once per test. The previous step is the opposite of a problem: a
    # check reads in one step and asserts in the next, and the assertion is ABOUT what was
    # read. Clearing between them threw away the only subject those steps will ever have,
    # and left the whole page as the evidence on the step whose picture matters most.
    #
    # A subject that has since left the page is already handled: the framing script raises,
    # the recorder notes "the element this step acted on had left the page", and the
    # screenshot falls back to the whole page -- which is what these steps were getting
    # anyway.
    recorder.focus_note = None

    try:
        yield record
    except Exception as exc:
        record.status = "failed"
        record.duration = time.perf_counter() - started
        record.screenshot = recorder.screenshot()
        record.focus_note = recorder.focus_note
        record.url = recorder.current_url()
        record.error = mask_secrets(
            f"{type(exc).__name__}: {exc}\n\n{traceback.format_exc()}"
        )
        recorder.collect_console()

        # Diagnose now, not later: the network log and console are read from the live
        # browser, and by the time the report is written the session is long gone.
        try:
            from framework.reporting import diagnose as _diag

            network = _diag.collect_network(recorder.driver) if recorder.driver else []
            record.diagnosis = _diag.diagnose(
                type(exc).__name__,
                mask_secrets(str(exc)),
                console_errors=recorder.console_errors,
                network=network,
                step_title=title,
                url=record.url or "",
                bug_guard=recorder.bug_guard,
            )
            recorder.diagnosis = record.diagnosis
        except Exception:
            record.diagnosis = None

        recorder.add(record)
        recorder.log(f"STEP {index} FAILED: {type(exc).__name__}: {exc}")
        if record.diagnosis:
            recorder.log(
                f"   likely cause: {record.diagnosis['layer_label']} -- "
                f"{record.diagnosis['what_happened']}"
            )
        raise
    else:
        record.duration = time.perf_counter() - started
        record.url = recorder.current_url()
        if SCREENSHOT_MODE == "always":
            record.screenshot = recorder.screenshot()
            record.focus_note = recorder.focus_note
        recorder.add(record)


def attach_screenshot(title: str = "Screenshot") -> None:
    """Capture an extra screenshot outside of a step."""
    if _ACTIVE is None:
        return
    _ACTIVE.add(
        Step(
            index=_ACTIVE.next_index(),
            title=title,
            screenshot=_ACTIVE.screenshot(),
            url=_ACTIVE.current_url(),
        )
    )
