"""Index a Flutter app: its screens, the words on them, and which API each screen calls.

Same shape as index_fe (so the graph, What's New and test generation work unchanged):
  modules     lib/screens/<Folder> (or lib/features/<folder>) → "Add Money", "Bill Payment", …
  components  every Widget class in a screen folder, with the texts a tester sees on it — string literals AND
              localised keys (`Languages.of(context).enter_password` → "Enter password", from language_en.dart)
  routes      GoRoute(path: …, name: …)
  calls       API path constants (`static const String userLogin = '/user/login-user'`) and the screens using them
"""
from __future__ import annotations

import re

from . import sources

_CONST = re.compile(r"static\s+const\s+(?:String\s+)?(\w+)\s*=\s*['\"](/[A-Za-z0-9_\-/{}$.]+)['\"]")
_WIDGET = re.compile(r"class\s+(\w+)\s+extends\s+(?:StatelessWidget|StatefulWidget|ConsumerWidget|HookWidget)")
_LIT = re.compile(r"(?:Text|hintText:|labelText:|title:|label:|buttonText:|text:)\s*\(?\s*['\"]([^'\"$]{3,60})['\"]")
_LANG = re.compile(r"Languages\.of\(context\)!?\.(\w+)")
_EN = re.compile(r"String\s+get\s+(\w+)\s*=>\s*['\"]([^'\"]{1,80})['\"]")
_ROUTE = re.compile(r"GoRoute\(\s*(?:[^()]|\([^()]*\))*?path:\s*['\"]([^'\"]+)['\"]", re.S)
_FIELD = re.compile(r"(?:TextFormField|TextField|PinCodeTextField|DropdownButton\w*)\s*\(")
_BTN = re.compile(r"(ElevatedButton|TextButton|OutlinedButton|IconButton|GestureDetector|InkWell)\s*\(")


def _title(folder: str) -> str:
    s = re.sub(r"([a-z])([A-Z])", r"\1 \2", folder.replace("_", " ").replace("-", " "))
    return " ".join(w if w.isupper() else w.capitalize() for w in s.split())


def module_of(path: str) -> str:
    parts = path.split("/")
    for i, seg in enumerate(parts):
        if seg in ("screens", "features") and i + 2 < len(parts):
            return _title(parts[i + 1])
    return "Shared"


def index(p: dict, ref: str) -> dict:
    fe = p["fe"]
    repo = sources.repo_path(fe)
    commit = sources.sha(repo, ref)
    dart = [f for f in sources.files(repo, ref, fe.get("root", "lib")) if f.endswith(".dart") and not f.endswith((".g.dart", ".freezed.dart"))]
    out = {"ref": ref, "commit": commit, "routes": [], "components": [], "calls": [], "files": len(dart)}
    en: dict[str, str] = {}
    for f in dart:
        if re.search(r"language_en\.dart$", f):
            en.update(_EN.findall(sources.show(repo, commit, f)))
    consts: dict[str, str] = {}
    for f in dart:
        if re.search(r"(api|endpoint|url|constant)", f, re.I):
            consts.update({n: v for n, v in _CONST.findall(sources.show(repo, commit, f))})
    calls: dict[str, dict] = {}
    for f in dart:
        mod = module_of(f)
        src = sources.show(repo, commit, f)
        for m in _ROUTE.finditer(src):
            out["routes"].append({"path": m.group(1), "component": None, "lazy": None, "file": f})
        for name, path in consts.items():
            for m in re.finditer(rf"\.{name}\b", src):
                e = calls.setdefault(path, {"method": "?", "path": re.sub(r"\$\{?\w+\}?|\{[^}]*\}", "{}", path), "modules": set(), "from": []})
                e["modules"].add(mod)
                e["from"].append(f"{f}:{src.count(chr(10), 0, m.start()) + 1}")
        if mod == "Shared":
            continue
        for w in _WIDGET.finditer(src):
            if w.group(1).startswith("_"):
                continue
            texts = _LIT.findall(src) + [en[k] for k in _LANG.findall(src) if k in en]
            acts = [{"tag": "text", "text": t} for t in dict.fromkeys(t.strip() for t in texts) if 2 < len(t) <= 60]
            out["components"].append({
                "file": f, "name": w.group(1), "selector": None, "module": mod, "forms": [f"field{i}" for i in range(len(_FIELD.findall(src)))][:20],
                "placeholders": [], "actions": acts[:40], "grid": [], "buttons": len(_BTN.findall(src)), "lines": src.count("\n")})
            break                                           # one component per file: its public widget
    out["calls"] = [dict(e, modules=sorted(e["modules"])) for e in calls.values()]
    return out
