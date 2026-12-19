"""The Android devices the apps run on — wherever they are.

A device id is "<where>:<serial>":
  local:<serial>     adb on this machine (a laptop running the Studio itself; off when QA_LOCAL_ADB=0)
  <helper>:<serial>  a phone or emulator on a tester's laptop, reached through its phone helper (helpers.py)
The server the Studio runs on has no KVM, so there the devices come from the testers' laptops.

  status(owner)       every device that is online, its apps, plus the AVDs each laptop could start
  pick(pid, owner)    which device a product's cases run on (the tester's own, with that app installed)
  boot(where, avd)    start an emulator on that laptop (headless — its screen streams into the Studio)
  install(dev, …)     install an APK. Flutter debug builds often ship only the ARM engine; the x86_64
                      emulator runs those through its ARM translation layer when installed with --abi arm64-v8a.
  frame(dev)          the latest screen as JPEG (a background loop refreshes it while someone watches)
  tap/swipe/type      what a tester (or the live runner) does on the screen
"""
from __future__ import annotations

import io
import os
import re
import shlex
import subprocess
import threading
import time
import zipfile
from pathlib import Path

from PIL import Image

from . import helpers

SDK = Path(os.environ.get("ANDROID_SDK_ROOT") or os.path.expanduser("~/Android/Sdk"))
ADB = str(SDK / "platform-tools" / "adb") if (SDK / "platform-tools" / "adb").exists() else None
EMULATOR = SDK / "emulator" / "emulator"
LOCAL = os.environ.get("QA_LOCAL_ADB", "1") != "0" and ADB is not None
DATA = Path(__file__).resolve().parent.parent.parent / "data"
LIBRARY = DATA / "apks" / "library"
DOWNLOADS = Path(os.path.expanduser("~/Downloads"))
_aapt = sorted(SDK.glob("build-tools/*/aapt"))
AAPT = str(_aapt[-1]) if _aapt else None

_frames: dict[str, dict] = {}
_boots: dict[str, float] = {}
_cache = {"at": 0.0, "list": []}


def _split(dev: str) -> tuple[str, str]:
    where, _, serial = (dev or "").partition(":")
    if not serial:
        raise RuntimeError("no phone picked")
    return where, serial


# ── local adb ─────────────────────────────────────────────────────────────────────────
def _adb(*args: str, timeout: int = 30, binary: bool = False):
    r = subprocess.run([ADB, *args], capture_output=True, timeout=timeout)
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def _local_devices() -> list[dict]:
    if not LOCAL:
        return []
    out = []
    for line in _adb("devices", "-l").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            s = parts[0]
            model = next((p.split(":", 1)[1] for p in parts if p.startswith("model:")), s)
            sh_ = lambda c: _adb("-s", s, "shell", c)          # noqa: E731
            avd = (_adb("-s", s, "emu", "avd", "name").splitlines() or [""])[0].strip() if s.startswith("emulator-") else None
            out.append({"serial": s, "model": model.replace("_", " "), "avd": avd or None, "booted": sh_("getprop sys.boot_completed").strip() == "1",
                        "packages": re.findall(r"package:(\S+)", sh_("pm list packages -3"))})
    return out


def _local_avds() -> list[str]:
    if not (LOCAL and EMULATOR.exists()):
        return []
    r = subprocess.run([str(EMULATOR), "-list-avds"], capture_output=True, text=True, timeout=20)
    return [l.strip() for l in r.stdout.splitlines() if l.strip() and not l.startswith(("INFO", "WARNING"))]


# ── one command, wherever the device is ────────────────────────────────────────────────
def sh(dev: str, cmd: str, timeout: int = 30) -> str:
    where, serial = _split(dev)
    if where == "local":
        return _adb("-s", serial, "shell", cmd, timeout=timeout)
    return helpers.call(where, "shell", timeout=timeout + 5, serial=serial, cmd=cmd).get("out", "")


