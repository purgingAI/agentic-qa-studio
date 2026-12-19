"""A Jira ticket, tied to the code that delivered it and to the model's map of the product.

Code: every commit on any branch of the FE and BE repos whose message or branch mentions the key
(`git log --all --grep`), plus the dev feature whose branch carries it → files, modules, screens, endpoints.
When no commit mentions it (not built yet, or committed without the key), the ticket text is matched to
modules by name and by the screens/endpoints words it uses — and the card says the code link is a guess.

Stored per product in data/brain/<pid>/tickets/<KEY>.json together with its test cases and runs.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import graph, index_fe, jira, sources, whatsnew

DATA = graph.DATA


def _path(pid: str, key: str) -> Path:
    return DATA / pid / "tickets" / f"{key}.json"


def load(pid: str, key: str) -> dict | None:
    p = _path(pid, key)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def save(pid: str, t: dict) -> dict:
    p = _path(pid, t["key"])
    p.parent.mkdir(parents=True, exist_ok=True)
    t["saved_at"] = time.time()
    p.write_text(json.dumps(t, ensure_ascii=False, default=list), encoding="utf-8")
    return t


def listing(pid: str) -> list[dict]:
    out = []
    for f in sorted((DATA / pid / "tickets").glob("*.json"), key=lambda x: -x.stat().st_mtime):
        t = json.loads(f.read_text(encoding="utf-8"))
        runs = t.get("runs") or []
        out.append({"key": t["key"], "summary": t["ticket"]["summary"], "source": t["ticket"]["source"], "status": t["ticket"].get("status"),
                    "modules": t["code"]["modules"], "cases": len(t.get("cases") or []), "runs": len(runs),
                    "last": runs[-1]["summary"] if runs else None, "saved_at": t.get("saved_at")})
    return out


def _code(pid: str, key: str) -> dict:
    p = sources.product(pid)
    g = graph.build(pid)
    ep_by_file = {}
    for e in g["be"]["endpoints"]:
        ep_by_file.setdefault(e["file"], []).append(e)
    commits, files = [], {}
    sides = ((("fe", p["fe"], [p["fe"]["root"]]),) if sources.has_fe_repo(p) else ()) + (("be", p["be"], p["be"]["modules"]),)
    for side, spec, paths in sides:
        repo = sources.repo_path(spec)
        try:
            log = sources._git(repo, "log", "--all", "-i", f"--grep={key}", "--format=%H%x1f%an%x1f%at%x1f%s", "--", *paths, timeout=60)
        except RuntimeError:
            log = ""
        for line in log.splitlines():
            sha, author, at, subj = (line.split("\x1f") + ["", "", "", ""])[:4]
            if not sha:
                continue
            commits.append({"side": side, "sha": sha[:10], "author": author, "at": int(at or 0), "subject": subj})
            # a merge brings in its branch: what it changed is the merge against its first parent — but only a merge
            # of the ticket's branch INTO a shared branch; "Merge branch 'env/dev' into feature/X" drags all of dev in
            if subj.startswith("Merge"):
                m = re.search(r"Merge (?:remote-tracking )?branch '([^']+)' into '?([^'\s]+)", subj)
                if not m or key.lower() not in m.group(1).lower() or not re.match(r"(origin/)?(env/|main|master|release)", m.group(2)):
                    continue
                rng = f"{sha}^1..{sha}"
            else:
                rng = f"{sha}^..{sha}"
            try:
                changed = sources.changed(repo, rng, paths)
            except RuntimeError:
                changed = []
            for st, path, add, rem in changed:
                e = files.setdefault(path, {"path": path, "side": side, "add": 0, "rem": 0})
                e["add"] += add
                e["rem"] += rem
    feat = None
    try:
        wn = whatsnew.build(pid, 30)
        feat = next((f for f in wn["features"] if f.get("jira") == key or key.lower() in f["branch"].lower()), None)
    except Exception:                                       # noqa: BLE001
        pass
    if feat:
        for x in feat["fe_files"] + feat["be_files"]:
            files.setdefault(x["path"], {"path": x["path"], "side": x["side"], "add": x["add"], "rem": x["rem"]})
    pf = graph.portal_files(g)
    other = {k for k, x in files.items() if x["side"] == "be" and not graph.is_portal_be(g, k, pf)}
    files = {k: x for k, x in files.items() if k not in other}       # another product's code (UBL, HBL…)
    mods, screens, endpoints = set(), set(), set()
    for x in files.values():
        if x["side"] == "fe":
            mods.add(sources.fe_module(p, x["path"]))
            if ".component." in x["path"]:
                screens.add(x["path"].rsplit("/", 1)[-1].split(".component")[0])
        for e in ep_by_file.get(x["path"], []):
            endpoints.add(f"{e['method']} {e['path']}")
            mods.add(e["tester_module"])
    mods.discard("Shared")
    return {"commits": sorted(commits, key=lambda c: c["at"])[-80:], "files": sorted(files.values(), key=lambda x: -(x["add"] + x["rem"]))[:120],
            "other_product_files": len(other), "fe_files": sum(1 for x in files.values() if x["side"] == "fe"),
            "be_files": sum(1 for x in files.values() if x["side"] == "be"),
            "modules": sorted(mods), "screens": sorted(screens), "endpoints": sorted(endpoints),
            "feature": feat["key"] if feat else None, "recent_on_dev": bool(feat), "linked": bool(commits or feat)}


def _guess_modules(pid: str, text: str) -> list[str]:
    """No commit mentions the ticket: match its words to module names, screens and endpoint paths."""
    g = graph.build(pid)
    low = (text or "").lower()
    score = {}
    for m in g["modules"]:
        words = {m["name"].lower()} | {c.replace("-", " ") for c in m["components"]} | {e.split()[-1].split("/")[2].replace("-", " ") for e in m["endpoints"] if len(e.split()[-1].split("/")) > 2}
        s = sum(low.count(w) for w in words if len(w) > 3)
        if s:
            score[m["name"]] = s
    return [k for k, _ in sorted(score.items(), key=lambda x: -x[1])[:4]]


APP = re.compile(r"\bbiz ?app\b|openwallet biz|mobile app|mobile application|\bandroid\b|\bios\b|play ?store|app ?store|\bapk\b|cashier app|merchant app|biz application", re.I)
PORTAL = re.compile(r"\bportal\b|\bweb\b|\bbrowser\b|merchant-portal", re.I)


def platform(tk: dict, code: dict) -> dict:
    """Which product a ticket is really about. The Merchant Portal model can still read the services behind a
    Biz app ticket (the app's APIs live in the same back end), but its screens are in the app, not the portal."""
    text = " ".join([tk.get("summary") or "", tk.get("description") or "", " ".join(tk.get("components") or []), " ".join(tk.get("labels") or [])])
    app_hits = sorted({m.group(0).lower() for m in APP.finditer(text)})
    app_code = any("CashierApp" in f["path"] or "/cashiers/" in f["path"].lower() for f in code.get("files", []))
    portal_hits = len(PORTAL.findall(text))
    if (app_hits or app_code) and (portal_hits == 0 or code.get("fe_files", 0) == 0) and not (portal_hits > len(app_hits) * 2):
        why = ("it mentions " + ", ".join(f"“{h}”" for h in app_hits[:3])) if app_hits else "its code is the Biz app's own API"
        return {"id": "merchant_app", "name": "OpenWallet Biz app", "why": why}
    return {"id": "merchant_portal", "name": "Merchant Portal", "why": ""}


def open_ticket(pid: str, link_or_key: str, pasted: str = "") -> dict:
    keys = jira.keys_in(link_or_key)
    if not keys:
        raise ValueError("no Jira key in that — paste a ticket link like https://your-org.atlassian.net/browse/QA-195")
    key = keys[0]
    old = load(pid, key) or {}
    if jira.configured():
        tk = jira.fetch(key)
    elif pasted.strip():
        tk = jira.from_paste(key, pasted)
    elif old.get("ticket"):
        tk = old["ticket"]
    else:
        raise ValueError("Jira API access is not set up (JIRA_URL / JIRA_EMAIL / JIRA_API_TOKEN in .env) — paste the ticket's text too")
    code = _code(pid, key)
    if not code["modules"]:
        code["modules"] = _guess_modules(pid, tk["summary"] + "\n" + tk["description"])
        code["modules_guessed"] = True
    t = {"key": key, "product": pid, "ticket": tk, "code": code, "platform": platform(tk, code), "cases": old.get("cases", []), "runs": old.get("runs", []), "opened_at": old.get("opened_at") or time.time()}
    return save(pid, t)


# ── the ticket's test cases and runs ─────────────────────────────────────────────────────
def add_cases(pid: str, key: str, cases: list[dict]) -> dict:
    t = load(pid, key)
    if not t:
        raise KeyError(key)
    have = {c["id"] for c in t["cases"]}
    for c in cases:
        while c["id"] in have:
            c["id"] += "b"
        have.add(c["id"])
        t["cases"].append(c)
    return save(pid, t)


def update_case(pid: str, key: str, cid: str, changes: dict) -> dict:
    t = load(pid, key)
    c = next((c for c in t["cases"] if c["id"] == cid), None)
    if not c:
        raise KeyError(cid)
    for k in ("title", "steps", "expected", "data", "preconditions", "priority", "status", "notes", "mutating", "saved"):
        if k in changes:
            c[k] = changes[k]
    if changes.get("delete"):
        t["cases"] = [x for x in t["cases"] if x["id"] != cid]
    return save(pid, t)


def start_run(pid: str, key: str, by: str = "tester", include_mutating: bool = False) -> dict:
    """A run of every accepted case — each starts 'pending'; the tester (or automation) records results."""
    t = load(pid, key)
    pick = [c for c in t["cases"] if c.get("status") == "accepted" and (include_mutating or not c.get("mutating"))]
    if not pick:
        raise ValueError("accept at least one test case first" if not any(c.get("status") == "accepted" for c in t["cases"])
                         else "every accepted case changes data — include them deliberately to run")
    run = {"id": f"R{len(t['runs']) + 1}", "at": time.time(), "by": by, "env": sources.product(pid)["env"]["name"],
           "results": [{"case": c["id"], "title": c["title"], "layer": c.get("layer"), "kind": c.get("kind"), "priority": c.get("priority"),
                        "result": "pending", "note": "", "at": None} for c in pick], "summary": None}
    t["runs"].append(run)
    save(pid, t)
    return run


def record(pid: str, key: str, run_id: str, case_id: str, result: str, note: str = "") -> dict:
    if result not in ("pass", "fail", "blocked", "skip", "pending"):
        raise ValueError("result must be pass, fail, blocked or skip")
    t = load(pid, key)
    run = next(r for r in t["runs"] if r["id"] == run_id)
    r = next(x for x in run["results"] if x["case"] == case_id)
    r.update(result=result, note=note[:2000], at=time.time())
    cnt = {k: sum(1 for x in run["results"] if x["result"] == k) for k in ("pass", "fail", "blocked", "skip", "pending")}
    run["summary"] = cnt | {"total": len(run["results"])}
    save(pid, t)
    return run


def refresh(pid: str, key: str) -> dict | None:
    """Re-read a saved ticket's code links and platform with the current rules (cheap: git only)."""
    t = load(pid, key)
    if not t:
        return None
    code = _code(pid, key)
    if not code["modules"]:
        code["modules"] = _guess_modules(pid, t["ticket"]["summary"] + "\n" + t["ticket"]["description"])
        code["modules_guessed"] = True
    t["code"], t["platform"] = code, platform(t["ticket"], code)
    return save(pid, t)
