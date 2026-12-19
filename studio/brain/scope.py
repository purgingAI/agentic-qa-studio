"""Release Scope: paste what a release delivers (scope list, BRD, Figma, Jira links, business rules) and get a
test plan across every product it touches — then run it live.

  parse()     deterministic: Jira keys, the Confluence BRD page, Figma frames, the numbered scope items, the rules
  analyse()   background job, in stages the page shows as they happen:
                1 read the Jira tickets          (Jira REST, when connected)
                2 read the BRD                   (Confluence REST, same login)
                3 map scope → products           (Claude: which product each item lives in + the words to look for)
                4 check the code of each product (the product graphs: screens, API endpoints, tests that match)
                  → a readiness matrix: built (screens + APIs) / API only / not found
                5 write test cases per product   (Claude, in parallel, grounded on that product's real screens and
                                                  endpoints, the BRD, the tickets and every business rule)
  run()       the accepted cases → agent.start() (app → portal → Admin Console), results come back onto the scope
Stored in data/brain/scopes/<id>.json.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import re
import threading
import time
import uuid
from pathlib import Path

from . import agent, graph, jira, llm, sources, testgen

DATA = graph.DATA / "scopes"
PRODUCTS = ["biz_app", "customer_app", "merchant_portal", "admin_console"]
_jobs: dict[str, dict] = {}
_lock = threading.Lock()

FIGMA = re.compile(r"https?://(?:www\.)?figma\.com/(?:design|file|proto)/([A-Za-z0-9]+)/([^?\s]*)(?:\?[^\s]*?node-id=([0-9A-Za-z%:-]+))?[^\s]*")
CONF = re.compile(r"https?://[^\s]*atlassian\.net/wiki/[^\s]*?/pages/(?:edit-v2/|viewpage\.action\?pageId=)?(\d{5,})[^\s]*")
ITEM = re.compile(r"^\s*(\d{1,2})[.)]\s+(.+)$")
URL = re.compile(r"https?://\S+")


def _path(sid: str) -> Path:
    return DATA / f"{sid}.json"


def load(sid: str) -> dict | None:
    f = _path(sid)
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def save(s: dict) -> dict:
    with _lock:
        DATA.mkdir(parents=True, exist_ok=True)
        s["saved_at"] = time.time()
        _path(s["id"]).write_text(json.dumps(s, ensure_ascii=False, indent=1, default=list), encoding="utf-8")
    return s


def listing() -> list[dict]:
    out = []
    for f in sorted(DATA.glob("*.json"), key=lambda x: -x.stat().st_mtime) if DATA.exists() else []:
        s = json.loads(f.read_text(encoding="utf-8"))
        out.append({"id": s["id"], "title": s["title"], "items": len(s["parsed"]["items"]), "tickets": len(s["parsed"]["jira"]),
                    "cases": len(s.get("cases") or []), "state": s["analysis"]["state"], "saved_at": s.get("saved_at"),
                    "last_run": (s.get("runs") or [{}])[-1].get("summary")})
    return out


# ── 1. parse ─────────────────────────────────────────────────────────────────────────
def parse(text: str) -> dict:
    items, rules, figma, brd, others = [], [], [], [], []
    for m in FIGMA.finditer(text):
        name = re.sub(r"[-_]+", " ", m.group(2).split("/")[0]).strip() or "Figma"
        figma.append({"url": m.group(0), "file": m.group(1), "name": name, "node": (m.group(3) or "").replace("%3A", ":").replace("-", ":")})
    for m in CONF.finditer(text):
        brd.append({"url": m.group(0), "page": m.group(1)})
    keys = jira.keys_in(text)
    seen_items: set[str] = set()
    label = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        # a label line ("Payment links- App journeys  https://figma…") names the link that follows it
        if URL.search(line):
            label = URL.sub("", line).strip(" -:–")
            u = URL.search(line).group(0)
            if "figma.com" in u:
                for f in figma:
                    if f["url"] == u and label:
                        f["label"] = label
            elif "/wiki/" in u:
                for b in brd:
                    if b["url"] == u and label:
                        b["label"] = label
            elif "/browse/" not in u:
                others.append(u)
            continue
        m = ITEM.match(line)
        if m and not rules:
            t = m.group(2).strip()
            if t.lower() not in seen_items:
                seen_items.add(t.lower())
                items.append({"n": len(items) + 1, "text": t})
            continue
        if re.match(r"^(total scope|scope|jira links?|brd|figma|links?)\s*[-:–]*\s*$", low):
            continue
        if items:                                           # free sentences after the scope list are the rules
            if rules and not re.search(r"[.!?'\")]$", rules[-1]) and line[:1].islower():
                rules[-1] += " " + line                     # a sentence wrapped onto the next line
            else:
                rules.append(line)
    return {"items": items, "rules": rules, "jira": keys, "brd": brd, "figma": figma, "links": others}


def create(title: str, text: str) -> dict:
    p = parse(text)
    if not (p["items"] or p["jira"]):
        raise ValueError("no scope found — paste the numbered scope list and/or Jira links")
    sid = time.strftime("%Y%m%d-") + uuid.uuid4().hex[:6]
    title = title.strip() or _title_guess(p)
    s = {"id": sid, "title": title, "text": text[:30000], "parsed": p, "created_at": time.time(),
         "analysis": {"state": "new", "stages": []}, "tickets": {}, "brd": None, "plan": None, "readiness": {}, "cases": [], "runs": []}
    return save(s)


def _title_guess(p: dict) -> str:
    words = " ".join(i["text"] for i in p["items"][:3]).lower()
    for k in ("payment link", "refund", "payout", "incentive", "settlement", "velocity"):
        if k in words:
            return k.title() + "s release"
    return "Release scope"


# ── 2. analyse ───────────────────────────────────────────────────────────────────────
STAGES = [("tickets", "Reading the Jira tickets"), ("brd", "Reading the BRD"), ("plan", "Mapping the scope to products"),
          ("code", "Checking the code of every product"), ("cases", "Writing test cases per product")]


def status(sid: str) -> dict:
    return _jobs.get(sid) or (load(sid) or {}).get("analysis") or {"state": "missing"}


def analyse(sid: str, products: list[str] | None = None) -> dict:
    j = _jobs.get(sid)
    if j and j.get("state") == "running":
        return j
    job = {"state": "running", "started": time.time(), "stages": [{"id": k, "label": l, "state": "waiting", "detail": ""} for k, l in STAGES]}
    _jobs[sid] = job
    threading.Thread(target=_analyse, args=(sid, job, products), daemon=True).start()
    return job


def _stage(job: dict, sid: str, state: str, detail: str = "") -> None:
    st = next(x for x in job["stages"] if x["id"] == sid)
    st.update(state=state, detail=detail, at=time.time())


def _analyse(sid: str, job: dict, only: list[str] | None) -> None:
    s = load(sid)
    p = s["parsed"]
    try:
        # 1 tickets
        _stage(job, "tickets", "running", f"{len(p['jira'])} tickets")
        if p["jira"] and jira.configured():
            got = {}
            with cf.ThreadPoolExecutor(6) as ex:
                for k, t in zip(p["jira"], ex.map(_safe_ticket, p["jira"])):
                    got[k] = t
            s["tickets"] = got
            ok = sum(1 for t in got.values() if not t.get("error"))
            _stage(job, "tickets", "done", f"{ok} of {len(got)} read from Jira")
        else:
            s["tickets"] = {k: {"key": k, "summary": "", "error": "Jira not connected"} for k in p["jira"]}
            _stage(job, "tickets", "skipped", "Jira is not connected — the scope text is used instead" if p["jira"] else "no tickets in the scope")
        # 2 BRD
        _stage(job, "brd", "running")
        if p["brd"] and jira.configured():
            try:
                s["brd"] = jira.confluence(p["brd"][0]["page"])
                _stage(job, "brd", "done", f"“{s['brd']['title']}” — {len(s['brd']['text']):,} characters")
            except RuntimeError as exc:
                s["brd"] = {"error": str(exc)}
                _stage(job, "brd", "skipped", f"could not read it: {exc}")
        else:
            _stage(job, "brd", "skipped", "no BRD link" if not p["brd"] else "Jira/Confluence is not connected")
        save(s)
        # 3 plan
        _stage(job, "plan", "running", "Claude is reading the scope")
        s["plan"] = _plan(s)
        _stage(job, "plan", "done", f"{len(s['plan']['items'])} scope items across {len({x for i in s['plan']['items'] for x in i['products']})} products")
        save(s)
        # 4 code readiness
        _stage(job, "code", "running")
        s["readiness"] = _readiness(s)
        built = sum(1 for r in s["readiness"].values() for c in r["items"].values() if c["state"] == "built")
        _stage(job, "code", "done", f"{built} item × product pairs have screens and APIs in the code")
        save(s)
        # 5 cases
        targets = [x for x in PRODUCTS if (not only or x in only) and any(x in i["products"] for i in s["plan"]["items"])]
        _stage(job, "cases", "running", "writing for " + ", ".join(sources.product(x)["name"] for x in targets))
        keep = [c for c in s["cases"] if c.get("source") != "generated" or (only and c["product"] not in only)]
        done_counts = {}
        with cf.ThreadPoolExecutor(4) as ex:
            futs = {ex.submit(_cases_for, s, pid): pid for pid in targets}
            for fut in cf.as_completed(futs):
                pid = futs[fut]
                try:
                    cs = fut.result()
                except Exception as exc:                    # noqa: BLE001
                    cs = []
                    job.setdefault("errors", []).append(f"{pid}: {exc}")
                done_counts[pid] = len(cs)
                keep += cs
                _stage(job, "cases", "running", " · ".join(f"{sources.product(k)['name']} {v}" for k, v in done_counts.items()))
        s["cases"] = keep
        _stage(job, "cases", "done", f"{sum(done_counts.values())} test cases — " + ", ".join(f"{sources.product(k)['name']} {v}" for k, v in done_counts.items()))
        job["state"] = "done"
    except Exception as exc:                                # noqa: BLE001
        job["state"] = "error"
        job["error"] = str(exc)[:400]
        for st in job["stages"]:
            if st["state"] == "running":
                st.update(state="error", detail=str(exc)[:300])
    job["finished"] = time.time()
    s["analysis"] = job
    save(s)


def _safe_ticket(k: str) -> dict:
    try:
        return jira.fetch(k)
    except RuntimeError as exc:
        return {"key": k, "summary": "", "error": str(exc)}


PLAN = """You plan QA for a OpenWallet release. Products:
- biz_app: "OpenWallet Biz" merchant mobile app (merchants create/share/manage payment links, see their payments)
- customer_app: the OpenWallet wallet app customers use (they open and pay a payment link, checkout by payment method)
- merchant_portal: the merchant's web portal (transactions module, reports, payment links module)
- admin_console: OpenWallet's back-office web portal for ops / risk / support (payment links module for ops, merchant dashboard for support, velocity limits, transaction reports)
Given the release scope, tickets and BRD excerpt, return JSON only:
{"items":[{"n": <scope item number>, "text": "<the item>", "products": ["<product id>", …], "keywords": ["<2-5 words to search the code for, e.g. payment-link, velocity>"],
  "code_terms": ["<1-3 DISTINCTIVE terms that would appear in file, class or API names for this feature — e.g. payment-link, velocity; never generic words like create, list, report, transaction, portal, status>"],
  "focus": "<what must be proven for this item, one sentence>"}],
 "rules":[{"text": "<a business rule from the scope or BRD, restated precisely>", "products": ["…"], "how_to_test": "<one sentence>"}],
 "risks": ["<up to 5 things most likely to break>"]}