def screencap(dev: str, width: int | None = None) -> Image.Image:
    """The screen. width: a helper sends it shrunk to about that width (a 1080-px phone → 540 px, a quarter of the
    bytes); devices.size(dev) keeps the real size, which is what taps are in."""
    where, serial = _split(dev)
    if where == "local":
        data = _adb("-s", serial, "exec-out", "screencap", "-p", binary=True, timeout=15)
        img = Image.open(io.BytesIO(data)).convert("RGB")
        _f(dev)["size"] = img.size
        return img
    r = helpers.call(where, "screencap", timeout=20, serial=serial, width=width or 0, half=bool(width))
    fmt = r.get("fmt")
    if fmt == "planar2.z":
        img, real = _planar(r["data"], 16)
    elif fmt == "planar.z":                                 # helpers from before planar2: half size, real size unknown
        img, real = _planar(r["data"], 8)
        real = (img.width * 2, img.height * 2)
    else:
        img = _raw(r["data"]) if fmt == "raw.z" else Image.open(io.BytesIO(r["data"])).convert("RGB")
        real = img.size
    _f(dev)["size"] = real
    return img


def _raw(z: bytes) -> Image.Image:
    """adb screencap without -p: a 12- or 16-byte header (width, height, format[, colour space]) then RGBA pixels."""
    import struct
    import zlib
    data = zlib.decompress(z)
    w, h = struct.unpack_from("<II", data)
    hdr = len(data) - w * h * 4
    return Image.frombuffer("RGBA", (w, h), data[hdr:], "raw", "RGBA", 0, 1).convert("RGB")


def _planar(z: bytes, hdr: int) -> tuple[Image.Image, tuple[int, int]]:
    """R, G, B planes after a header of (width, height[, real width, real height])."""
    import struct
    import zlib
    data = zlib.decompress(z)
    w, h = struct.unpack_from("<II", data)
    real = struct.unpack_from("<II", data, 8) if hdr == 16 else (w, h)
    n = w * h
    img = Image.merge("RGB", [Image.frombuffer("L", (w, h), data[hdr + i * n:hdr + (i + 1) * n], "raw", "L", 0, 1) for i in range(3)])
    return img, real


def is_black(img: Image.Image) -> bool:
    """A screen that is all (near-)black: the app sets FLAG_SECURE (the no_screenshot plugin), so screenshots come back
    empty — the runner cannot see it. A testing build has to allow screenshots."""
    small = img.resize((36, 80))
    return max(max(c) for c in small.getdata()) < 12


def locked(dev: str) -> bool:
    t = sh(dev, "dumpsys window", 20)
    return any(k in t for k in ("mDreamingLockscreen=true", "mShowingLockscreen=true", "isKeyguardShowing=true",
                                "KeyguardShowing=true", "keyguardShowing=true", "mKeyguardShowing=true"))


def wake(dev: str) -> None:
    """Screen on and kept on while plugged in; swipe away a swipe-only lock. A PIN/pattern lock needs the tester."""
    sh(dev, "input keyevent 224; svc power stayon usb")    # stays on only while plugged in; nothing else is changed
    if locked(dev):
        w, h = size(dev)
        sh(dev, f"input keyevent 82; input swipe {w // 2} {int(h * .85)} {w // 2} {int(h * .25)} 300")
        time.sleep(0.8)
        if locked(dev):
            raise RuntimeError("the phone is locked — unlock it (or set Screen lock to None/Swipe on the test phone)")


_BLOCKED = ("SecurityException", "INJECT_EVENTS")


def _input(dev: str, cmd: str) -> None:
    out = sh(dev, cmd)
    if any(b in out for b in _BLOCKED):
        raise RuntimeError("this phone does not let adb tap or type. Xiaomi/Redmi/POCO: Developer options → turn on "
                           "'USB debugging (Security settings)'. Oppo/Realme/Vivo: turn on 'Disable permission monitoring'. Then re-plug.")


