"""Know an app from its APK alone (for apps whose source we cannot read — the OpenWallet Biz app).

A Flutter release/debug build keeps its strings in lib/<abi>/libapp.so (AOT) or the kernel blob (debug). Pulling
the printable strings out of it gives two useful things:
  calls   API paths the app calls ("/payment-link/links", "/payment-link/links/{}/cancel" …)
  texts   the words on its screens ("Create Payment Link", "Expiry", "Share link" …)
Screens are grouped by the API area they call, so the graph still has modules to hang test cases on.
The APK in use is whatever the Devices panel installed last for this product (data/apks/<pid>/current.apk).
"""
from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent.parent / "data"
_PATH = re.compile(rb"/(?:[a-z][a-z0-9\-]{1,40})(?:/[a-zA-Z0-9\-_{}]{1,40}){1,6}")
_PHRASE = re.compile(rb"[A-Z][a-z]{1,15}(?: [A-Za-z][a-z]{1,15}){0,5}[.!?]?")
_NOISE = re.compile(r"^(Http|Flutter|Dart|Error|Exception|State|Widget|Future|Stream|Null|Bad|Invalid argument|Type|Instance|Closure)\b")


def apk_path(pid: str) -> Path:
    return DATA / "apks" / pid / "current.apk"


def meta(pid: str) -> dict:
    f = DATA / "apks" / pid / "current.json"
    return json.loads(f.read_text()) if f.exists() else {}


def signature(pid: str) -> str:
    m = meta(pid)
    return (m.get("sha") or "noapk") + "0000000000"


def _blobs(z: zipfile.ZipFile) -> list[bytes]:
    names = z.namelist()
    picks = [n for n in names if n.endswith("libapp.so") and "x86_64" in n] or [n for n in names if n.endswith("libapp.so")]
    picks += [n for n in names if n.endswith("kernel_blob.bin")]
    return [z.read(n) for n in picks[:2]]


def scan(apk: Path) -> dict:
    with zipfile.ZipFile(apk) as z:
        blobs = _blobs(z)
    paths, phrases = set(), {}
    for b in blobs:
        for m in _PATH.findall(b):
            s = m.decode("ascii", "ignore")
            if not re.search(r"\.(png|svg|jpg|json|dart|ttf|otf|so|js|html)$", s) and not s.startswith(("/data", "/system", "/proc", "/dev", "/usr", "/lib", "/packages")):
                paths.add(s)
        for m in _PHRASE.findall(b):
            s = m.decode("ascii", "ignore").strip()
            if len(s) >= 4 and " " in s and not _NOISE.match(s):
                phrases[s] = phrases.get(s, 0) + 1
    return {"paths": sorted(paths), "texts": [t for t, _ in sorted(phrases.items(), key=lambda x: -x[1])][:1500]}


def _area(path: str) -> str:
    seg = [s for s in path.strip("/").split("/") if s and not s.startswith("{")]
    return (seg[0] if seg else "app").replace("-", " ").title()


def index(p: dict, ref: str) -> dict:
    pid = p["id"]
    out = {"ref": ref, "commit": signature(pid), "routes": [], "components": [], "calls": [], "files": 0, "apk": meta(pid)}
    apk = apk_path(pid)
    if not apk.exists():
        return out
    cache = apk.with_suffix(".scan.json")
    s = json.loads(cache.read_text()) if cache.exists() else scan(apk)
    cache.write_text(json.dumps(s))
    out["files"] = len(s["paths"])
    areas: dict[str, list[str]] = {}
    for path in s["paths"]:
        areas.setdefault(_area(path), []).append(path)
        out["calls"].append({"method": "?", "path": re.sub(r"\{[^}]*\}", "{}", path), "modules": [_area(path)], "from": ["apk"]})
    words = s["texts"]
    for area, paths in areas.items():
        key = area.lower().split()[0]
        texts = [t for t in words if key in t.lower()][:30] or []
        out["components"].append({"file": "apk", "name": area.lower().replace(" ", "-") + "-screens", "selector": None, "module": area,
                                  "forms": [], "placeholders": [], "actions": [{"tag": "text", "text": t} for t in texts],
                                  "grid": [], "lines": len(paths)})
    out["texts"] = words[:400]
    return out


def register(pid: str, apk: Path, package: str, version: str, label: str) -> dict:
    """Remember the APK the tester installed for this product (the model re-reads it on the next graph build)."""
    d = DATA / "apks" / pid
    d.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha1()
    with open(apk, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    cur = d / "current.apk"
    if apk.resolve() != cur.resolve():
        if cur.exists() or cur.is_symlink():
            cur.unlink()
        try:
            cur.symlink_to(apk.resolve())
        except OSError:
            import shutil
            shutil.copy(apk, cur)
    (d / "current.scan.json").unlink(missing_ok=True)
    m = {"sha": h.hexdigest()[:10], "package": package, "version": version, "label": label, "file": str(apk)}
    (d / "current.json").write_text(json.dumps(m))
    return m
