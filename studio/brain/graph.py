"""The feature graph: modules → screens → API calls → backend endpoints → existing test cases.

Built from the two indexes at one pair of commits and cached by those commits (rebuilding is cheap,
~6 s, and only happens when a branch moved). Scope: every endpoint of the portal's own modules plus
endpoints of shared services (Transaction, UserManagement, Authorizer) that the portal really calls.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import yaml

from . import apk_scan, index_be, index_fe, index_flutter, sources

DATA = Path(__file__).resolve().parent.parent.parent / "data" / "brain"
OWN = {"MerchantPortal", "MerchantHierarchy", "StoreManagement", "PartnerPortal"}   # the portal's default; product.yaml be.own overrides
KEYWORDS = [  # backend path → tester module, when no screen calls it
    ("payment-link", "Payment Links"), ("velocity", "Velocity Limits"),
    ("transaction-report", "Transactions"), ("refund", "Refunds"), ("settlement", "Settlements"), ("payout", "Payouts"),
    ("beneficiar", "Payouts"), ("vat", "VAT"), ("notification", "Notifications"), ("hierarchy", "Business Overview"),
    ("store", "Store List"), ("approval", "Manage Approvals"), ("cashier", "Cashier Management"), ("role", "User Management"),
    ("user", "User Management"), ("profile", "Profile & Security"), ("bank", "Profile & Security"), ("tfa", "Authentication"),
    ("otp", "Authentication"), ("login", "Authentication"), ("password", "Authentication"), ("auth", "Authentication"),
    ("partner", "Partner"), ("support", "Support"), ("document", "Documents"), ("qr", "QR Codes"), ("dashboard", "Dashboard"),
]


def _key(path: str) -> str:
    return re.sub(r"\{\}", "*", path.rstrip("/"))


def _match(call: str, ep: str) -> bool:
    a, b = _key(call).split("/"), _key(ep).split("/")
    return len(a) == len(b) and all(x == y or "*" in (x, y) for x, y in zip(a, b))


def module_for_path(path: str) -> str:
    low = path.lower()
    for kw, mod in KEYWORDS:
        if kw in low:
            return mod
    return "Other"


def tests(p: dict) -> list[dict]:
    if not p.get("tests"):
        return []
    root = Path(p["_dir"]).parent.parent.parent / p["tests"]
    out = []
    for f in sorted(root.glob("**/testcase.yaml")):
        try:
            y = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if not y.get("id"):
            continue
        out.append({"id": y["id"], "name": y.get("name", ""), "module": y.get("module", ""), "priority": y.get("priority"),
                    "tags": y.get("tags") or [], "status": y.get("status"), "folder": str(f.parent.relative_to(root.parent))})
    return out


def build(pid: str, ref: str | None = None, force: bool = False) -> dict:
    p = sources.product(pid)
    ref = ref or p["branches"]["main"]
    fe_kind = p["fe"].get("kind", "angular")
    fe_sha = apk_scan.signature(pid) if fe_kind == "apk" else sources.sha(sources.repo_path(p["fe"]), ref)
    be_sha = sources.sha(sources.repo_path(p["be"]), ref)
    own_mods = set(p["be"].get("own") or OWN)
    cache = DATA / pid / f"graph-{ref.replace('/', '_')}-{fe_sha[:10]}-{be_sha[:10]}.json"
    if cache.exists() and not force:
        return json.loads(cache.read_text(encoding="utf-8"))
    t0 = time.time()
    fe = {"angular": index_fe.index, "flutter": index_flutter.index, "apk": apk_scan.index}[fe_kind](p, ref)
    be = index_be.index(p, ref)
    # calls made from shared services belong to the module their API is about
    for c in fe["calls"]:
        own = [x for x in c["modules"] if x != "Shared"]
        c["modules"] = own or [module_for_path(c["path"])]
    # link every screen call to the endpoint that serves it
    eps = be["endpoints"]
    for c in fe["calls"]:
        hit = [e for e in eps if _match(c["path"], e["path"]) and (c["method"] in ("?", e["method"]) or e["method"] == "ANY")]
        c["endpoint"] = f"{hit[0]['method']} {hit[0]['path']}" if hit else None
        if hit and c["method"] == "?":
            c["method"] = hit[0]["method"]
        for e in hit:
            e.setdefault("called_by", set()).update(c["modules"])
    keep = []
    for e in eps:
        called = sorted(e.pop("called_by", set()) - {"Shared"})
        if e["module"] not in own_mods and not called and not e.get("_called"):
            if not any(c.get("endpoint") == f"{e['method']} {e['path']}" for c in fe["calls"]):
                continue
        e["screens"] = called
        e["tester_module"] = called[0] if called else module_for_path(e["path"])
        keep.append(e)
    tc = tests(p)
    mods: dict[str, dict] = {}

    def m(name):
        return mods.setdefault(name, {"name": name, "components": [], "routes": [], "calls": [], "endpoints": [], "tests": [], "forms": 0, "actions": 0})
    for comp in fe["components"]:
        if comp["module"] in ("Shared", "Icons", "Typography", "Buttons", "Panels", "Grid", "Sweetalert", "Alert Dialog"):
            continue
        x = m(comp["module"])
        x["components"].append(comp["name"])
        x["forms"] += len(comp["forms"])
        x["actions"] += len(comp["actions"])
    for c in fe["calls"]:
        for mod in c["modules"]:
            if mod != "Shared":
                m(mod)["calls"].append(f"{c['method']} {c['path']}")
    for e in keep:
        m(e["tester_module"])["endpoints"].append(f"{e['method']} {e['path']}")
    for t in tc:
        m(t["module"] or "Other")["tests"].append(t["id"])
    for x in mods.values():
        x["calls"] = sorted(set(x["calls"]))
        x["coverage"] = "tested" if x["tests"] else "untested"
    g = {"product": pid, "name": p["name"], "kind": p.get("kind", "web"), "fe_kind": fe_kind, "own": sorted(own_mods), "ref": ref, "fe_commit": fe_sha, "be_commit": be_sha, "built_at": time.time(),
         "build_s": round(time.time() - t0, 1),
         "stats": {"fe_files": fe["files"], "routes": len(fe["routes"]), "components": len(fe["components"]), "calls": len(fe["calls"]),
                   "linked_calls": sum(1 for c in fe["calls"] if c.get("endpoint")), "endpoints": len(keep),
                   "be_modules": len(be["modules"]), "dtos": len(be["dtos"]),
                   "validated_fields": sum(1 for d in be["dtos"].values() for f in d["fields"] if f["rules"]),
                   "error_messages": len(be["errors"]), "tests": len(tc), "modules": len(mods)},
         "modules": sorted(mods.values(), key=lambda x: -(len(x["endpoints"]) + len(x["components"]))),
         "fe": fe, "be": {"modules": be["modules"], "endpoints": keep, "dtos": be["dtos"], "errors": be["errors"]}, "tests": tc}
    cache.parent.mkdir(parents=True, exist_ok=True)
    for old in cache.parent.glob(f"graph-{ref.replace('/', '_')}-*.json"):
        old.unlink()
    cache.write_text(json.dumps(g, ensure_ascii=False, default=list), encoding="utf-8")
    return g


def portal_files(g: dict) -> set[str]:
    """Back-end files that belong to THIS product: files of the endpoints the product calls or owns, and the
    request types they take. Shared services (Transaction, UserManagement, Authorizer) also hold other
    products' code — a UBL or HBL payout change lives there — and that must not show up as a portal change."""
    out = {e["file"] for e in g["be"]["endpoints"]}
    out |= {d["file"] for d in g["be"]["dtos"].values()}
    key = (g["product"], g["be_commit"])
    if key not in _SERVICES:                                # one level deeper: the services those controllers use
        p = sources.product(g["product"])
        repo = sources.repo_path(p["be"])
        own = set(g.get("own") or OWN)
        shared = sorted({f for f in out if f.split("/", 1)[0] not in own})
        by_class: dict[str, list[str]] = {}
        for mod in {f.split("/", 1)[0] for f in shared}:
            for f in sources.files(repo, g["ref"], mod):
                if f.endswith(".java"):
                    by_class.setdefault(f.rsplit("/", 1)[-1][:-5], []).append(f)
        svc = set()
        for f in shared:
            for imp in re.findall(r"^import\s+[\w.]+\.(\w+);", sources.show(repo, g["be_commit"], f), re.M):
                if re.search(r"Service|Repository|Validator|Helper|Mapper", imp):
                    for name in (imp, imp + "Impl"):
                        svc.update(by_class.get(name, []))
        _SERVICES[key] = svc
    return out | _SERVICES[key]


_SERVICES: dict[tuple, set[str]] = {}


def is_portal_be(g: dict, path: str, files: set[str] | None = None) -> bool:
    if path.split("/", 1)[0] in set(g.get("own") or OWN):
        return True                                         # the portal's own services: all of it counts
    return path in (files if files is not None else portal_files(g))


def summary(g: dict) -> dict:
    """What the page needs for the model card and the constellation — no source code."""
    return {k: g.get(k) for k in ("product", "name", "kind", "fe_kind", "ref", "fe_commit", "be_commit", "built_at", "build_s", "stats")} | {
        "modules": [{"name": x["name"], "components": len(x["components"]), "calls": len(x["calls"]), "endpoints": len(x["endpoints"]),
                     "tests": len(x["tests"]), "forms": x["forms"], "actions": x["actions"], "coverage": x["coverage"]} for x in g["modules"]]}