# ── who has what ──────────────────────────────────────────────────────────────────────
def _all(fresh: bool = False) -> list[dict]:
    if not fresh and time.time() - _cache["at"] < 2:
        return _cache["list"]
    out = []
    try:
        for d in _local_devices():
            out.append(d | {"id": f"local:{d['serial']}", "where": "local", "host": "this machine", "owner": None})
    except Exception:                                       # noqa: BLE001 — adb may be restarting
        pass
    for h in helpers.online():
        for d in h["devices"]:
            out.append(d | {"id": f"{h['id']}:{d['serial']}", "where": h["id"], "host": h["host"], "owner": h["owner"]})
    _cache.update(at=time.time(), list=out)
    return out


def device(dev: str) -> dict | None:
    return next((d for d in _all() if d["id"] == dev), None)


def _android():
    from . import sources
    return [p for p in sources.products() if p.get("kind") == "android"]


def installed(d: dict) -> dict:
    """product → its package on this device (or None)."""
    pk = set(d.get("packages") or [])
    return {p["id"]: next((x for x in (p["env"].get("packages") or []) if x in pk), None) for p in _android()}


def status(owner: str | None = None) -> dict:
    devs = []
    for d in _all(fresh=True):
        devs.append({k: v for k, v in d.items() if k != "packages"} | {"installed": installed(d), "size": _f(d["id"]).get("size"),
                                                                         "mine": d["owner"] is None or d["owner"] == owner})
    laptops = [{"id": h["id"], "host": h["host"], "os": h["os"], "owner": h["owner"], "mine": h["owner"] == owner,
                "avds": h["avds"], "found": h.get("found") or [], "running": [d["avd"] for d in h["devices"] if d.get("avd")],
                "booting": [a for a in h["avds"] if time.time() - _boots.get(f"{h['id']}:{a}", 0) < 150]} for h in helpers.online()]
    if LOCAL:
        avds = _local_avds()
        laptops.insert(0, {"id": "local", "host": "this machine", "os": "", "owner": None, "mine": True, "avds": avds,
                           "running": [d["avd"] for d in devs if d["where"] == "local" and d.get("avd")],
                           "booting": [a for a in avds if time.time() - _boots.get(f"local:{a}", 0) < 150]})
    devs.sort(key=lambda d: (not d["mine"], d["host"], d["serial"]))
    return {"devices": devs, "laptops": laptops}


def pick(pid: str, owner: str | None, taken: set[str] | None = None) -> str | None:
    """The device a product's cases run on: booted, has the app, the tester's own first, a free one before a busy one."""
    taken = taken or set()
    devs = [d for d in _all(fresh=True) if d.get("booted") and d.get("state", "device") == "device"]
    have = [d for d in devs if installed(d).get(pid)]
    for pool in (have, devs):
        for d in sorted(pool, key=lambda d: (d["owner"] not in (None, owner), d["id"] in taken, d.get("kind") == "emulator")):
            return d["id"]
    return None


def boot(where: str, avd: str) -> dict:
    _boots[f"{where}:{avd}"] = time.time()
    if where == "local":
        if not LOCAL:
            raise RuntimeError("no emulator on this machine")
        log = open(DATA / f"emulator-{re.sub(r'[^\w-]', '_', avd)}.log", "ab")
        subprocess.Popen([str(EMULATOR), "-avd", avd, "-no-window", "-no-audio", "-no-boot-anim", "-gpu", os.environ.get("QA_EMULATOR_GPU", "host"),
                          "-no-snapshot-save", "-camera-back", "none", "-camera-front", "none"], stdout=log, stderr=log, start_new_session=True)
    else:
        helpers.call(where, "boot", timeout=30, avd=avd)
    return {"state": "starting", "avd": avd}


