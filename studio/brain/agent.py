"""The live runner: executes written test cases on the real product, step by step, while the Studio watches.

No scripts are needed. For each case Claude looks at the screen, picks ONE action, the runner does it, and
the loop repeats until every expected result is checked:
  web products (Merchant Portal, Admin Console)   Playwright Chromium; Claude sees a screenshot plus a numbered list
                                           of the clickable elements, and acts on an element number
  apps (Customer App, OpenWallet Biz)           a tester's phone (USB / Wi-Fi) through the phone helper + adb; Claude sees the screen
                                           and taps by position (Flutter screens have no element tree to read)
What makes it safe to point at UAT:
  - secrets never reach the model: it types {{USER}} / {{PASSWORD}} / {{MPIN}}, the runner fills them in
  - a case that changes data only runs when the tester allowed it, and paying / refunding real money is refused
  - when it needs something only a person has (an OTP), it asks the tester in the Studio and waits
  - every step keeps its screenshot, Claude's reason, and the checks — the evidence behind each verdict
Values found in one case (a payment link id) are kept in the run's memory and handed to the next ones, so a
link created in the Biz app can be looked up in Admin Console in the same run.
"""
from __future__ import annotations

import concurrent.futures as cf
import io
import json
import re
import shlex
import threading
import time
import uuid
from pathlib import Path

from . import creds, devices, llm, sources

DATA = Path(__file__).resolve().parent.parent.parent / "data" / "brain" / "agent"
RUNS: dict[str, "Run"] = {}
RECIPES = DATA.parent / "recipes"                           # the path a passing case took, replayed next time without the model
ACT_TOOL = {"name": "act", "description": "Do the next action on the screen (one per turn) and report checks.",
            "input_schema": {"type": "object", "required": ["thought", "action"], "properties": {
                "thought": {"type": "string", "description": "what you see and why this action, one sentence"},
                "step": {"type": "integer"},
                "action": {"type": "string", "enum": ["click", "tap", "type", "select", "key", "scroll", "goto", "swipe", "back", "restart", "open_url", "paste", "app", "wait", "ask", "done"]},
                "i": {"type": "integer", "description": "element number (web)"}, "x": {"type": "number"}, "y": {"type": "number"},
                "text": {"type": "string"}, "enter": {"type": "boolean"}, "key": {"type": "string"}, "dy": {"type": "integer"},
                "path": {"type": "string"}, "dir": {"type": "string", "enum": ["up", "down", "left", "right"]}, "seconds": {"type": "number"},
                "question": {"type": "string"}, "verdict": {"type": "string", "enum": ["pass", "fail", "blocked"]}, "summary": {"type": "string"},
                "checks": {"type": "array", "items": {"type": "object", "required": ["expected", "ok"], "properties": {
                    "expected": {"type": "string"}, "ok": {"type": "boolean"}, "evidence": {"type": "string"}}}},
                "note": {"type": "object", "additionalProperties": {"type": "string"}},
                "then": {"type": "array", "maxItems": 4, "description": "more actions on THIS same screen, run in order without looking again",
                         "items": {"type": "object", "required": ["action"], "properties": {
                             "action": {"type": "string", "enum": ["click", "tap", "type", "select", "key", "scroll", "swipe", "back", "paste"]},
                             "i": {"type": "integer"}, "x": {"type": "number"}, "y": {"type": "number"}, "text": {"type": "string"},
                             "enter": {"type": "boolean"}, "key": {"type": "string"}, "dy": {"type": "integer"},
                             "dir": {"type": "string", "enum": ["up", "down", "left", "right"]}}}}}}}
ORDER = ["biz_app", "customer_app", "merchant_portal", "admin_console"]
MAX_STEPS = 28

SYSTEM = """You are OpenWallet's live test runner. You operate {product} ({surface}) to execute ONE written test case, like a careful manual tester.
Each turn you get the case, what you did so far, and the current screen. Call the "act" tool with ONE next action:
{{"thought": "what you see and why this action (one sentence)",
  "step": <number of the case step you are on>,
  "action": {actions},
  ... the fields that action needs ...,
  "checks": [{{"expected": "<an expected result of the case>", "ok": true|false, "evidence": "what on screen proves it"}}],
  "note": {{"key": "value"}}}}
Actions:
{action_help}
  "wait"      {{"seconds": 1-8}}  — the screen is loading
  "ask"       {{"question": "…"}}  — you need something only a person has (an OTP, a test account). The tester answers.
  "done"      {{"verdict": "pass"|"fail"|"blocked", "summary": "one or two sentences a manager understands"}}
Rules:
- Sign-in: type the placeholders literally — {{{{USER}}}}, {{{{PASSWORD}}}}, {{{{MOBILE}}}}, {{{{MPIN}}}} — the runner fills in the real values.
- Report "checks" the moment an expected result is visibly true or false; check each expected result once, using its exact wording.
- Finish as soon as every expected result is checked — do not keep exploring.
- Be fast: when the next few actions are certain on THIS screen (fill several fields, tick a box, then press the button),
  put them in "then" — they run in order without another look. Stop the chain at anything that opens a new screen.
- You may finish ("done") in the same turn as your last checks.
- "pass" only when every expected result was checked ok. "fail" when the product shows a defect (wrong value, error,
  missing feature the case requires). "blocked" when you cannot reach the point of the test (no data, no access, app not built for it).
- {mutating}
- Never pay, refund, transfer or approve money movement. Never change limits, fees, roles or configuration unless the case
  is exactly about that and data changes are allowed.
- Use "note" to remember values later cases may need (e.g. {{"payment_link_id": "PL123"}}).
- Do not repeat a failing action more than twice — try another way or finish with "blocked".
- If the screen shows something unrelated (a popup, a tour, an update prompt), dismiss it first.
- Never "ask" the tester to do something you can do yourself: on a phone you can open links in its browser (open_url),
  paste a copied link (paste) and come back (app). Ask only for what a person has (OTP, account, approval)."""

