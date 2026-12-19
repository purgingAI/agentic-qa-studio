"""Index the Angular front end: what a tester can see and do, and which API each screen calls.

Per file (read from git at one commit):
  routes      `{ path: 'x', component: XComponent | loadChildren: import('…') }` in *.routing.ts / modules
  components  selector, template, the module it belongs to (from its folder, via product.yaml `modules`)
  forms       formcontrolname="…" in templates (stable, semantic — what the existing tests locate by)
  actions     button / link texts and headings in templates — the words a test case uses
  grids       AG Grid columnDefs: field + headerName
  calls       every API call: method + backend path, e.g. GET /merchant-portal/dashboard/charts
"""
from __future__ import annotations

import re

from . import sources

_CALL_PATTERNS = [
    re.compile(r"\$\{\s*(?:environment\.)?([A-Z_]*URL[A-Z0-9_]*)\s*\}([^`'\"\s]*)"),     # `${MERCHANT_PORTAL_URL}/x/${id}`, `${API_URLBLAZE}/x`
    re.compile(r"(?:environment\.)?([A-Z_]*URL[A-Z0-9_]*)\s*\+\s*[`'\"]([^`'\"]+)[`'\"]"),  # MERCHANT_PORTAL_URL + '/x'
]
_HTTP = re.compile(r"\.(get|post|put|delete|patch)\s*(?:<[^>()]*>)?\s*\(", re.I)
_ROUTE = re.compile(r"path:\s*['\"]([^'\"]*)['\"](?:(?!path:).){0,400}?(?:component:\s*(\w+)|loadChildren:[^)]*import\(\s*['\"]([^'\"]+)['\"])", re.S)
_SELECTOR = re.compile(r"selector:\s*['\"]([^'\"]+)['\"]")
_FORM = re.compile(r"formcontrolname\s*=\s*['\"]([\w.]+)['\"]", re.I)
_BTN = re.compile(r"<(button|a|h[1-4]|mat-label|label|th)\b[^>]*>(.*?)</\1>", re.S | re.I)
_PLACEHOLDER = re.compile(r"placeholder\s*=\s*['\"]([^'\"{}]{3,60})['\"]", re.I)
_COLDEF = re.compile(r"field:\s*['\"]([\w.]+)['\"](?:(?!field:).){0,200}?headerName:\s*['\"]([^'\"]+)['\"]|headerName:\s*['\"]([^'\"]+)['\"](?:(?!headerName:).){0,200}?field:\s*['\"]([\w.]+)['\"]", re.S)
_TAG = re.compile(r"<[^>]+>|\{\{[^}]*\}\}|&nbsp;|\s+")


def module_of(path: str, modmap: dict[str, list[str]]) -> str:
    parts = path.split("/")
    for i, seg in enumerate(parts):
        if seg in ("pages", "components") and i + 1 < len(parts) and i + 2 < len(parts):   # a folder, not a file
            folder = parts[i + 1]
            for mod, folders in modmap.items():
                if folder in folders:
                    return mod
            return folder.replace("-", " ").replace("_", " ").title()
        if seg == "dashboard":
            return "Dashboard"
    return "Shared"


def _norm(path: str) -> str:
    path = path.split("?")[0].rstrip("/") or "/"
    path = re.sub(r"\$\{[^}]*\}", "{}", path)
    path = re.sub(r"/+", "/", path)
    return path


def _text(s: str) -> str:
    return _TAG.sub(" ", s).strip()


def index(p: dict, ref: str) -> dict:
    fe = p["fe"]
    repo = sources.repo_path(fe)
    commit = sources.sha(repo, ref)
    modmap = p.get("modules", {})
    urls = fe.get("urls", {})
    out = {"ref": ref, "commit": commit, "routes": [], "components": [], "calls": [], "files": 0}
    all_files = [f for f in sources.files(repo, ref, fe["root"]) if f.endswith((".ts", ".html")) and not f.endswith(".spec.ts")]
    out["files"] = len(all_files)
    templates = {f: sources.show(repo, commit, f) for f in all_files if f.endswith(".html")}
    for f in all_files:
        if not f.endswith(".ts"):
            continue
        src = sources.show(repo, commit, f)
        mod = module_of(f, modmap)
        if f.endswith(("routing.ts", "module.ts", "routes.ts")) or "Routes" in src:
            for m in _ROUTE.finditer(src):
                out["routes"].append({"path": m.group(1), "component": m.group(2), "lazy": m.group(3), "file": f})
        for pat in _CALL_PATTERNS:
            for m in pat.finditer(src):
                var, rest = m.group(1), m.group(2)
                if var not in urls:
                    continue
                before = src[max(0, m.start() - 260):m.start()]
                hm = list(_HTTP.finditer(before))
                method = hm[-1].group(1).upper() if hm else "?"
                line = src.count("\n", 0, m.start()) + 1
                out["calls"].append({"method": method, "path": _norm(urls[var] + rest), "file": f, "line": line, "module": mod})
        if f.endswith(".component.ts"):
            sel = _SELECTOR.search(src)
            html = templates.get(f[:-3] + ".html", "")
            acts = []
            for m in _BTN.finditer(html):
                t = _text(m.group(2))
                if 2 < len(t) <= 60 and not t.startswith(("(", "*")):
                    acts.append({"tag": m.group(1).lower(), "text": t})
            cols = []
            for m in _COLDEF.finditer(src):
                field, head = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
                cols.append({"field": field, "header": head})
            out["components"].append({
                "file": f, "name": f.rsplit("/", 1)[-1].replace(".component.ts", ""), "selector": sel.group(1) if sel else None,
                "module": mod, "forms": sorted(set(_FORM.findall(html))), "placeholders": sorted(set(_PLACEHOLDER.findall(html)))[:20],
                "actions": _dedupe(acts)[:40], "grid": _dedupe(cols)[:40], "lines": src.count("\n") + html.count("\n")})
    # one entry per (method, path): keep every place it is called from
    calls: dict[tuple, dict] = {}
    for c in out["calls"]:
        k = (c["method"], c["path"])
        e = calls.setdefault(k, {"method": c["method"], "path": c["path"], "modules": set(), "from": []})
        e["modules"].add(c["module"])
        e["from"].append(f"{c['file']}:{c['line']}")
    out["calls"] = [dict(e, modules=sorted(e["modules"])) for e in calls.values()]
    return out


def _dedupe(items: list[dict]) -> list[dict]:
    seen, out = set(), []
    for it in items:
        k = tuple(sorted(it.items()))
        if k not in seen:
            seen.add(k)
            out.append(it)
    return out
