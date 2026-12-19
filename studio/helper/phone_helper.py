#!/usr/bin/env python3
"""OpenWallet Test Studio — phone helper.

Lends this laptop's Android phone (by USB or over Wi-Fi with Wireless debugging, the testing builds installed) to
the Test Studio, so its live runner drives the Customer and Biz apps on the real phone. Emulators work too.
Wi-Fi phones are paired from the Studio's Devices page; this helper remembers them and reconnects by itself. Copy the command from the Studio's Devices page:

    python3 phone_helper.py https://<studio> <code> [--pin <sha256>] [--adb <path to adb>]

It connects OUT to the Studio (nothing listens on this laptop), runs only adb and the emulator, and stops with
Ctrl+C. Needs Python 3.8+ and Android platform-tools (adb); the emulator only if you want to run one.
Standard library only.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import base64
import gzip
import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import socket
import struct
import ssl
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path
from urllib.parse import urlparse

HOME = Path.home()
CACHE = HOME / ".openwallet-phone-helper"
SDK_DIRS = [os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME"), HOME / "Android" / "Sdk",
            HOME / "Library" / "Android" / "sdk", Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk"]
EXE = ".exe" if os.name == "nt" else ""


def find(tool: str, sub: str, given: str | None = None) -> str | None:
    if given:
        return given
    for d in SDK_DIRS:
        if d and (Path(d) / sub / (tool + EXE)).exists():
            return str(Path(d) / sub / (tool + EXE))
    return shutil.which(tool)


class Studio:
    """One keep-alive HTTPS connection per thread to the Studio, with the server certificate pinned."""

    def __init__(self, base: str, pin: str | None):
        u = urlparse(base)
        self.https, self.host, self.port = u.scheme == "https", u.hostname, u.port or (443 if u.scheme == "https" else 80)
        self.pin, self.token, self._tl = (pin or "").lower().replace(":", ""), "", threading.local()

    def _conn(self):
        c = getattr(self._tl, "c", None)
        if c is None:
            if self.https:
                ctx = ssl.create_default_context()
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE   # self-signed: checked by the pin below
                c = http.client.HTTPSConnection(self.host, self.port, context=ctx, timeout=60)
                c.connect()
                fp = hashlib.sha256(c.sock.getpeercert(binary_form=True)).hexdigest()
                if self.pin and fp != self.pin:
                    c.close()
                    raise SystemExit(f"The server's certificate does not match the pin ({fp[:16]}…). Copy the command again from the Studio.")
            else:
                c = http.client.HTTPConnection(self.host, self.port, timeout=60)
            self._tl.c = c
        return c

    def req(self, method: str, path: str, body=None, raw: bool = False):
        data = json.dumps(body).encode() if body is not None else None
        hdr = {"Content-Type": "application/json", "X-Helper": self.token}
        for attempt in range(2):
            try:
                c = self._conn()
                c.request(method, path, body=data, headers=hdr)
                r = c.getresponse()
                out = r.read()
                if r.status >= 400:
                    raise RuntimeError(f"{r.status} {out[:200].decode('utf-8', 'replace')}")
                return out if raw else json.loads(out or b"{}")
            except (http.client.HTTPException, OSError):
                self._tl.c = None
                if attempt:
                    raise

    def download(self, path: str, dest: Path):
        c = self._conn()
        c.request("GET", path, headers={"X-Helper": self.token})
        r = c.getresponse()
        if r.status != 200:
            raise RuntimeError(f"download failed: {r.status}")
        tmp = dest.with_suffix(".part")
        with open(tmp, "wb") as fh:
            while chunk := r.read(1 << 20):
                fh.write(chunk)
        tmp.replace(dest)


def is_locked(dumpsys_window: str) -> bool:
    """The keyguard is up (Android 8–15 spell it differently)."""
    t = dumpsys_window
    return any(k in t for k in ("mDreamingLockscreen=true", "mShowingLockscreen=true", "isKeyguardShowing=true",
                                "KeyguardShowing=true", "keyguardShowing=true", "mKeyguardShowing=true"))


def shrink(raw: bytes, target_w: int) -> tuple[bytes, str]:
    """adb screencap (no -p): a 12/16-byte header then RGBA. Phones are 1080–1440 px wide; the Studio looks at ~540,
    so send every k-th pixel of every k-th row as R, G, B planes — a fraction of the bytes, done with C-speed slices."""
    w, h = struct.unpack_from("<II", raw)
    k = max(1, w // max(target_w, 1))
    while k > 1 and w % k:
        k -= 1
    if k == 1:
        return raw, "raw.z"
    px, stride = memoryview(raw)[len(raw) - w * h * 4:], w * 4
    rows = b"".join(px[y * stride:(y + 1) * stride] for y in range(0, h - k + 1, k))
    step = 4 * k
    return struct.pack("<IIII", w // k, len(rows) // stride, w, h) + rows[0::step] + rows[1::step] + rows[2::step], "planar2.z"


class Phones:
    def __init__(self, adb: str, emulator: str | None):
        self.adb, self.emulator = adb, emulator
        self._pk: dict[str, tuple[float, list[str]]] = {}   # serial → (when, third-party packages): pm is slow, ask every 30 s

    def run(self, *args, timeout=60, binary=False, both=False) -> bytes | str:
        r = subprocess.run([self.adb, *args], capture_output=True, timeout=timeout)
        if binary:
            return r.stdout
        return (r.stdout + (r.stderr if both else b"")).decode("utf-8", "replace")

    def devices(self) -> list[dict]:
        out = []
        for line in self.run("devices", "-l", timeout=15).splitlines()[1:]:
            parts = line.split()
            if len(parts) < 2:
                continue
            s, state = parts[0], parts[1]
            model = next((p.split(":", 1)[1] for p in parts if p.startswith("model:")), "Android phone").replace("_", " ")
            if state != "device":                           # "unauthorized": the phone is waiting for "Allow USB debugging?"
                out.append({"serial": s, "model": model, "kind": "phone", "state": state, "booted": False, "packages": []})
                continue
            try:
                sh = lambda c, t=10: self.run("-s", s, "shell", c, timeout=t)   # noqa: E731
                avd = None
                if s.startswith("emulator-"):
                    avd = (self.run("-s", s, "emu", "avd", "name", timeout=10).splitlines() or [""])[0].strip() or None
                booted = sh("getprop sys.boot_completed").strip() == "1"
                if time.time() - self._pk.get(s, (0, []))[0] > 30:
                    self._pk[s] = (time.time(), [l.split(":", 1)[1].strip() for l in sh("pm list packages -3", 15).splitlines() if l.startswith("package:")])
                pk = self._pk[s][1]
                d = {"serial": s, "model": f"{model} (emulator {avd})" if avd else model, "avd": avd, "booted": booted, "packages": pk,
                     "kind": "emulator" if avd or s.startswith("emulator-") else "phone", "state": "device"}
                d["link"] = "wifi" if (":" in s or "_adb-tls-connect" in s) and not avd else "usb"
                d["hw"] = sh("getprop ro.serialno").strip() or s
                if d["kind"] == "phone" and booted:
                    brand = sh("getprop ro.product.manufacturer").strip()
                    d["model"] = f"{brand.title()} {model}".strip() if brand and brand.lower() not in model.lower() else model
                    d["android"] = sh("getprop ro.build.version.release").strip()
                    d["locked"] = is_locked(sh("dumpsys window", 15))
                    d["awake"] = "mWakefulness=Awake" in sh("dumpsys power | grep mWakefulness=")
                out.append(d)
            except subprocess.TimeoutExpired:            # one stuck device must not hide the others
                out.append({"serial": s, "model": model, "kind": "phone", "state": "busy", "booted": False, "packages": []})
        # one phone on USB and Wi-Fi at once (or by mDNS name and by IP) is still one phone: keep the fastest link
        best: dict[str, dict] = {}
        for d in out:
            k = d.get("hw") or d["serial"]
            if k not in best or (best[k].get("link") == "wifi" and d.get("link") == "usb"):
                best[k] = d
        return [d for d in out if best.get(d.get("hw") or d["serial"]) is d]

    # ── Wi-Fi (Android 11+ Wireless debugging, or `adb tcpip` after one USB connection) ──────────────────────
    WIFI = CACHE / "wifi.json"

    def saved(self) -> list[str]:
        try:
            return json.loads(self.WIFI.read_text())
        except (OSError, ValueError):
            return []

    def remember(self, addr: str) -> None:
        CACHE.mkdir(exist_ok=True)
        keep = [a for a in self.saved() if a.split(":")[0] != addr.split(":")[0]] + [addr]
        self.WIFI.write_text(json.dumps(keep[-10:]))

    def forget(self, addr: str) -> None:
        if self.WIFI.exists():
            self.WIFI.write_text(json.dumps([a for a in self.saved() if a != addr]))

    def pair(self, addr: str, code: str) -> str:
        out = self.run("pair", addr, code, timeout=30, both=True)
        if "Successfully paired" not in out:
            raise RuntimeError("pairing failed: " + (out.strip()[-200:] or "no answer — is the phone on the same Wi-Fi as this laptop?"))
        return out.strip()

    def connect(self, addr: str) -> str:
        out = self.run("connect", addr, timeout=20, both=True).strip()
        if "connected to" not in out:
            raise RuntimeError("could not connect: " + (out[-200:] or "no answer") + " — check the IP address and port shown under "
                               "Wireless debugging, and that the phone and this laptop are on the same Wi-Fi")
        self.remember(addr)
        return out

    def from_usb(self, serial: str) -> str:
        """A phone on USB → over Wi-Fi: its Wi-Fi address, adb tcpip 5555, connect. After this the cable can go."""
        ip = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", self.run("-s", serial, "shell", "ip -f inet addr show wlan0", timeout=10))
        if not ip:
            raise RuntimeError("the phone is not on Wi-Fi")
        self.run("-s", serial, "tcpip", "5555", timeout=15)
        time.sleep(2)
        return self.connect(f"{ip.group(1)}:5555")

    def found(self) -> list[dict]:
        """Phones on this Wi-Fi with Wireless debugging on (mDNS): kind "connect" (debugging on) or "pairing"
        (the phone is showing "Pair device with pairing code" right now)."""
        out = []
        for line in self.run("mdns", "services", timeout=10).splitlines():
            m = re.search(r"^(\S+)\s+_adb-tls-(connect|pairing)\._tcp\.?\s+(\d+\.\d+\.\d+\.\d+:\d+)", line.strip())
            if m:
                out.append({"name": m.group(1), "kind": m.group(2), "addr": m.group(3)})
        return out

    def keep_connected(self, have: set[str], found: list[dict]) -> None:
        """Reconnect remembered phones, and phones that announce themselves (mDNS) after being paired once."""
        want = set(self.saved()) | {f["addr"] for f in found if f["kind"] == "connect"}
        for addr in want - have:
            if not any(h.split(":")[0] == addr.split(":")[0] for h in have):
                self.run("connect", addr, timeout=8)

    def avds(self) -> list[str]:
        if not self.emulator:
            return []
        r = subprocess.run([self.emulator, "-list-avds"], capture_output=True, text=True, timeout=20)
        return [l.strip() for l in r.stdout.splitlines() if l.strip() and not l.startswith(("INFO", "WARNING"))]

    def boot(self, avd: str) -> None:
        if avd not in self.avds():
            raise RuntimeError(f"no emulator called {avd} on this laptop")
        gpu = "host" if sys.platform.startswith("linux") else "auto"
        CACHE.mkdir(exist_ok=True)
        log = open(CACHE / f"emulator-{avd}.log", "ab")
        kw = {"start_new_session": True} if os.name != "nt" else {"creationflags": 0x00000008 | 0x00000200}
        subprocess.Popen([self.emulator, "-avd", avd, "-no-window", "-no-audio", "-no-boot-anim", "-gpu", gpu, "-no-snapshot-save",
                          "-camera-back", "none", "-camera-front", "none"], stdout=log, stderr=log, **kw)


def main() -> None:
    ap = argparse.ArgumentParser(description="Lend this laptop's Android phones/emulators to the OpenWallet Test Studio.")
    ap.add_argument("server")
    ap.add_argument("code")
    ap.add_argument("--pin", help="sha256 of the Studio's certificate (printed in the Studio's command)")
    ap.add_argument("--adb")
    ap.add_argument("--emulator")
    a = ap.parse_args()
    adb = find("adb", "platform-tools", a.adb)
    if not adb:
        raise SystemExit("adb not found. Install Android platform-tools (or Android Studio), or pass --adb <path>.")
    phones = Phones(adb, find("emulator", "emulator", a.emulator))
    st = Studio(a.server.rstrip("/"), a.pin)
    host = f"{os.environ.get('USER') or os.environ.get('USERNAME') or 'tester'}@{socket.gethostname()}"

    def hello():
        r = st.req("POST", "/api/qa/helper/hello", {"code": a.code, "host": host, "os": platform.system()})
        st.token = r["token"]
        return r

    r = hello()
    print(f"Connected to the Test Studio as {r['owner']} ({host}).")
    print(f"adb: {adb}\nemulators: {', '.join(phones.avds()) or 'none'}\nCtrl+C to stop.\n")

    state = {"at": 0.0, "devices": [], "avds": phones.avds(), "shown": None}

    def refresh(force=False):
        if force or time.time() - state["at"] > 4:
            try:
                if time.time() - state.get("wifi_at", 0) > (3 if state.get("found") else 10):   # Wi-Fi phones: find, reconnect
                    state["wifi_at"] = time.time()
                    found = phones.found()
                    phones.keep_connected({d["serial"] for d in state["devices"] if d.get("state") == "device"}, found)
                    have_ips = {d["serial"].split(":")[0] for d in state["devices"]}
                    state["found"] = [f for f in found if f["addr"].split(":")[0] not in have_ips and f["name"] not in str(have_ips)]
                    if state["found"] and state.get("found_shown") != [f["addr"] for f in state["found"]]:
                        state["found_shown"] = [f["addr"] for f in state["found"]]
                        print(time.strftime("%H:%M:%S"), "on this Wi-Fi, not paired yet:", ", ".join(f["addr"] for f in state["found"]),
                              "— pair it from the Studio's Devices page")
                state["devices"] = phones.devices()
            except Exception as exc:                        # noqa: BLE001
                print("adb:", exc)
            state["at"] = time.time()
            names = ", ".join(f"{d['model']}{' (Wi-Fi)' if d.get('link') == 'wifi' else ''}{'' if d['booted'] else ' (waiting: allow USB debugging on the phone)' if d.get('state') == 'unauthorized' else ' (starting)'}{' — LOCKED, unlock it' if d.get('locked') else ''}" for d in state["devices"]) or "no device yet — plug in your phone (USB debugging on)"
            if names != state["shown"]:
                print(time.strftime("%H:%M:%S"), "devices:", names)
                state["shown"] = names

    def do(cmd: dict) -> None:
        res = {"id": cmd["id"], "ok": True}
        try:
            op, s = cmd["op"], cmd.get("serial")
            if op == "shell":
                res["out"] = phones.run("-s", s, "shell", cmd["cmd"], timeout=60)
            elif op == "screencap":
                # raw pixels + fast zlib: about twice as fast as asking the phone for a PNG
                if ":" in s or "_adb-tls-connect" in s:        # over Wi-Fi: let the phone gzip it (10 MB → ~50 KB)
                    raw = phones.run("-s", s, "exec-out", "screencap | gzip -1", binary=True, timeout=20)
                    raw = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else phones.run("-s", s, "exec-out", "screencap", binary=True, timeout=20)
                else:
                    raw = phones.run("-s", s, "exec-out", "screencap", binary=True, timeout=20)
                want = int(cmd.get("width") or (360 if cmd.get("half") else 0))
                raw, res["fmt"] = shrink(raw, want) if want else (raw, "raw.z")
                res["b64"] = base64.b64encode(zlib.compress(raw, 1)).decode()
            elif op == "install":
                CACHE.mkdir(exist_ok=True)
                apk = CACHE / f"{cmd['sha']}.apk"
                if not apk.exists():
                    print("downloading the APK from the Studio…")
                    st.download(cmd["url"], apk)
                print("installing on", s)
                out = phones.run("-s", s, "install", "-r", "-g", *cmd.get("flags", []), str(apk), timeout=900)
                if "Success" not in out:
                    raise RuntimeError("install failed: " + out.strip()[-300:])
                phones._pk.pop(s, None)
                refresh(force=True)
            elif op == "wifi_pair":
                res["out"] = phones.pair(cmd["addr"], cmd["code"])
                print("paired with", cmd["addr"])
                ip = cmd["addr"].split(":")[0]                # then connect: the phone announces its connect port
                for _ in range(6):
                    hit = next((f["addr"] for f in phones.found() if f["kind"] == "connect" and f["addr"].startswith(ip + ":")), None)
                    if hit:
                        try:
                            res["connected"] = phones.connect(hit)
                            print("connected over Wi-Fi to", hit)
                        except RuntimeError:
                            pass
                        break
                    time.sleep(1)
                refresh(force=True)
            elif op == "wifi_connect":
                res["out"] = phones.connect(cmd["addr"])
                print("connected over Wi-Fi to", cmd["addr"])
                refresh(force=True)
            elif op == "wifi_from_usb":
                res["out"] = phones.from_usb(s)
                print(s, "is now on Wi-Fi:", res["out"])
                refresh(force=True)
            elif op == "wifi_forget":
                phones.run("disconnect", cmd["addr"], timeout=10)
                phones.forget(cmd["addr"])
                refresh(force=True)
            elif op == "boot":
                phones.boot(cmd["avd"])
                print("starting emulator", cmd["avd"])
            else:
                raise RuntimeError(f"unknown command {op}")
        except Exception as exc:                            # noqa: BLE001
            res = {"id": cmd["id"], "ok": False, "err": str(exc)[:500]}
        try:
            st.req("POST", "/api/qa/helper/reply", res)
        except Exception as exc:                            # noqa: BLE001
            print("could not answer the Studio:", exc)

    pool = cf.ThreadPoolExecutor(8)                         # reused threads keep their connection to the Studio open
    while True:
        try:
            refresh()
            got = st.req("POST", "/api/qa/helper/poll", {"devices": state["devices"], "avds": state["avds"], "found": state.get("found", [])})
            for cmd in got.get("commands", []):
                pool.submit(do, cmd)
        except KeyboardInterrupt:
            raise
        except RuntimeError as exc:
            if str(exc).startswith(("401", "403")):        # the Studio restarted: say hello again
                try:
                    hello()
                    print(time.strftime("%H:%M:%S"), "reconnected")
                    continue
                except Exception as exc2:                   # noqa: BLE001
                    print("Studio:", exc2)
            else:
                print("Studio:", exc)
            time.sleep(3)
        except Exception as exc:                            # noqa: BLE001
            print(time.strftime("%H:%M:%S"), "connection:", exc, "— retrying")
            time.sleep(3)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. The Studio no longer sees this laptop's phones.")
