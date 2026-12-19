"""What's new: the recent changes on the main branch (env/dev) — grouped into features a tester can test.

Looks at env/dev's own history (first parent) over the last N days. A feature is a source branch merged
into env/dev ("Merge branch 'feature/QA-195_Refunds' into 'env/dev'"),
named by its Jira key when the branch carries one. What a merge brought is its diff against its first
parent; a feature merged several times is the union. Commits pushed straight to env/dev form one
"direct commits" group. The back end is limited to the product's own modules.

For each feature: files (FE / BE, +/-), the tester modules, screens and endpoints it touches, the existing
tests for those modules, and a risk score:
  size        lines changed (log-scaled)
  money       touches refunds / payouts / settlements / transactions / fees
  contract    changes a controller or a request DTO (an API others depend on)
  uncovered   a touched module has no existing test
Summaries ("what changed / what to test") are written by Claude from the diff on demand (summarise()).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
from pathlib import Path

from . import graph, index_fe, llm, sources

DATA = graph.DATA
JIRA = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]{1,9}-\d{1,6})(?!\d)")
MERGE = re.compile(r"Merge (?:remote-tracking )?branch '([^']+)' into '([^']+)'")
MONEY = re.compile(r"refund|payout|settlement|\bfees?\b|vat|beneficiar|amount", re.I)


def _mainline(repo: str, head: str, days: int, paths: list[str] | None = None) -> list[list[str]]:
    out = sources._git(repo, "log", "--first-parent", f"--since={days}.days", "--format=%H%x1f%an%x1f%at%x1f%s%x1f%P",
                       f"origin/{head}", *(["--", *paths] if paths else []), timeout=120)
    return [l.split("\x1f") for l in out.splitlines() if l.strip()]


def _features(repo: str, head: str, days: int, paths: list[str] | None, side: str) -> dict[str, dict]:
    feats: dict[str, dict] = {}
    covered: set[str] = set()
    for sha_, author, at, subj, parents in _mainline(repo, head, days):
        ps = parents.split()
        m = MERGE.search(subj)
        if len(ps) < 2 or not m or m.group(2) != head:
            continue
        branch = m.group(1).replace("origin/", "")
        files = sources.changed(repo, f"{ps[0]}..{sha_}", paths)
        if not files:
            continue
        jira = JIRA.search(branch)
        key = jira.group(1) if jira else branch
        f = feats.setdefault(key, {"key": key, "branch": branch, "jira": jira.group(1) if jira else None, "merges": [],
                                   "authors": set(), "first": int(at), "last": int(at), "files": {}, "commits": []})
        f["merges"].append(sha_)
        f["first"], f["last"] = min(f["first"], int(at)), max(f["last"], int(at))
        for st, path, add, rem in files:
            e = f["files"].setdefault(path, {"path": path, "side": side, "status": st, "add": 0, "rem": 0})
            e["add"] += add
            e["rem"] += rem
        for c in sources.log(repo, f"{ps[0]}..{ps[1]}", paths, fmt="%H%x1f%an%x1f%at%x1f%s"):
            if c[0] not in covered and not c[3].startswith("Merge"):
                covered.add(c[0])
                f["commits"].append({"sha": c[0][:10], "author": c[1], "at": int(c[2]), "subject": c[3]})
                f["authors"].add(c[1])
    # commits pushed straight onto the dev branch
    direct = [c for c in _mainline(repo, head, days, paths) if len(c[4].split()) == 1 and c[0] not in covered]
    if direct:
        f = feats.setdefault(f"direct-{side}", {"key": f"direct-{side}", "branch": head, "jira": None, "merges": [], "authors": set(),
                                                "first": min(int(c[2]) for c in direct), "last": max(int(c[2]) for c in direct),
                                                "files": {}, "commits": []})
        for c in direct:
            f["commits"].append({"sha": c[0][:10], "author": c[1], "at": int(c[2]), "subject": c[3]})
            f["authors"].add(c[1])
            for st, path, add, rem in sources.changed(repo, f"{c[0]}^..{c[0]}", paths):
                e = f["files"].setdefault(path, {"path": path, "side": side, "status": st, "add": 0, "rem": 0})
                e["add"] += add
                e["rem"] += rem
    return feats


DAYS = (7, 14, 30, 90)


def build(pid: str, days: int = 14, force: bool = False) -> dict:
    p = sources.product(pid)
    head = p["branches"]["main"]
    days = days if days in DAYS else 14
    fe_repo = sources.repo_path(p["fe"]) if sources.has_fe_repo(p) else None
    be_repo = sources.repo_path(p["be"])
    sig = "-".join(sources.sha(r, head)[:8] for r in (fe_repo, be_repo) if r) + f"-{days}d-{time.strftime('%Y%m%d')}"
    cache = DATA / pid / f"whatsnew-{sig}.json"
    if cache.exists() and not force:
        return json.loads(cache.read_text(encoding="utf-8"))
    g = graph.build(pid, head)
    t0 = time.time()
    fe = _features(fe_repo, head, days, [p["fe"]["root"]], "fe") if fe_repo else {}
    be = _features(be_repo, head, days, p["be"]["modules"], "be")
    pf = graph.portal_files(g)
    for f in be.values():                                   # only this product's back-end code
        f["files"] = {k: v for k, v in f["files"].items() if graph.is_portal_be(g, k, pf)}
    be = {k: f for k, f in be.items() if f["files"]}
    merged: dict[str, dict] = {}
    for src in (fe, be):
        for k, f in src.items():
            m = merged.setdefault(k, dict(f, files={}, authors=set(), merges=[], commits=[]))
            m["files"].update(f["files"])
            m["authors"] |= f["authors"]
            m["merges"] += f["merges"]
            m["commits"] += f["commits"]
            m["first"], m["last"] = min(m["first"], f["first"]), max(m["last"], f["last"])
    ep_by_file: dict[str, list] = {}
    for e in g["be"]["endpoints"]:
        ep_by_file.setdefault(e["file"], []).append(e)
    dto_files = {d["file"] for d in g["be"]["dtos"].values()}
    tests_by_mod: dict[str, list] = {}
    for t in g["tests"]:
        tests_by_mod.setdefault(t["module"], []).append(t["id"])
    out = []
    for f in merged.values():
        files = sorted(f["files"].values(), key=lambda x: -(x["add"] + x["rem"]))
        mods, endpoints, screens = set(), [], set()
        for x in files:
            if x["side"] == "fe":
                mods.add(sources.fe_module(p, x["path"]))
                if x["path"].endswith((".component.ts", ".component.html")) or "/screens/" in x["path"]:
                    screens.add(x["path"].rsplit("/", 1)[-1].split(".component")[0])
            else:
                for e in ep_by_file.get(x["path"], []):
                    endpoints.append(f"{e['method']} {e['path']}")
                    mods.add(e["tester_module"])
                if not ep_by_file.get(x["path"]):
                    mm = graph.module_for_path(x["path"])
                    if mm != "Other":
                        mods.add(mm)
        mods.discard("Shared")
        lines = sum(x["add"] + x["rem"] for x in files)
        text = " ".join([f["branch"]] + [x["path"] for x in files] + [c["subject"] for c in f["commits"]])
        risk = {"size": round(min(1.0, math.log10(1 + lines) / 3.5), 2),
                "money": 1.0 if MONEY.search(text) else 0.0,
                "contract": 1.0 if any(x["path"] in ep_by_file or x["path"] in dto_files for x in files) else 0.0,
                "uncovered": 1.0 if any(not tests_by_mod.get(m) for m in mods) else 0.0}
        score = round(100 * (0.35 * risk["size"] + 0.25 * risk["money"] + 0.2 * risk["contract"] + 0.2 * risk["uncovered"]))
        out.append({"key": f["key"], "jira": f["jira"], "branch": f["branch"], "title": _title(f),
                    "authors": sorted(f["authors"]), "first": f["first"], "last": f["last"], "commits": f["commits"][:60],
                    "n_commits": len(f["commits"]), "merges": f["merges"], "lines": lines,
                    "fe_files": [x for x in files if x["side"] == "fe"], "be_files": [x for x in files if x["side"] == "be"],
                    "modules": sorted(mods), "screens": sorted(screens), "endpoints": sorted(set(endpoints)),
                    "tests": sorted({t for m in mods for t in tests_by_mod.get(m, [])}), "risk": risk, "risk_score": score})
    out.sort(key=lambda x: (-x["risk_score"], -x["last"]))
    res = {"product": pid, "head": head, "days": days, "sig": sig, "built_at": time.time(), "build_s": round(time.time() - t0, 1),
           "features": out, "totals": {"features": len(out), "fe_files": sum(len(x["fe_files"]) for x in out),
                                       "be_files": sum(len(x["be_files"]) for x in out), "lines": sum(x["lines"] for x in out)}}
    cache.parent.mkdir(parents=True, exist_ok=True)
    for old in cache.parent.glob(f"whatsnew-*-{days}d-*.json"):
        old.unlink()
    cache.write_text(json.dumps(res, ensure_ascii=False, default=list), encoding="utf-8")
    return res


def _title(f: dict) -> str:
    if f["key"].startswith("direct-"):
        return "Direct commits to " + ("the portal" if f["key"].endswith("fe") else "the back end")
    name = re.sub(r"^(feature|bug|hotfix|fix|release|cherry-pick)[/-]", "", f["branch"], flags=re.I)
    name = JIRA.sub("", name).strip("-_ /")
    return (name.replace("_", " ").replace("-", " ").strip() or f["key"]).capitalize()


# ── Claude: what changed, and what to test ──────────────────────────────────────────────
SUMMARY = """You help QA testers at OpenWallet. You are given ONE feature merged into the dev branch of a OpenWallet product
(Merchant Portal / Admin Console = Angular web; Customer App / Biz App = Flutter mobile): its commits, the files it changed
(front end + back end = Java services) with excerpts of the diffs, and
the screens / API endpoints / existing test cases it touches.
Write JSON only, no prose around it:
{"what_changed": [3-6 bullets, each under 25 words, plain English a tester understands — no code],
 "test_fe": [UI checks a tester should do in the product — concrete: which screen, what to do, what to expect],
 "test_be": [API / data / rule checks — endpoint, input, expected result or error],
 "regression": [existing behaviour that could break because of this change],
 "questions": [anything the diff leaves unclear that the tester should ask the developer]}