Every scope item appears once. A Jira ticket's work belongs to the item it delivers."""


def _context_text(s: dict, brd_chars: int = 9000) -> str:
    p = s["parsed"]
    parts = ["SCOPE:\n" + "\n".join(f"{i['n']}. {i['text']}" for i in p["items"])]
    if p["rules"]:
        parts.append("BUSINESS RULES GIVEN WITH THE SCOPE:\n" + "\n".join(f"- {r}" for r in p["rules"]))
    tk = [t for t in (s.get("tickets") or {}).values() if t.get("summary")]
    if tk:
        parts.append("JIRA TICKETS:\n" + "\n".join(f"- {t['key']} [{t.get('status') or '?'}]: {t['summary']} — {(t.get('description') or '')[:700]}" for t in tk))
    elif p["jira"]:
        parts.append("JIRA TICKETS (not readable — keys only): " + ", ".join(p["jira"]))
    if s.get("brd") and s["brd"].get("text"):
        parts.append(f"BRD “{s['brd']['title']}” (excerpt):\n" + s["brd"]["text"][:brd_chars])
    if p["figma"]:
        parts.append("DESIGNS (Figma): " + "; ".join(f"{f.get('label') or f['name']}" for f in p["figma"]))
    return "\n\n".join(parts)


def _plan(s: dict) -> dict:
    raw = llm.complete(PLAN, _context_text(s), max_tokens=4000)
    try:
        d = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    except ValueError:
        raise RuntimeError("the plan came back incomplete — analyse again")
    for i in d.get("items") or []:
        i["products"] = [x for x in i.get("products") or [] if x in PRODUCTS]
    return d


