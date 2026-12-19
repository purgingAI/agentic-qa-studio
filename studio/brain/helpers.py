"""Phones lent by testers' laptops.

The Studio runs on a server that cannot run Android (no KVM). Each tester runs phone_helper.py on their own laptop:
it connects OUT to the Studio over HTTPS (no inbound ports), says which Android devices it has (USB phones,
emulators) and then carries out what the Studio asks — adb shell, screenshot, install, start an emulator.

  pair(owner)              a code + the one-line command for that tester (valid 12 h, reusable while valid)
  hello(code, …)           the helper introduces itself → its token
  poll(token, state)       the helper's long poll: updates its devices, waits ≤20 s for commands
  reply(token, cid, …)     the answer to one command
  call(hid, op, …)         what devices.py uses: send one command and wait for its answer
Pairing codes survive a Studio restart (data/helpers.json, only their SHA-256, mode 600), so a running helper just
says hello again by itself; everything else is in memory.
"""
from __future__ import annotations

import base64
import hashlib
import itertools
import json
import os
import queue
import secrets
import threading
import time
from pathlib import Path

PAIR_TTL = 7 * 24 * 3600
STORE = Path(__file__).resolve().parent.parent.parent / "data" / "helpers.json"
ONLINE_S = 30

_lock = threading.Lock()
PAIRS: dict[str, dict] = {}                 # sha256(code) → {owner, until, code? (only in memory)}
HELPERS: dict[str, dict] = {}               # hid → {id, token, owner, host, os, seen, devices, avds, q, waiting}
APKS: dict[str, str] = {}                   # sha → local path the helpers may download
_ids = itertools.count(1)


def _h(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _load() -> None:
    try:
        PAIRS.update({k: v for k, v in json.loads(STORE.read_text()).items() if v["until"] > time.time()})
    except (OSError, ValueError):
        pass


def _save() -> None:
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: {"owner": v["owner"], "until": v["until"]} for k, v in PAIRS.items()}))
    os.chmod(tmp, 0o600)
    tmp.replace(STORE)


def pair(owner: str) -> str:
    """The tester's code: the same one while it is valid (so a command copied earlier keeps working)."""
    with _lock:
        for k, p in list(PAIRS.items()):
            if p["until"] < time.time():
                PAIRS.pop(k)
            elif p["owner"] == owner and p.get("code"):
                p["until"] = time.time() + PAIR_TTL
                _save()
                return p["code"]
        code = secrets.token_urlsafe(9)
        PAIRS[_h(code)] = {"owner": owner, "until": time.time() + PAIR_TTL, "code": code}
        _save()
        return code


def hello(code: str, host: str, os_name: str) -> dict:
    p = PAIRS.get(_h(code))
    if not p or p["until"] < time.time():
        raise PermissionError("this code has expired — copy a fresh command from the Studio's Devices page")
    p["code"] = code
    hid = hashlib.md5(f"{p['owner']}|{host}".encode()).hexdigest()[:8]
    with _lock:
        old = HELPERS.get(hid)
        h = {"id": hid, "token": secrets.token_urlsafe(24), "owner": p["owner"], "host": host[:60], "os": os_name[:30],
             "seen": time.time(), "devices": [], "avds": [], "q": queue.Queue(), "waiting": {}}
        if old:                                             # a restarted helper: fail whatever the old one still owed
            for w in old["waiting"].values():
                w["res"] = {"ok": False, "err": "the phone helper restarted"}
                w["ev"].set()
        HELPERS[hid] = h
    return {"token": h["token"], "id": hid, "owner": p["owner"]}


def _by_token(token: str) -> dict:
    for h in HELPERS.values():
        if secrets.compare_digest(h["token"], token or ""):
            return h
    raise PermissionError("unknown helper — it will say hello again")


def poll(token: str, state: dict | None) -> list[dict]:
    """Blocking (run it in a thread): returns the commands waiting for this helper, at most 20 s later."""
    h = _by_token(token)
    h["seen"] = time.time()
    if state:
        h["devices"] = state.get("devices") or h["devices"]
        h["avds"] = state.get("avds") if state.get("avds") is not None else h["avds"]
        h["found"] = state.get("found") or []
    out = []
    try:
        out.append(h["q"].get(timeout=20))
        while True:
            out.append(h["q"].get_nowait())
    except queue.Empty:
        pass
    h["seen"] = time.time()
    return out


def reply(token: str, cid: str, res: dict) -> None:
    h = _by_token(token)
    h["seen"] = time.time()
    w = h["waiting"].get(cid)
    if w:
        w["res"] = res
        w["ev"].set()


def online() -> list[dict]:
    return [h for h in HELPERS.values() if time.time() - h["seen"] < ONLINE_S]


def get(hid: str) -> dict | None:
    h = HELPERS.get(hid)
    return h if h and time.time() - h["seen"] < ONLINE_S else None


def call(hid: str, op: str, timeout: float = 30, **args) -> dict:
    h = get(hid)
    if not h:
        raise RuntimeError("that laptop's phone helper is not connected")
    cid = f"c{next(_ids)}"
    w = {"ev": threading.Event(), "res": None}
    h["waiting"][cid] = w
    h["q"].put({"id": cid, "op": op, **args})
    try:
        if not w["ev"].wait(timeout):
            raise RuntimeError(f"the phone helper on {h['host']} did not answer ({op}, {timeout:.0f} s)")
    finally:
        h["waiting"].pop(cid, None)
    res = w["res"] or {}
    if not res.get("ok"):
        raise RuntimeError(res.get("err") or f"{op} failed on {h['host']}")
    if res.get("b64"):
        res["data"] = base64.b64decode(res.pop("b64"))
    return res


def offer_apk(path: str) -> str:
    """Let helpers download this APK (by its content hash); returns the hash."""
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    sha = h.hexdigest()
    APKS[sha] = path
    return sha


_load()