def wifi(where: str, action: str, addr: str = "", code: str = "", serial: str = "") -> str:
    """A phone over Wi-Fi, through the laptop it shares a network with:
       pair     Android 11+: Wireless debugging → "Pair device with pairing code" shows an address and a 6-digit code
       connect  the address under Wireless debugging (its port differs from the pairing port)
       from_usb a phone on USB → adb tcpip 5555 → connect over Wi-Fi; then the cable can go
       forget   disconnect it and stop reconnecting"""
    import re as _re
    if action in ("pair", "connect", "forget") and not _re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}:\d{2,5}", addr):
        raise RuntimeError("type the phone's address as IP:port, e.g. 127.0.0.1:37155")
    if action == "pair" and not _re.fullmatch(r"\d{6}", code):
        raise RuntimeError("the pairing code is the 6 digits on the phone")
    op = {"pair": "wifi_pair", "connect": "wifi_connect", "from_usb": "wifi_from_usb", "forget": "wifi_forget"}.get(action)
    if not op:
        raise RuntimeError("unknown Wi-Fi action")
    _cache["at"] = 0
    if where == "local":
        if action == "pair":
            out = _adb("pair", addr, code, timeout=30)
            if "Successfully paired" not in out:
                raise RuntimeError("pairing failed: " + out.strip()[-200:])
            return out.strip()
        if action == "connect":
            out = _adb("connect", addr, timeout=20).strip()
            if "connected to" not in out:
                raise RuntimeError("could not connect: " + out[-200:])
            return out
        if action == "forget":
            return _adb("disconnect", addr, timeout=10).strip()
        raise RuntimeError("switching to Wi-Fi from USB is done by the phone helper")
    r = helpers.call(where, op, timeout=45, addr=addr, code=code, serial=serial)
    return r.get("out", "") + (f"\n{r['connected']}" if r.get("connected") else "")   # pairing connects too when it can


# ── APKs ──────────────────────────────────────────────────────────────────────────────
def badging(apk: str) -> dict:
    info = {"package": None, "version": None, "label": None}
    if AAPT:
        out = subprocess.run([AAPT, "dump", "badging", apk], capture_output=True, text=True, timeout=60).stdout
        m = re.search(r"package: name='([^']+)'.*?versionName='([^']*)'", out)
        if m:
            info.update(package=m.group(1), version=m.group(2))
        lm = re.search(r"application-label:'([^']*)'", out)
        info["label"] = lm.group(1) if lm else None
        return info
    try:                                                    # the server has no Android SDK: read the manifest in Python
        from pyaxmlparser import APK
        a = APK(apk)
        info.update(package=a.package, version=a.version_name, label=a.application)
    except Exception:                                       # noqa: BLE001
        pass
    return info


def guess_product(package: str | None) -> str | None:
    if not package:
        return None
    for p in _android():
        if package in (p["env"].get("packages") or []):
            return p["id"]
    low = package.lower()
    if "biz" in low or "merchant" in low:
        return "biz_app"
    if "wallet" in low or "openwallet" in low:
        return "customer_app"
    return None


_dl_cache: dict[str, dict] = {}


def downloads() -> list[dict]:
    """APKs the Studio can install: the ones uploaded to it (and, on a laptop, ~/Downloads), newest first."""
    files = []
    for d in (LIBRARY, DOWNLOADS):
        if d.exists():
            files += [f for f in d.glob("*.apk") if f.is_file()]
    out = []
    for f in sorted(files, key=lambda x: -x.stat().st_mtime)[:20]:
        st = f.stat()
        if st.st_size < 1_000_000:
            continue
        k = f"{f}:{st.st_mtime}"
        if k not in _dl_cache:
            b = badging(str(f))
            _dl_cache[k] = b | {"file": str(f), "name": f.name, "mb": round(st.st_size / 1e6), "modified": st.st_mtime,
                                "product": guess_product(b["package"])}
        out.append(_dl_cache[k])
    return out


def _abi_flag(apk: str) -> list[str]:
    with zipfile.ZipFile(apk) as z:
        names = z.namelist()
    has_x86 = any(n.startswith("lib/x86_64/libflutter.so") for n in names)
    has_arm = any(n.startswith("lib/arm64-v8a/libflutter.so") for n in names)
    return ["--abi", "arm64-v8a"] if has_arm and not has_x86 else []