GENERIC = {"create", "list", "view", "share", "manage", "cancel", "status", "report", "reports", "export", "filter", "portal",
           "transaction", "transactions", "role", "roles", "ops", "admin_console", "detail", "details", "update", "limit", "limits",
           "user", "users", "merchant", "dashboard", "support", "app", "mobile", "desktop", "flow", "flows", "module", "check"}


def _readiness(s: dict) -> dict:
    """For every product and scope item: does the product's code have screens / APIs for it?"""
    out = {}
    for pid in PRODUCTS:
        g = graph.build(pid)
        p = sources.product(pid)
        texts = (g["fe"].get("texts") or [])
        res = {"name": p["name"], "kind": p.get("kind"), "fe_kind": g.get("fe_kind"), "branch": g["ref"], "items": {}}
        for it in s["plan"]["items"]:
            if pid not in it["products"]:
                continue
            terms = it.get("code_terms") or it.get("keywords") or []
            kws = [k.lower().replace(" ", "-") for k in terms] + [k.lower().replace("-", " ") for k in terms]
            kws = [k for k in dict.fromkeys(kws) if len(k) > 3 and k not in GENERIC]
            hit = lambda x: any(k in x.lower() or k.replace("-", "") in x.lower().replace("-", "").replace(" ", "") for k in kws)  # noqa: E731
            eps = [f"{e['method']} {e['path']}" for e in g["be"]["endpoints"] if hit(e["path"]) or hit(e.get("controller") or "")]
            screens = [c["name"] for c in g["fe"]["components"] if hit(c["name"]) or hit(c["file"])]
            app_text = [t for t in texts if hit(t)][:8]
            tests = [t["id"] for t in g["tests"] if hit(t["name"]) or hit(t["module"])]
            fe_seen = bool(screens or app_text)
            state = "built" if fe_seen and eps else "api-only" if eps else "screens-only" if fe_seen else "not-found"
            if g.get("fe_kind") == "apk" and not g["fe"].get("apk"):
                state = "api-only" if eps else "not-found"
                note = "install the Biz APK in Devices so the model can read its screens"
            else:
                note = ""
            res["items"][str(it["n"])] = {"state": state, "endpoints": eps[:12], "screens": screens[:10], "app_text": app_text,
                                          "tests": tests[:10], "note": note}
        out[pid] = res
    return out