At most 8 items per list, each under 30 words.
Only state what the diff and context support. If something is a guess, say "probably"."""


def summarise(pid: str, key: str, force: bool = False) -> dict:
    f = None
    for d in DAYS:                                          # the feature may be in any of the windows
        f = next((x for x in build(pid, d)["features"] if x["key"] == key), None)
        if f:
            break
    if not f:
        raise KeyError(key)
    sig = hashlib.md5(("|".join(f["merges"]) + key).encode()).hexdigest()[:12]
    cache = DATA / pid / "summaries" / f"{sig}.json"
    if cache.exists() and not force:
        return json.loads(cache.read_text(encoding="utf-8"))
    p = sources.product(pid)
    parts = [f"FEATURE {f['key']} ({f['branch']}) by {', '.join(f['authors'])}",
             "COMMITS:\n" + "\n".join(f"- {c['subject']}" for c in f["commits"][:30]),
             f"MODULES: {', '.join(f['modules'])}\nSCREENS: {', '.join(f['screens'])}\nENDPOINTS: {', '.join(f['endpoints'][:20])}",
             f"EXISTING TESTS FOR THESE MODULES: {', '.join(f['tests'][:30]) or 'none'}"]
    budget = 14000
    for side, repo in ((("fe", sources.repo_path(p["fe"])),) if sources.has_fe_repo(p) else ()) + (("be", sources.repo_path(p["be"])),):
        for x in f[f"{side}_files"][:8]:
            if budget <= 0:
                break
            d = "".join(sources.diff(repo, f"{m}^1..{m}", x["path"], limit=3000) for m in f["merges"][:2]) if f["merges"] else ""
            if d:
                chunk = f"DIFF ({side.upper()}) {x['path']} (+{x['add']}/-{x['rem']}):\n{d[:min(3000, budget)]}"
                parts.append(chunk)
                budget -= len(chunk)
    raw = llm.complete(SUMMARY, "\n\n".join(parts), max_tokens=4000)
    try:
        res = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    except ValueError:
        raise RuntimeError("the summary came back incomplete — try again")       # never cache a broken one
    res.update(key=key, at=time.time(), model=llm.MODEL)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return res