WEB_ACTIONS = """  "click"     {"i": <element number>}                 — or {"x": <px>, "y": <px>} on the screenshot if it has no number
  "type"      {"i": <element number>, "text": "…", "enter": false}
  "select"    {"i": <element number>, "text": "<option label>"}
  "key"       {"key": "Enter" | "Escape" | "Tab"}
  "scroll"    {"dy": 600 | -600, "i": <optional element number inside the list/grid to scroll>}
  "goto"      {"path": "/#/route"}  — only for routes you saw in a link or the map"""
APP_ACTIONS = """  "tap"       {"x": <px>, "y": <px>}   — position on the screenshot you are given ({w}x{h})
  "type"      {"text": "…", "enter": false}       — into the focused field (tap the field first)
  "swipe"     {"dir": "up" | "down" | "left" | "right"}   — up scrolls the page down (and passes "swipe up to enter" screens)
  "back"      {}
  "restart"   {}   — relaunch the app from scratch
  "open_url"  {"text": "https://…"}   — open a link in the phone's browser (e.g. a payment link to check its page).
              The link is not on screen but was copied? {"text": "about:blank"}, tap the browser's address bar, "paste", Enter.
  "paste"     {}   — paste the clipboard into the focused field
  "app"       {}   — come back to the app under test (after the browser), where you left it"""