CASES = """You are a senior QA engineer at OpenWallet writing the test cases ONE product needs for a release.
Product: {name} ({surface}). You get the release scope (only the items for this product matter), the business rules,
tickets, a BRD excerpt, and the product's REAL map: screens with their texts/buttons/fields, API endpoints with request
rules. Each case will be executed LIVE by an automated runner that looks at the screen and acts like a tester, so steps
must be concrete and observable: name the menu / button / field as it appears, state exactly what to check.

Cover, for this product's items: the main journey (positive) first, then every business rule that applies here as its own
case (e.g. allowed values, who may do what, statuses that must NOT exist, who pays the fee, limits), then negatives.
Return JSON only: {{"cases":[{{
 "title": "short, starts with a verb", "item": <scope item number>, "rule": "<the business rule it proves, or empty>",
 "kind": "positive"|"negative"|"boundary"|"role"|"regression"|"e2e", "priority": "P1"|"P2"|"P3",
 "module": "<module from the map, or the feature name>", "preconditions": ["…"], "steps": ["…"], "expected": ["…"],
 "data": "", "run": "live"|"manual", "mutating": true|false,
 "cites": ["screen:<name>" | "endpoint:<METHOD /path>" | "dto:<Type>"], "notes": ""}}]}}
Between {lo} and {hi} cases, most important first. "run": "manual" only when a step needs something a runner cannot do
(scan a physical card, receive an SMS on a real phone). Mark "mutating" true when the case creates/changes a record.
Never invent a screen or endpoint: if the map does not show it, still write the case and put "NOT IN MAP: <what>" in notes.{extra}"""


