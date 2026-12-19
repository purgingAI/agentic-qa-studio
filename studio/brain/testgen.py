"""Test cases for a ticket, written by Claude from the ticket AND the product's real code.

Context given to the model, all from the graph (never invented):
  the ticket (summary, description, acceptance criteria, comments, sub-tasks)
  the code that delivered it: commits, changed files, diff excerpts
  for each module it touches: screens (buttons, form fields, grid columns), endpoints (method, path, Java
  method, request type), validation rules with their messages, error messages, existing automated tests
Every case cites what it relies on (a screen, an endpoint, a request type, a file). Citations are then
checked against the graph: a case whose citations do not exist is marked "unverified" so a tester knows.
"""
from __future__ import annotations

import json
import re
import time

from . import graph, llm, sources

SYSTEM = """You are a senior QA engineer at OpenWallet writing test cases for ONE Jira ticket on the Merchant Portal
(Angular front end + Java services). You get the ticket, the code that delivered it, and the model's map of the
modules involved: real screens (with their buttons, form fields and grid columns), real API endpoints, validation
rules with their exact messages, and error messages.

Write test cases a manual tester can follow and an automation engineer can automate. Cover:
- the ticket's acceptance criteria / described behaviour (positive), first;
- validation and error paths, using the REAL rule messages from the map (negative / boundary);
- role and permission differences where the code shows roles (role);
- what the change could break nearby (regression);
- the service directly (BE layer) where a rule is enforced server-side.
Use the real names from the map (button texts, column headers, field names, endpoint paths). Never invent a
screen, field or endpoint; if the ticket needs something the map does not show, write the case and put
"NOT IN MAP: <what>" in its notes.

Return JSON only: {"cases":[{
 "title": "short, starts with a verb",
 "layer": "FE" | "BE",
 "kind": "positive" | "negative" | "boundary" | "role" | "regression" | "e2e",
 "priority": "P1" | "P2" | "P3",
 "module": "one of the module names given",
 "preconditions": ["…"],
 "steps": ["…"],
 "expected": ["…"],
 "data": "test data to use, or empty",
 "run": "ui" | "api" | "manual",
 "mutating": true | false,
 "cites": ["screen:<name>" | "endpoint:<METHOD /path>" | "dto:<Type>" | "file:<path>"],
 "notes": ""
}]}
Between 8 and 16 cases, most important first. "mutating" is true when the case creates, changes or moves money
or data (refunds, payouts, user changes)."""