def install(dev: str, pid: str | None, apk: str) -> dict:
    where, serial = _split(dev)
    b = badging(apk)
    pid = pid or guess_product(b["package"])
    if not pid:
        raise RuntimeError(f"which product is {b['package'] or 'this APK'}? pick it in the list")
    flags = _abi_flag(apk)
    if where == "local":
        out = _adb("-s", serial, "install", "-r", "-g", *flags, apk, timeout=600)
        if "Success" not in out:
            raise RuntimeError("install failed: " + out.strip()[-300:])
    else:
        sha = helpers.offer_apk(apk)
        helpers.call(where, "install", timeout=900, serial=serial, sha=sha, flags=flags)
    _cache["at"] = 0
    from . import apk_scan
    m = apk_scan.register(pid, Path(apk), b["package"], b["version"], b["label"])
    return m | {"product": pid}


def launch(dev: str, package: str, fresh: bool = False) -> None:
    if fresh:
        sh(dev, f"am force-stop {shlex.quote(package)}")
    act = sh(dev, f"cmd package resolve-activity --brief {shlex.quote(package)}").strip().splitlines()[-1]
    sh(dev, f"am start -n {shlex.quote(act)}")


def stop(dev: str, package: str) -> None:
    sh(dev, f"am force-stop {shlex.quote(package)}")


# ── the screen ────────────────────────────────────────────────────────────────────────
def _f(dev: str) -> dict:
    return _frames.setdefault(dev, {"jpeg": None, "at": 0.0, "size": (720, 1600), "watchers_until": 0.0, "thread": None})


def to_jpeg(img: Image.Image, width: int = 432, quality: int = 70) -> bytes:
    h = round(img.height * width / img.width)
    buf = io.BytesIO()
    img.resize((width, h)).save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def watch(dev: str) -> None:
    """Someone is looking at this screen: keep its frame loop alive for a few more seconds."""
    f = _f(dev)
    f["watchers_until"] = time.time() + 8
    t = f["thread"]
    if t and t.is_alive():
        return

    def run(offset: float):
        time.sleep(offset)
        while time.time() < f["watchers_until"]:
            try:
                if time.time() - f["at"] > 0.15:
                    push(dev, screencap(dev, width=360))
            except Exception:                               # noqa: BLE001 — the device may be booting or gone
                time.sleep(1)
            time.sleep(0.05)
    # three captures in flight, staggered: a phone screenshot takes ~0.45 s and phones handle several at once
    f["thread"] = threading.Thread(target=run, args=(0,), daemon=True)
    f["thread"].start()
    for off in (0.15, 0.3):
        threading.Thread(target=run, args=(off,), daemon=True).start()


def frame(dev: str) -> bytes | None:
    watch(dev)
    return _f(dev)["jpeg"]


def push(dev: str, img: Image.Image) -> None:
    """The live runner just took a screenshot: show that one (saves a round-trip)."""
    _f(dev).update(jpeg=to_jpeg(img), at=time.time())


def size(dev: str) -> tuple[int, int]:
    return _f(dev)["size"]


def tap(dev: str, x: float, y: float) -> None:
    _input(dev, f"input tap {int(x)} {int(y)}")


def swipe(dev: str, x1: float, y1: float, x2: float, y2: float, ms: int = 350) -> None:
    _input(dev, f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(ms)}")


def type_text(dev: str, text: str) -> None:
    # adb input text: spaces as %s, shell-special characters escaped
    safe = re.sub(r"([\\\"'`$&|;<>()*?!#~])", r"\\\1", text).replace(" ", "%s")
    _input(dev, f"input text {safe}")


def key(dev: str, name: str) -> None:
    codes = {"back": 4, "home": 3, "enter": 66, "delete": 67, "tab": 61, "menu": 82}
    _input(dev, f"input keyevent {codes.get(name.lower(), name)}")