def _map_text(pid: str, s: dict, budget: int = 14000) -> str:
    g = graph.build(pid)
    r = (s.get("readiness") or {}).get(pid, {"items": {}})
    words = {k.lower() for i in s["plan"]["items"] if pid in i["products"] for k in i.get("keywords") or []}
    eps = {e for c in r["items"].values() for e in c["endpoints"]}
    scr = {x for c in r["items"].values() for x in c["screens"]}
    out = [f"MAP OF {g['name']} (branch {g['ref']}):"]
    for it_n, c in r["items"].items():
        out.append(f"  scope item {it_n}: {c['state']}" + (f" — {c['note']}" if c.get("note") else ""))
    comps = [c for c in g["fe"]["components"] if c["name"] in scr][:14]
    if not comps:                                          # nothing named after the feature: show the product's main screens
        comps = sorted(g["fe"]["components"], key=lambda c: -len(c["actions"]))[:8]
    for c in comps:
        out.append(f"  screen:{c['name']} [{c['module']}] texts={[a['text'] for a in c['actions']][:18]} fields={c['forms'][:12]} columns={[x['header'] for x in c['grid']][:12]}")
    if g["fe"].get("texts"):
        rel = [t for t in g["fe"]["texts"] if any(w in t.lower() for w in words)][:40]
        out.append(f"  texts found in the installed APK: {rel or g['fe']['texts'][:30]}")
    for e in g["be"]["endpoints"]:
        k = f"{e['method']} {e['path']}"
        if k in eps:
            out.append(f"  endpoint:{k} ({e['controller']}.{e['java']}{', body ' + e['body'] if e.get('body') else ''})")
            dto = g["be"]["dtos"].get(e.get("body") or "")
            for f in (dto or {}).get("fields", []):
                if f["rules"]:
                    out.append(f"    dto:{e['body']}.{f['name']} {f['rules']} {('“' + f['messages'][0] + '”') if f['messages'] else ''}")
    errs = [e for e in g["be"]["errors"] if any(w.replace(" ", "") in e["file"].lower().replace("-", "") for w in words)][:15]
    if errs:
        out.append("  error messages: " + " | ".join(f"“{e['message']}”" for e in errs))
    if p := sources.product(pid):
        login = "sign in with {{USER}} / {{PASSWORD}}" if p.get("kind") == "web" else "the app opens on its onboarding/sign-in screen; mobile {{MOBILE}}, PIN {{MPIN}}"
        out.append(f"  how the runner starts: {p['env'].get('web') or 'the installed app on the Android emulator'} — {login}")
    return "\n".join(out)[:budget]