class Run:
    def __init__(self, title: str, items: list[dict], allow_mutating: bool, scope: str | None = None):
        self.id = time.strftime("%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        self.title, self.items, self.allow_mutating, self.scope = title, items, allow_mutating, scope
        self.state, self.events, self.results, self.memory = "queued", [], [], {}
        self.lanes: dict[str, dict] = {}                    # lane → {product, current, frame, src, state}
        self._tl = threading.local()                        # which lane this thread is working for
        self._ask_lock = threading.Lock()                   # lanes ask the tester one at a time
        self.question: str | None = None
        self._answer: str | None = None
        self._answered = threading.Event()
        self.stop = threading.Event()
        self.started, self.finished = time.time(), None
        self.dir = DATA / self.id
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    @property
    def lane(self) -> dict:
        return getattr(self._tl, "lane", None) or {}

    @property
    def current(self) -> dict | None:
        live = [l for l in self.lanes.values() if l.get("current")]
        return max(live, key=lambda l: l.get("since", 0))["current"] if live else None

    def event(self, kind: str, text: str, **kw) -> dict:
        cur = self.lane.get("current") or {}
        with self._lock:
            e = {"n": len(self.events), "t": time.time(), "kind": kind, "text": text,
                 "case": cur.get("id"), "product": cur.get("product") or self.lane.get("product"), "lane": self.lane.get("id")} | kw
            self.events.append(e)
        return e

    def shot(self, jpeg: bytes) -> str:
        name = f"{len(self.events):04d}-{uuid.uuid4().hex[:4]}.jpg"
        (self.dir / name).write_bytes(jpeg)
        return name

    def ask(self, q: str, timeout: int = 600) -> str | None:
        with self._ask_lock:
            self.question, self._answer = f"{self.lane.get('name', '')}: {q}".strip(": "), None
            self._answered.clear()
            self.state = "waiting"
            self.event("ask", q)
            ok = self._answered.wait(timeout)
            self.state, self.question = "running", None
            return self._answer if ok else None

    def answer(self, text: str) -> None:
        self._answer = text
        self._answered.set()

    def view(self, since: int = 0) -> dict:
        done = [r for r in self.results]
        return {"id": self.id, "title": self.title, "state": self.state, "scope": self.scope, "question": self.question,
                "current": self.current, "memory": self.memory, "started": self.started, "finished": self.finished,
                "allow_mutating": self.allow_mutating,
                "lanes": [{k: l.get(k) for k in ("id", "name", "product", "kind", "device", "current", "state", "done", "total")} for l in self.lanes.values()],
                "items": [{"id": i["case"]["id"], "title": i["case"]["title"], "product": i["product"]} for i in self.items],
                "results": done, "events": self.events[since:],
                "summary": {"total": len(self.items), "pass": sum(r["verdict"] == "pass" for r in done),
                            "fail": sum(r["verdict"] == "fail" for r in done), "blocked": sum(r["verdict"] == "blocked" for r in done),
                            "skipped": sum(r["verdict"] == "skipped" for r in done)}}

    def save(self) -> None:
        (self.dir / "run.json").write_text(json.dumps(self.view() | {"events": self.events}, ensure_ascii=False, default=str))


def _secrets(pid: str) -> dict:
    c = creds.get(pid) or (creds.get("portal") if pid == "merchant_portal" else None) or {}
    out = {"{{USER}}": c.get("user") or "", "{{MOBILE}}": c.get("user") or "", "{{PASSWORD}}": c.get("secret") or "",
           "{{MPIN}}": c.get("secret") or ""}
    return out


def _fill(text: str, secrets: dict) -> str:
    for k in re.findall(r"\{\{[A-Z]+\}\}", text):
        if not secrets.get(k):
            raise RuntimeError(f"no value saved for {k} — ask the tester for it, then type {{{{ANSWER}}}}")
    for k, v in secrets.items():
        text = text.replace(k, v)
    return text


def _parse(raw: str) -> dict:
    """The first JSON object in the answer (the model sometimes adds a word after it)."""
    dec = json.JSONDecoder()
    i = raw.find("{")
    while i != -1:
        try:
            obj, _ = dec.raw_decode(raw[i:])
            if isinstance(obj, dict) and obj.get("action"):
                return obj
        except ValueError:
            pass
        i = raw.find("{", i + 1)
    return {"action": "wait", "seconds": 1, "thought": "(looking at the screen again)", "_raw": raw[-300:]}


# ── drivers ──────────────────────────────────────────────────────────────────────────
_ELEMENTS_JS = r"""() => {
  const sel = 'a,button,input,select,textarea,[role=button],[role=tab],[role=menuitem],[role=option],[role=checkbox],[role=switch],[role=link],mat-select,mat-option,.mat-mdc-option,.dropdown-item,[onclick],[routerlink]';
  document.querySelectorAll('[data-qa-i]').forEach(e => e.removeAttribute('data-qa-i'));
  const out = [], keys = []; let i = 0;
  for (const e of document.querySelectorAll(sel)) {
    const r = e.getBoundingClientRect();
    if (r.width < 3 || r.height < 3 || r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) continue;
    const cs = getComputedStyle(e); if (cs.visibility === 'hidden' || cs.display === 'none' || +cs.opacity === 0) continue;
    let t = (e.innerText || e.value || e.getAttribute('aria-label') || e.title || e.getAttribute('formcontrolname') || e.name || e.id || '').trim().replace(/\s+/g, ' ').slice(0, 60);
    e.setAttribute('data-qa-i', i);
    const field = e.closest('mat-form-field, .form-group, .form-field, td, th');
    const lab = field ? ((field.querySelector('label, mat-label') || {}).innerText || '') : '';
    const stableId = e.id && !/\d{2,}|[a-f0-9]{8,}/i.test(e.id) ? e.id : '';   // generated ids change every load
    const named = e.getAttribute('formcontrolname') || e.name || stableId || e.getAttribute('aria-label') || e.placeholder || lab.trim().slice(0, 40);
    const own = /^(INPUT|TEXTAREA)$/.test(e.tagName) ? '' : t.slice(0, 40);
    keys.push(`${e.tagName.toLowerCase()}|${e.type || ''}|${named || ''}|${own}`);
    out.push(`[${i}] ${e.tagName.toLowerCase()}${e.type ? ':' + e.type : ''} "${t}"${e.placeholder ? ' placeholder="' + e.placeholder + '"' : ''}${e.disabled ? ' (disabled)' : ''}${e.checked ? ' (checked)' : ''} @${Math.round(r.x + r.width / 2)},${Math.round(r.y + r.height / 2)}`);
    if (++i >= 140) break;
  }
  return {elements: out, keys, text: (document.body.innerText || '').replace(/\n{2,}/g, '\n').slice(0, 6000), url: location.href, title: document.title};
}"""


_SESSIONS: dict[str, dict] = {}                            # product → Playwright storage state (memory only, like the logins)
_SETTLE_JS = """(max) => new Promise(res => {
  let t; const done = () => { obs.disconnect(); clearTimeout(t); res(true); };
  const obs = new MutationObserver(() => { clearTimeout(t); t = setTimeout(done, 250); });
  obs.observe(document.body, {subtree: true, childList: true, attributes: true, characterData: true});
  t = setTimeout(done, 250); setTimeout(done, max);
})"""
_BUSY_JS = """() => [...document.querySelectorAll('mat-spinner, mat-progress-spinner, mat-progress-bar, .spinner, .loader, .loading, .ngx-spinner-overlay, [class*="spinner"], [class*="loader"]')]
  .some(e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return r.width > 4 && r.height > 4 && cs.visibility !== 'hidden' && cs.display !== 'none' && +cs.opacity > 0; })"""


class WebDriver:
    surface = "a web portal in Chrome"

    def __init__(self, run: Run, p: dict):
        from playwright.sync_api import sync_playwright
        self.run, self.p, self.lane = run, p, run.lane
        self.base = p["env"]["web"].rstrip("/")
        self.pw = sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
            state = _SESSIONS.get(p["id"])
            self.ctx = self.browser.new_context(viewport={"width": 1366, "height": 800}, ignore_https_errors=True, storage_state=state)
            self.page = self.ctx.new_page()
            self.size = (1366, 800)
            login = p["env"].get("login") or {}
            self._open(self.base + ("/" if state else login.get("url", "/")))
            self.sign_in()
        except Exception:
            self.pw.stop()                                  # or the next start in this thread refuses to run
            raise

    def _open(self, url: str) -> None:
        """Slow UAT days: retry once, and act as soon as the page is drawn rather than fully loaded."""
        for attempt in (1, 2):
            try:
                self.page.goto(url, wait_until="commit", timeout=60000)
                self.page.wait_for_load_state("domcontentloaded", timeout=60000)
                break
            except Exception:                               # noqa: BLE001
                if attempt == 2:
                    raise
                self.run.event("info", f"{self.p['name']} is slow to answer — trying again")
        self.settle(5000)

    def settle(self, max_ms: int = 2500, busy_s: float = 10) -> None:
        """Wait until the page stops changing (Angular apps poll, so the network is never idle)."""
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=max_ms)
            self.page.evaluate(_SETTLE_JS, max_ms)
            end = time.time() + busy_s                      # a loading spinner: wait it out here, not with a model turn
            while time.time() < end and self.page.evaluate(_BUSY_JS):
                self.page.wait_for_timeout(300)
        except Exception:                                   # noqa: BLE001 — mid-navigation
            self.page.wait_for_timeout(400)

    def sign_in(self) -> None:
        """Scripted sign-in when the product says how and a login is saved — no model call, ~3 s."""
        login, c = self.p["env"].get("login") or {}, _secrets(self.p["id"])
        if not login.get("user") or not c["{{USER}}"]:
            return
        try:
            if not self.page.locator(login["user"]).first.is_visible(timeout=1500):
                self.run.event("info", f"Already signed in to {self.p['name']} (session kept)")
                return
        except Exception:                                   # noqa: BLE001
            return
        t0 = time.time()
        self.page.locator(login["user"]).first.fill(c["{{USER}}"])
        self.page.locator(login["password"]).first.fill(c["{{PASSWORD}}"])
        if login.get("tick"):
            box = self.page.locator(login["tick"]).first
            if box.count() and not box.is_checked():
                box.check()
        self.page.locator(login["submit"]).first.click()
        try:
            self.page.wait_for_function("(sel) => !document.querySelector(sel) || !document.querySelector(sel).offsetParent", arg=login["user"], timeout=20000)
        except Exception:                                   # noqa: BLE001 — a dialog or an error: the runner sees it next
            pass
        self.settle(3000)
        _SESSIONS[self.p["id"]] = self.ctx.storage_state()
        self.run.event("info", f"Signed in to {self.p['name']} in {time.time() - t0:.1f} s (scripted — no model call)")

    def look(self) -> tuple[bytes, str]:
        try:
            info = self.page.evaluate(_ELEMENTS_JS)
        except Exception:                                   # noqa: BLE001 — navigating
            self.page.wait_for_timeout(800)
            info = self.page.evaluate(_ELEMENTS_JS)
        self.els = dict(enumerate(info.get("keys") or []))   # element number → a key that survives a reload
        jpeg = self.page.screenshot(type="jpeg", quality=60)
        self.lane["frame"] = jpeg
        text = (f"URL: {info['url']}\nTITLE: {info['title']}\nCLICKABLE ELEMENTS (number, tag, text, centre):\n" + "\n".join(info["elements"])
                + f"\nVISIBLE TEXT:\n{info['text']}")
        return jpeg, text

    def describe(self, a: dict) -> dict | None:
        if a.get("i") is None or int(a["i"]) not in self.els:
            return None
        k = self.els[int(a["i"])]
        return {"key": k, "nth": sum(1 for i, x in self.els.items() if x == k and i < int(a["i"]))}

    def resolve(self, a: dict, desc: dict | None) -> dict | None:
        """A learned action, pointed at today's element number (the page numbers its elements afresh each look)."""
        if a.get("i") is None:
            return a
        if not isinstance(desc, dict):
            return None
        for attempt in range(4):                            # the screen may still be drawing
            if attempt:
                self.settle(800, 3)
            self.look()
            tag, typ, named, own = (desc["key"].split("|") + ["", "", "", ""])[:4]
            tiers = [lambda x: x == desc["key"],                                   # the same element
                     lambda x: x.split("|")[0] == tag and own and x.split("|")[3] == own,       # same tag and words
                     lambda x: x.split("|")[:3] == [tag, typ, named] and named]                 # same named field
            for match in tiers:
                hits = sorted(i for i, x in self.els.items() if match(x))
                if hits:
                    return dict(a, i=hits[min(desc["nth"], len(hits) - 1)])
            self.page.wait_for_timeout(500)
        return None

    def home(self) -> None:
        """Every case starts on the product's home screen, so a learned path always starts in the same place."""
        try:
            self._open(self.base + "/")
        except Exception:                                   # noqa: BLE001
            pass

    def idle(self, fut: cf.Future) -> None:
        """Keep the live view moving while Claude thinks."""
        while not fut.done():
            try:
                self.lane["frame"] = self.page.screenshot(type="jpeg", quality=55)
            except Exception:                               # noqa: BLE001
                pass
            self.page.wait_for_timeout(400)

    def act(self, a: dict, secrets: dict) -> str:
        kind = a.get("action")
        loc = (lambda: self.page.locator(f'[data-qa-i="{int(a["i"])}"]').first) if a.get("i") is not None else None
        if kind == "click":
            if loc:
                loc().click(timeout=8000)
            else:
                self.page.mouse.click(float(a["x"]), float(a["y"]))
        elif kind == "type":
            t = _fill(str(a.get("text", "")), secrets)
            if loc:
                loc().fill(t, timeout=8000)
            else:
                self.page.keyboard.type(t)
            if a.get("enter"):
                self.page.keyboard.press("Enter")
        elif kind == "select":
            el = loc()
            if el.evaluate("e => e.tagName") == "SELECT":
                el.select_option(label=str(a.get("text")), timeout=8000)
            else:
                el.click(timeout=8000)
                self.page.wait_for_timeout(300)
                self.page.get_by_text(str(a.get("text")), exact=False).last.click(timeout=8000)
        elif kind == "key":
            self.page.keyboard.press(str(a.get("key") or "Enter"))
        elif kind == "scroll":
            dy = int(a.get("dy") or 600)
            if loc:                                         # scroll the list/grid that holds this element, not the page
                loc().evaluate("""(e, dy) => { let p = e; while (p && p !== document.body) { const cs = getComputedStyle(p);
                    if (/(auto|scroll)/.test(cs.overflowY) && p.scrollHeight > p.clientHeight) { p.scrollBy(0, dy); return; } p = p.parentElement; }
                    window.scrollBy(0, dy); }""", dy)
            else:
                self.page.mouse.wheel(0, dy)
        elif kind == "goto":
            self._open(self.base + "/" + str(a.get("path", "")).lstrip("/"))
        elif kind == "wait":
            self.page.wait_for_timeout(1000 * min(8, float(a.get("seconds") or 2)))
            return "waited"
        else:
            return f"FAILED: {kind} is not an action here"
        self.settle()
        return "ok"

    def close(self) -> None:
        try:
            _SESSIONS[self.p["id"]] = self.ctx.storage_state()   # the next run starts signed in
        except Exception:                                   # noqa: BLE001
            pass
        for f in (self.ctx.close, self.browser.close, self.pw.stop):
            try:
                f()
            except Exception:                               # noqa: BLE001
                pass