def context(pid: str, t: dict, budget: int = 26000) -> str:
    g = graph.build(pid)
    tk, code = t["ticket"], t["code"]
    out = [f"TICKET {tk['key']} [{tk.get('type') or '?'} / {tk.get('status') or '?'} / {tk.get('priority') or '?'}]: {tk['summary']}",
           "DESCRIPTION:\n" + (tk.get("description") or "(none)")[:6000]]
    if tk.get("acceptance"):
        out.append("ACCEPTANCE CRITERIA:\n" + tk["acceptance"][:3000])
    if tk.get("comments"):
        out.append("COMMENTS:\n" + "\n".join(f"- {c['by']}: {c['text'][:500]}" for c in tk["comments"][-5:]))
    if tk.get("subtasks"):
        out.append("SUB-TASKS: " + "; ".join(f"{s['key']} {s['summary']}" for s in tk["subtasks"]))
    out.append(f"CODE THAT DELIVERED IT ({'linked by commits' if code['linked'] else 'NOT linked — modules guessed from the text'}):\n"
               + "\n".join(f"- {c['subject']}" for c in code["commits"][-25:]))
    mods = [m for m in g["modules"] if m["name"] in code["modules"]][:5]
    for m in mods:
        comps = [c for c in g["fe"]["components"] if c["name"] in m["components"]][:8]
        eps = [e for e in g["be"]["endpoints"] if f"{e['method']} {e['path']}" in m["endpoints"]][:25]
        block = [f"MODULE {m['name']}"]
        for c in comps:
            block.append(f"  screen:{c['name']} buttons/labels={[a['text'] for a in c['actions']][:15]} fields={c['forms'][:15]} columns={[x['header'] for x in c['grid']][:15]}")
        for e in eps:
            block.append(f"  endpoint:{e['method']} {e['path']} ({e['controller']}.{e['java']}{', body ' + e['body'] if e.get('body') else ''})")
            dto = g["be"]["dtos"].get(e.get("body") or "")
            if dto:
                for f in dto["fields"]:
                    if f["rules"]:
                        block.append(f"    dto:{e['body']}.{f['name']} {f['rules']} {('“' + f['messages'][0] + '”') if f['messages'] else ''}")
        errs = [e for e in g["be"]["errors"] if graph.module_for_path(e["file"]) == m["name"]][:10]
        if errs:
            block.append("  errors: " + " | ".join(f"“{e['message']}”" for e in errs))
        tests = [x for x in g["tests"] if x["id"] in m["tests"]][:12]
        if tests:
            block.append("  existing automated tests: " + "; ".join(f"{x['id']} {x['name']}" for x in tests))
        out.append("\n".join(block))
    text = "\n\n".join(out)
    # diff excerpts of the biggest changes, within budget
    p = sources.product(pid)
    for f in code["files"][:6]:
        if len(text) > budget:
            break
        repo = sources.repo_path(p["fe" if f["side"] == "fe" else "be"])
        sha = next((c["sha"] for c in reversed(code["commits"]) if c["side"] == f["side"]), None)
        if not sha:
            continue
        try:
            d = sources._git(repo, "log", "-p", "-n", "3", "--all", "-i", f"--grep={t['key']}", "--format=", "--", f["path"], timeout=40)[:2500]
        except RuntimeError:
            d = ""
        if d:
            text += f"\n\nDIFF {f['path']}:\n{d}"
    return text[:budget + 3000]


def _known(pid: str) -> dict:
    g = graph.build(pid)
    return {"screen": {c["name"] for c in g["fe"]["components"]}, "endpoint": {f"{e['method']} {e['path']}" for e in g["be"]["endpoints"]},
            "dto": set(g["be"]["dtos"]), "file": None}


def verify(pid: str, cases: list[dict]) -> list[dict]:
    k = _known(pid)
    norm = lambda s: re.sub(r"\{[^}]*\}", "{}", s.strip())
    for c in cases:
        checked = []
        for cite in c.get("cites") or []:
            kind, _, val = cite.partition(":")
            kind = kind.strip().lower()
            ok = None if kind == "file" else (norm(val) in k.get(kind, set()) if kind in k else False)
            checked.append({"cite": cite, "ok": ok})
        c["cites_checked"] = checked
        c["verified"] = all(x["ok"] is not False for x in checked) and bool(checked) and "NOT IN MAP" not in (c.get("notes") or "")
    return cases


APP_NOTE = """THIS TICKET IS FOR THE OPENWALLET BIZ MOBILE APP (Android / iOS), NOT THE WEB PORTAL.
- Front-end cases are steps a tester does in the Biz app on a phone. The screen map above is the WEB PORTAL — do not
  send the tester to portal screens; describe the app screens in the ticket's own words, set "run": "manual", and do
  not cite "screen:" entries.
- The app talks to the same back-end services: back-end cases against the real endpoints above are still right."""


def generate(pid: str, t: dict, extra: str = "") -> list[dict]:
    prompt = context(pid, t) + (f"\n\nTESTER'S NOTE: {extra}" if extra else "")
    if (t.get("platform") or {}).get("id") == "merchant_app":
        prompt = APP_NOTE + "\n\n" + prompt
    raw = llm.complete(SYSTEM, prompt, max_tokens=9000)
    try:
        data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    except ValueError:
        raise RuntimeError("the model's answer was incomplete — generate again")
    cases = []
    for i, c in enumerate(data.get("cases") or [], 1):
        c.update(id=f"{t['key']}-G{i:02d}", source="generated", status="draft", created_at=time.time())
        cases.append(c)
    return verify(pid, cases)