def _cases_for(s: dict, pid: str) -> list[dict]:
    p = sources.product(pid)
    mine = [i for i in s["plan"]["items"] if pid in i["products"]]
    rules = [r for r in s["plan"].get("rules") or [] if pid in (r.get("products") or PRODUCTS)]
    surface = "Android app, run on the emulator" if p.get("kind") == "android" else "web portal in Chrome"
    extra = ""
    if pid == "biz_app" and not (graph.build(pid)["fe"].get("apk")):
        extra = "\nThe Biz app's screens are not in the map yet (no APK installed); describe screens in the scope's own words."
    system = CASES.format(name=p["name"], surface=surface, lo=max(5, 2 * len(mine)), hi=min(14, 3 * len(mine) + 4), extra=extra)
    prompt = (_context_text(s, 6000) + "\n\nITEMS FOR THIS PRODUCT:\n" + "\n".join(f"{i['n']}. {i['text']} — prove: {i.get('focus', '')}" for i in mine)
              + ("\n\nRULES THAT APPLY HERE:\n" + "\n".join(f"- {r['text']} (test: {r.get('how_to_test', '')})" for r in rules) if rules else "")
              + "\n\n" + _map_text(pid, s))
    raw = llm.complete(system, prompt, max_tokens=12000)
    try:
        data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    except ValueError:
        raise RuntimeError("the answer was incomplete")
    short = {"biz_app": "BIZ", "customer_app": "CUS", "merchant_portal": "MP", "admin_console": "ADM"}[pid]
    cases = []
    for n, c in enumerate(data.get("cases") or [], 1):
        c.update(id=f"{short}-{n:02d}", product=pid, source="generated", status="accepted", created_at=time.time())
        cases.append(c)
    for c in testgen.verify(pid, cases):
        gap = re.search(r"NOT IN MAP:\s*(.+?)(?:\.\s|$)", c.get("notes") or "")
        c["gap"] = gap.group(1)[:160] if gap else ""
        c["verified"] = bool(c.get("cites_checked")) and all(x["ok"] is not False for x in c["cites_checked"])
    return cases


# ── edits, uploads, runs ─────────────────────────────────────────────────────────────
def update_case(sid: str, cid: str, changes: dict) -> dict:
    s = load(sid)
    c = next(x for x in s["cases"] if x["id"] == cid)
    for k in ("status", "title", "steps", "expected", "priority", "run", "mutating"):
        if k in changes:
            c[k] = changes[k]
    return save(s)


def add_cases(sid: str, pid: str, cases: list[dict]) -> dict:
    s = load(sid)
    short = {"biz_app": "BIZ", "customer_app": "CUS", "merchant_portal": "MP", "admin_console": "ADM"}[pid]
    n = sum(1 for c in s["cases"] if c["product"] == pid)
    for c in cases:
        n += 1
        c.update(id=f"{short}-U{n:02d}", product=pid, source="uploaded", status="accepted", run=c.get("run") or "live")
        s["cases"].append(c)
    return save(s)


def run(sid: str, case_ids: list[str], allow_mutating: bool, owner: str | None = None) -> dict:
    s = load(sid)
    picked = [c for c in s["cases"] if c["id"] in set(case_ids)]
    if not picked:
        raise ValueError("tick the test cases to run")
    rules = [r["text"] for r in (s.get("plan") or {}).get("rules") or []] or s["parsed"]["rules"]
    entry = {"run": None, "at": time.time(), "cases": [c["id"] for c in picked], "results": {}, "summary": None}

    def on_result(r: dict) -> None:
        cur = load(sid)
        e = next(x for x in cur["runs"] if x["run"] == entry["run"])
        e["results"][r["case"]] = {k: r.get(k) for k in ("verdict", "summary", "checks", "final", "seconds")}
        vs = [x["verdict"] for x in e["results"].values()]
        e["summary"] = {"total": len(e["cases"]), "pass": vs.count("pass"), "fail": vs.count("fail"), "blocked": vs.count("blocked"), "skipped": vs.count("skipped")}
        save(cur)

    r = agent.start(s["title"], [{"product": c["product"], "case": c} for c in picked], allow_mutating, rules, sid, on_result, owner=owner)
    entry["run"] = r.id
    s["runs"].append(entry)
    save(s)
    return {"run": r.id}