class AppDriver:
    surface = "an Android app on a phone"
    W = 540                                                 # the screenshot width Claude sees

    def __init__(self, run: Run, p: dict):
        self.run, self.p, self.lane = run, p, run.lane
        self.dev = self.lane.get("device")
        d = devices.device(self.dev) if self.dev else None
        if not d:
            raise RuntimeError("no Android phone is connected — run the phone helper on a laptop (Devices page)")
        if d.get("state") == "unauthorized":
            raise RuntimeError(f"{d['model']} is waiting for you to tap 'Allow USB debugging' on its screen")
        if not d.get("booted"):
            raise RuntimeError(f"{d['model']} on {d['host']} is still starting")
        self.package = devices.installed(d).get(p["id"])
        if not self.package:
            raise RuntimeError(f"{p['name']} is not installed on {d['model']} ({d['host']}) — install its APK in Devices")
        devices.screencap(self.dev, width=self.W)           # learns the real screen size
        devices.wake(self.dev)                              # screen on (kept on while on USB), swipe lock away
        devices.launch(self.dev, self.package, fresh=False)  # keep the app's session: no cold start, no new login
        time.sleep(1.5 if d.get("kind") == "phone" else 2.5)
        self.scale = 2.0
        self.size = (self.W, 1200)
        self.black = 0

    def look(self) -> tuple[bytes, str]:
        img = devices.screencap(self.dev, width=self.W)     # a phone sends it already shrunk to ~540 px
        if devices.is_black(img):                           # FLAG_SECURE: look again once (a black splash is brief)
            time.sleep(1.2)
            img = devices.screencap(self.dev, width=self.W)
            if devices.is_black(img):
                self.black += 1
                if self.black >= 2:
                    raise RuntimeError(f"{self.p['name']} blocks screenshots (FLAG_SECURE / no_screenshot), so the runner cannot "
                                       "see it — use a testing build with screenshots allowed")
        devices.push(self.dev, img)
        real_w, real_h = devices.size(self.dev)
        self.scale = real_w / self.W
        h = round(real_h / self.scale)
        self.size = (self.W, h)
        buf = io.BytesIO()
        img.resize((self.W, h)).save(buf, "JPEG", quality=70)
        return buf.getvalue(), f"SCREEN: {self.W}x{h} px (tap positions are in these pixels)"

    def describe(self, a: dict) -> dict | None:
        return None

    def resolve(self, a: dict, desc: dict | None) -> dict | None:
        return a

    def home(self) -> None:
        pass

    def idle(self, fut: cf.Future) -> None:
        while not fut.done():
            devices.watch(self.dev)
            time.sleep(0.3)

    def act(self, a: dict, secrets: dict) -> str:
        kind, s = a.get("action"), self.scale
        if kind in ("tap", "click"):
            devices.tap(self.dev, float(a["x"]) * s, float(a["y"]) * s)
        elif kind == "type":
            devices.type_text(self.dev, _fill(str(a.get("text", "")), secrets))
            if a.get("enter"):
                devices.key(self.dev, "enter")
        elif kind == "swipe":
            w, h = self.size[0] * s, self.size[1] * s
            d = a.get("dir", "up")
            x1, y1, x2, y2 = {"up": (w / 2, h * .88, w / 2, h * .3), "down": (w / 2, h * .3, w / 2, h * .72),
                              "left": (w * .85, h / 2, w * .15, h / 2), "right": (w * .15, h / 2, w * .85, h / 2)}.get(d, (w / 2, h * .72, w / 2, h * .3))
            devices.swipe(self.dev, x1, y1, x2, y2, 850)
        elif kind == "back":
            devices.key(self.dev, "back")
        elif kind == "restart":
            devices.launch(self.dev, self.package, fresh=True)
            time.sleep(5)
        elif kind == "key":
            devices.key(self.dev, str(a.get("key") or "enter"))
        elif kind == "open_url":
            url = str(a.get("text") or a.get("path") or "").strip()
            if not re.fullmatch(r"(https?://\S+|about:blank)", url):
                return "FAILED: open_url needs an http(s) link"
            devices.sh(self.dev, f"am start -a android.intent.action.VIEW -d {shlex.quote(url)}")
            time.sleep(2.5)
            return "ok"
        elif kind == "paste":
            devices.key(self.dev, "279")                    # KEYCODE_PASTE into the focused field
        elif kind == "app":
            devices.launch(self.dev, self.package, fresh=False)
            time.sleep(1.5)
            return "ok"
        elif kind == "wait":
            time.sleep(min(8, float(a.get("seconds") or 2)))
            return "waited"
        else:
            return f"FAILED: {kind} is not an action here"
        time.sleep(0.9 if kind in ("tap", "click", "type") else 1.2)
        return "ok"

    def close(self) -> None:
        pass


# ── one case ─────────────────────────────────────────────────────────────────────────
def _case_text(c: dict) -> str:
    lines = [f"CASE {c['id']}: {c['title']}"]
    if c.get("preconditions"):
        lines.append("PRECONDITIONS: " + "; ".join(c["preconditions"]))
    lines.append("STEPS:\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(c.get("steps") or [], 1)))
    lines.append("EXPECTED RESULTS:\n" + "\n".join(f"- {e}" for e in c.get("expected") or []))
    if c.get("data"):
        lines.append(f"TEST DATA: {c['data']}")
    return "\n".join(lines)


def _recipe_path(p: dict, c: dict) -> Path:
    import hashlib
    sig = hashlib.md5(json.dumps([c.get("steps"), c.get("expected")], sort_keys=True).encode()).hexdigest()[:8]
    return RECIPES / p["id"] / f"{re.sub(r'[^A-Za-z0-9_-]', '_', c['id'])}-{sig}.json"


def _replay(run: Run, drv, p: dict, c: dict, secrets: dict, history: list[str], checkpoint=None) -> int:
    """Replay the learned path of this case. Returns how many actions ran; stops at the first one that no longer fits."""
    f = _recipe_path(p, c)
    if not f.exists():
        return 0
    steps = json.loads(f.read_text())["actions"]
    run.event("info", f"Replaying the {len(steps)} learned actions for this case — no model calls until the checks")
    done = 0
    for st in steps:
        if run.stop.is_set():
            break
        if st.get("checkpoint"):                            # a screen where checks were made: one look, no action
            if checkpoint:
                checkpoint()
            continue
        a = drv.resolve(st["act"], st.get("desc"))
        if a is None:
            run.event("info", f"The screen changed at learned action {done + 1} — Claude takes over from here", wanted=(st.get("desc") or {}).get("key"))
            break
        try:
            res = drv.act(a, secrets)
        except Exception as exc:                            # noqa: BLE001
            res = f"FAILED: {str(exc).splitlines()[0][:120]}"
        run.event("step", _describe(a), thought="(learned path — replayed)", action=a.get("action"), replay=True)
        history.append(f"r{done + 1}. {_describe(a)} → {res} (replayed)")
        if res.startswith("FAILED"):
            break
        done += 1
    return done


def run_case(run: Run, drv, p: dict, c: dict, rules: list[str]) -> dict:
    secrets = _secrets(p["id"])
    is_app = isinstance(drv, AppDriver)
    acts = APP_ACTIONS.replace("{w}", str(drv.size[0])).replace("{h}", str(drv.size[1])) if is_app else WEB_ACTIONS
    system = SYSTEM.format(product=p["name"], surface=drv.surface, actions='"' + '" | "'.join(
        (["tap", "type", "swipe", "back", "restart", "open_url", "paste", "app"] if is_app else ["click", "type", "select", "key", "scroll", "goto"]) + ["wait", "ask", "done"]) + '"',
        action_help=acts, mutating=("Data changes ARE allowed in this run (it is UAT): you may create records the case needs."
                                    if run.allow_mutating else "Data changes are NOT allowed in this run: never submit a form that creates or changes a record — stop at the final confirm and finish with \"blocked\" if the case needs it."))
    history: list[str] = []
    checks: dict[str, dict] = {}
    shots: list[str] = []
    verdict, summary = "blocked", "The runner stopped before the case finished."
    started = time.time()
    signed_in = {k: bool(v) for k, v in secrets.items()}
    learned: list[dict] = []                                # what worked this time, to replay next time
    drv.home()

    snaps: list[tuple[bytes, str]] = []                     # checkpoint screens from a replay, judged in one call

    def think(n: int, extra: str = "") -> tuple[dict, bytes] | None:
        jpeg, screen = drv.look()
        images = jpeg
        if snaps:
            images = [x[0] for x in snaps[-6:]] + [jpeg]
            extra += ("\n\nREPLAY: the learned path was replayed. The first " + str(len(images) - 1) + " images are the screens where checks"
                      " were made last time (in order); the last image is the screen now. Report every check they show, then finish if all are checked.\n"
                      + "\n".join(f"CHECKPOINT SCREEN {i + 1}:\n{x[1][:1500]}" for i, x in enumerate(snaps[-6:])))
            snaps.clear()
        prompt = (_case_text(c) + (f"\n\nBUSINESS RULES TO HOLD:\n" + "\n".join(f"- {r}" for r in rules) if rules else "")
                  + (f"\n\nREMEMBERED FROM EARLIER CASES: {json.dumps(run.memory)}" if run.memory else "")
                  + f"\n\nSIGN-IN VALUES AVAILABLE: {', '.join(k for k, v in signed_in.items() if v) or 'none — ask the tester if a sign-in is needed'}"
                  + "\n\nDONE SO FAR (with what you saw — trust it, do not re-check what you already saw):\n" + ("\n".join(history[-24:]) or "(nothing yet)")
                  + f"\n\nCHECKED: {json.dumps(list(checks.values()))}\n\nTHE SCREEN NOW (step {n} of at most {MAX_STEPS}):\n{screen}" + extra)
        with cf.ThreadPoolExecutor(1) as ex:
            fut = ex.submit(llm.see, system, prompt, images, 1600, None, ACT_TOOL)
            drv.idle(fut)
            try:
                a = _parse(fut.result())
            except Exception as exc:                        # noqa: BLE001
                run.event("error", f"Claude did not answer: {exc}")
                time.sleep(3)
                return None
        for ch in a.get("checks") or []:
            if ch.get("expected") and ch["expected"] not in checks:
                checks[ch["expected"]] = {"expected": ch["expected"], "ok": bool(ch.get("ok")), "evidence": ch.get("evidence", "")}
                run.event("check", ch["expected"], ok=bool(ch.get("ok")), evidence=ch.get("evidence", ""), shot=run.shot(jpeg))
        if isinstance(a.get("note"), dict) and a["note"]:
            run.memory.update({str(k): str(v) for k, v in a["note"].items()})
            run.event("note", ", ".join(f"{k} = {v}" for k, v in a["note"].items()))
        return a, jpeg

    def checkpoint() -> None:
        jpeg, screen = drv.look()                            # just remember it — Claude judges all of them at once after the replay
        snaps.append((jpeg, screen))
        run.event("step", "Checkpoint screen kept", thought="(learned path — checks are judged at the end)", action="checkpoint", replay=True, shot=run.shot(jpeg))

    replayed = _replay(run, drv, p, c, secrets, history, checkpoint)
    for n in range(1, MAX_STEPS + 1):
        if run.stop.is_set():
            verdict, summary = "blocked", "Stopped by the tester."
            break
        got = think(n)
        if not got:
            continue
        a, jpeg = got
        if a.get("checks"):
            learned.append({"checkpoint": True})
        kind = a.get("action")
        if a.get("_raw"):
            run.event("info", "The model's answer was unreadable — looking again", raw=a["_raw"])
            continue
        shot = run.shot(jpeg)
        shots.append(shot)
        desc = _describe(a)
        run.event("step", desc, thought=a.get("thought", ""), step=a.get("step"), action=kind, shot=shot, n_step=n)
        if kind == "done":
            verdict, summary = (a.get("verdict") or "blocked"), a.get("summary") or ""
            if verdict == "pass" and any(not x["ok"] for x in checks.values()):
                verdict = "fail"
            break
        if kind == "ask":
            ans = run.ask(a.get("question") or "The runner needs your help")
            history.append(f"{n}. asked the tester: {a.get('question')} → {'answered: ' + ans if ans else 'no answer'}")
            if ans:
                secrets["{{ANSWER}}"] = ans
                history[-1] = f"{n}. asked the tester: {a.get('question')} → they answered; type {{{{ANSWER}}}} to use it"
            continue
        chain = [a] + [x for x in (a.get("then") or []) if isinstance(x, dict) and x.get("action")][:4]
        for j, act in enumerate(chain):
            if j:
                run.event("step", _describe(act), thought="(same screen — no extra look)", action=act.get("action"), n_step=n, chained=True)
            desc = drv.describe(act)
            try:
                res = drv.act(act, secrets)
            except Exception as exc:                        # noqa: BLE001
                res = f"FAILED: {str(exc).splitlines()[0][:160]}"
            home_hop = act.get("action") == "goto" and str(act.get("path", "")).strip("/#") == ""
            if not res.startswith("FAILED") and act.get("action") not in ("wait", "ask", "restart") and not home_hop:
                learned.append({"act": {k: v for k, v in act.items() if k not in ("thought", "checks", "note", "then", "step")}, "desc": desc})
            seen = f" [saw: {a.get('thought', '')[:160]}]" if j == 0 and a.get("thought") else ""
            history.append(f"{n}{'abcde'[j] if len(chain) > 1 else ''}.{seen} {_describe(act)} → {res}")
            if res.startswith("FAILED"):
                break
    else:
        verdict, summary = "blocked", f"Did not finish within {MAX_STEPS} steps."
    while learned and learned[-1].get("checkpoint"):     # the closing checks are made after the replay anyway
        learned.pop()
    if verdict == "pass" and (learned or replayed):
        f = _recipe_path(p, c)
        if not (replayed and not learned):                  # a fully replayed pass keeps its recipe
            old = [x for x in json.loads(f.read_text())["actions"] if not x.get("checkpoint")][:replayed] if replayed and f.exists() else []
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"case": c["id"], "title": c["title"], "at": time.time(), "actions": old + learned}, ensure_ascii=False))
    final, _ = drv.look()
    return {"case": c["id"], "replayed": replayed, "title": c["title"], "product": p["id"], "verdict": verdict, "summary": summary,
            "checks": list(checks.values()), "steps": len(history), "shots": shots, "final": run.shot(final),
            "seconds": round(time.time() - started), "at": time.time()}


def _describe(a: dict) -> str:
    k = a.get("action")
    if k in ("click", "tap"):
        return f"{'Click' if k == 'click' else 'Tap'} " + (f"element {a['i']}" if a.get("i") is not None else f"at {a.get('x')},{a.get('y')}")
    if k == "type":
        return f"Type “{a.get('text', '')}”" + (f" into element {a['i']}" if a.get("i") is not None else "")
    if k == "select":
        return f"Choose “{a.get('text')}”"
    if k == "done":
        return f"Finish: {str(a.get('verdict', '')).upper()}"
    if k == "ask":
        return "Ask the tester"
    if k == "open_url":
        return f"Open {a.get('text')} in the phone's browser"
    return {"paste": "Paste", "app": "Back to the app", "swipe": f"Swipe {a.get('dir', 'up')}", "scroll": "Scroll", "back": "Back", "restart": "Restart the app",
            "wait": "Wait for the screen", "key": f"Press {a.get('key')}", "goto": f"Open {a.get('path')}"}.get(k, str(k))


# ── a whole run ──────────────────────────────────────────────────────────────────────
def start(title: str, items: list[dict], allow_mutating: bool, rules: list[str] | None = None, scope: str | None = None,
          on_result=None, owner: str | None = None) -> Run:
    """items: [{"product": pid, "case": {...}}] — run in the story's product order (app → portal → Admin Console)."""
    if any(r.state in ("running", "waiting", "queued") for r in RUNS.values()):
        raise ValueError("a live run is already going — stop it first")
    items = sorted(items, key=lambda x: ORDER.index(x["product"]) if x["product"] in ORDER else 9)
    run = Run(title, items, allow_mutating, scope)
    RUNS[run.id] = run

    # each web product is its own lane; each Android product goes to a phone (its own when there are enough phones,
    # so the Customer and Biz apps run at the same time), phones lent by the tester's own laptop first
    lanes: dict[str, list[dict]] = {}
    phone_of: dict[str, str | None] = {}
    taken: set[str] = set()
    for it in items:
        p = sources.product(it["product"])
        if p.get("kind") == "android":
            if p["id"] not in phone_of:
                phone_of[p["id"]] = devices.pick(p["id"], owner, taken)
                taken.add(phone_of[p["id"]] or "")
            dev = phone_of[p["id"]]
            lid = next((l for l, d in run.lanes.items() if d.get("device") == dev), None) if dev else None
            if not lid:
                lid = f"phone{sum(1 for l in run.lanes if l.startswith('phone')) + 1}"
                d = devices.device(dev) if dev else None
                run.lanes[lid] = {"id": lid, "name": f"{d['model']} · {d['host']}" if d else "Phone (none connected)", "device": dev, "kind": "android"}
        else:
            lid = p["id"]
            run.lanes.setdefault(lid, {"id": lid, "name": p["name"], "kind": "web"})
        lanes.setdefault(lid, []).append(it)
    for lid, its in lanes.items():
        run.lanes[lid].update(product=its[0]["product"], current=None, frame=None, state="queued", done=0, total=len(its))
    lock = threading.Lock()

    def finish(r: dict) -> None:
        with lock:
            run.results.append(r)
            run.lane["done"] += 1
        run.event("result", r["summary"], verdict=r["verdict"], shot=r.get("final"))
        if on_result:
            try:
                on_result(r)
            except Exception:                               # noqa: BLE001
                pass
        run.save()

    def lane_work(lid: str) -> None:
        run._tl.lane = lane = run.lanes[lid]
        lane["state"] = "running"
        drv, drv_pid = None, None
        try:
            for it in lanes[lid]:
                if run.stop.is_set():
                    break
                p, c = sources.product(it["product"]), it["case"]
                lane.update(product=p["id"], current={"id": c["id"], "title": c["title"], "product": p["id"], "product_name": p["name"]}, since=time.time())
                if c.get("mutating") and not run.allow_mutating:
                    finish({"case": c["id"], "title": c["title"], "product": p["id"], "verdict": "skipped",
                            "summary": "Changes data — this run was started without allowing that.", "checks": [], "shots": [], "at": time.time()})
                    continue
                if drv_pid != p["id"]:
                    if drv:
                        drv.close()
                    drv = None
                    run.event("product", f"Opening {p['name']}", kind_of=p.get("kind"))
                    try:
                        drv = (AppDriver if p.get("kind") == "android" else WebDriver)(run, p)
                        drv_pid = p["id"]
                    except Exception as exc:                # noqa: BLE001
                        drv_pid = None
                        finish({"case": c["id"], "title": c["title"], "product": p["id"], "verdict": "blocked",
                                "summary": f"Could not open {p['name']}: {exc}", "checks": [], "shots": [], "at": time.time()})
                        continue
                run.event("case", c["title"], step_count=len(c.get("steps") or []))
                try:
                    r = run_case(run, drv, p, c, rules or [])
                except Exception as exc:                    # noqa: BLE001
                    r = {"case": c["id"], "title": c["title"], "product": p["id"], "verdict": "blocked",
                         "summary": f"The runner hit an error: {str(exc)[:200]}", "checks": [], "shots": [], "at": time.time()}
                finish(r)
        finally:
            if drv:
                drv.close()
            lane.update(current=None, state="done")

    def work():
        run.state = "running"
        threads = [threading.Thread(target=lane_work, args=(lid,), daemon=True) for lid in lanes]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        run.state = "stopped" if run.stop.is_set() else "done"
        run.finished = time.time()
        run.event("end", f"{run.view()['summary']['pass']} of {len(items)} passed in {run.finished - run.started:.0f} s")
        run.save()
    threading.Thread(target=work, daemon=True).start()
    return run


def get(rid: str) -> Run | None:
    return RUNS.get(rid)


def latest() -> Run | None:
    return max(RUNS.values(), key=lambda r: r.started) if RUNS else None


def past() -> list[dict]:
    out = []
    for f in sorted(DATA.glob("*/run.json"), key=lambda x: -x.stat().st_mtime)[:30]:
        try:
            d = json.loads(f.read_text())
            out.append({k: d.get(k) for k in ("id", "title", "state", "started", "finished", "summary", "scope")})
        except (ValueError, OSError):
            continue
    return out


def load(rid: str) -> dict | None:
    r = RUNS.get(rid)
    if r:
        return r.view()
    f = DATA / rid / "run.json"
    return json.loads(f.read_text()) if f.exists() else None
