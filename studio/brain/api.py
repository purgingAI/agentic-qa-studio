"""HTTP API for product models: /api/qa/… (the existing Test Studio routes are untouched)."""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

from dotenv import load_dotenv
from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from . import agent, apk_scan, creds, devices, graph, helpers, jira, llm, scope, sheets, sources, testgen, tickets, whatsnew

ROOT = Path(__file__).resolve().parent.parent.parent
load_dotenv(ROOT / ".env")
router = APIRouter()

# products the switch shows before they have a model: they appear, greyed, as "coming"
COMING = [{"id": "customer_app", "name": "Customer App", "status": "coming", "summary": "The OpenWallet wallet app customers use."},
          {"id": "merchant_app", "name": "Merchant App", "status": "coming", "summary": "OpenWallet Biz — the merchant's mobile app."},
          {"id": "admin_console", "name": "Admin Console", "status": "coming", "summary": "The back-office admin portal."}]
_refresh: dict[str, dict] = {}


def _p(pid: str) -> dict:
    try:
        return sources.product(pid)
    except KeyError:
        raise HTTPException(404, f"no product {pid}")


_warm = threading.Event()


def _warm_up() -> None:
    """Build the graph and every What's New period once, in the background, so the first click is instant."""
    for p in sources.products():
        try:
            graph.build(p["id"])
            for d in whatsnew.DAYS:
                whatsnew.build(p["id"], d)
        except Exception:                                   # noqa: BLE001 — a cold cache is only slower
            pass


@router.get("/api/qa/products")
async def products() -> dict:
    if not _warm.is_set():
        _warm.set()
        threading.Thread(target=_warm_up, daemon=True).start()
    live = [{k: p.get(k) for k in ("id", "name", "status", "summary", "env", "kind")} for p in sources.products()]
    ids = {p["id"] for p in live}
    return {"products": live + [c for c in COMING if c["id"] not in ids], "ai": llm.available(), "llm": llm.status()}


@router.get("/api/qa/products/{pid}/model")
async def model(pid: str) -> dict:
    _p(pid)
    g = await run_in_threadpool(graph.build, pid)
    return graph.summary(g) | {"refresh": _refresh.get(pid)}


@router.get("/api/qa/products/{pid}/module/{name}")
async def module(pid: str, name: str) -> dict:
    g = await run_in_threadpool(graph.build, pid)
    m = next((x for x in g["modules"] if x["name"] == name), None)
    if not m:
        raise HTTPException(404, "no such module")
    comps = [c for c in g["fe"]["components"] if c["name"] in m["components"]]
    eps = [e for e in g["be"]["endpoints"] if f"{e['method']} {e['path']}" in m["endpoints"]]
    dtos = {e["body"]: g["be"]["dtos"][e["body"]] for e in eps if e.get("body") in g["be"]["dtos"]}
    calls = [c for c in g["fe"]["calls"] if f"{c['method']} {c['path']}" in m["calls"]]
    return {"name": name, "components": comps, "calls": calls, "endpoints": eps, "dtos": dtos,
            "tests": [t for t in g["tests"] if t["id"] in m["tests"]],
            "errors": [e for e in g["be"]["errors"] if graph.module_for_path(e["file"]) == name][:40]}


@router.get("/api/qa/products/{pid}/contract")
async def contract(pid: str) -> dict:
    """Screen calls the model could not match to any back-end endpoint on this branch — worth a look."""
    g = await run_in_threadpool(graph.build, pid)
    return {"unlinked": [c for c in g["fe"]["calls"] if not c.get("endpoint")], "ref": g["ref"]}


@router.post("/api/qa/products/{pid}/refresh")
async def refresh(pid: str) -> dict:
    """git fetch both repos, then rebuild the graph and what's new (background)."""
    p = _p(pid)
    st = _refresh.get(pid)
    if st and st.get("state") == "running":
        return st

    def job():
        _refresh[pid] = st2 = {"state": "running", "step": "fetching the portal (FE)", "at": time.time()}
        try:
            sources.fetch(sources.repo_path(p["fe"]))
            st2["step"] = "fetching the back end (BE)"
            sources.fetch(sources.repo_path(p["be"]))
            st2["step"] = "reading the code"
            graph.build(pid)
            st2["step"] = "reading recent changes"
            whatsnew.build(pid)
            st2.update(state="done", step="up to date", done_at=time.time())
        except Exception as exc:                            # noqa: BLE001
            st2.update(state="error", step=str(exc)[:300])
    threading.Thread(target=job, daemon=True).start()
    return {"state": "running", "step": "starting"}


@router.get("/api/qa/products/{pid}/refresh")
async def refresh_status(pid: str) -> dict:
    return _refresh.get(pid) or {"state": "idle"}


@router.get("/api/qa/products/{pid}/whatsnew")
async def whats_new(pid: str, days: int = 14) -> dict:
    _p(pid)
    w = await run_in_threadpool(whatsnew.build, pid, days)
    light = [{k: f[k] for k in ("key", "jira", "branch", "title", "authors", "first", "last", "n_commits", "lines", "modules",
                                "screens", "endpoints", "tests", "risk", "risk_score")}
             | {"fe": len(f["fe_files"]), "be": len(f["be_files"])} for f in w["features"]]
    return {k: w[k] for k in ("product", "head", "days", "built_at", "totals")} | {"features": light}


@router.get("/api/qa/products/{pid}/whatsnew/{key:path}/summary")
async def summary_get(pid: str, key: str) -> dict:
    try:
        return await run_in_threadpool(whatsnew.summarise, pid, key)
    except KeyError:
        raise HTTPException(404, "no such feature")
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/qa/products/{pid}/whatsnew/{key:path}")
async def feature(pid: str, key: str) -> dict:
    w = await run_in_threadpool(whatsnew.build, pid, 30)
    f = next((x for x in w["features"] if x["key"] == key), None)
    if not f:
        raise HTTPException(404, "no such feature")
    return f


# ── Jira tickets: paste a link → generate or upload test cases → test the flow ─────────────
def _t(pid: str, key: str) -> dict:
    t = tickets.load(pid, key)
    if not t:
        raise HTTPException(404, f"open {key} first")
    return t


def _related(pid: str, t: dict) -> list[dict]:
    g = graph.build(pid)
    return [x for x in g["tests"] if x["module"] in t["code"]["modules"]]


@router.get("/api/qa/products/{pid}/tickets")
async def ticket_list(pid: str) -> dict:
    _p(pid)
    return {"tickets": tickets.listing(pid), "jira": jira.configured(), "jira_url": os.environ.get("JIRA_URL") or "https://your-org.atlassian.net"}


@router.post("/api/qa/products/{pid}/tickets/open")
async def ticket_open(pid: str, body: dict) -> dict:
    try:
        t = await run_in_threadpool(tickets.open_ticket, pid, str(body.get("link") or ""), str(body.get("text") or ""))
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc))
    return t | {"related": _related(pid, t)}


@router.get("/api/qa/products/{pid}/tickets/{key}")
async def ticket_get(pid: str, key: str) -> dict:
    _t(pid, key)
    t = await run_in_threadpool(tickets.refresh, pid, key)
    return t | {"related": _related(pid, t)}


@router.post("/api/qa/products/{pid}/tickets/{key}/generate")
async def ticket_generate(pid: str, key: str, body: dict) -> dict:
    t = _t(pid, key)
    try:
        cases = await run_in_threadpool(testgen.generate, pid, t, str(body.get("note") or "")[:1000])
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    return tickets.add_cases(pid, key, cases) | {"added": len(cases)}


@router.post("/api/qa/products/{pid}/tickets/{key}/upload")
async def ticket_upload(pid: str, key: str, file: UploadFile = File(...)) -> dict:
    _t(pid, key)
    data = await file.read()
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(400, "that file is over 8 MB")
    try:
        r = await run_in_threadpool(sheets.parse, pid, file.filename or "upload.xlsx", data, key)
    except Exception as exc:                                # noqa: BLE001
        raise HTTPException(400, f"could not read that file: {exc}")
    if not r["cases"]:
        raise HTTPException(400, "no test cases found in that file" + (f" (skipped sheets: {', '.join(r['skipped'])})" if r["skipped"] else ""))
    return tickets.add_cases(pid, key, r["cases"]) | {"added": len(r["cases"]), "via": r["via"], "skipped": r["skipped"]}


@router.post("/api/qa/products/{pid}/tickets/{key}/cases/{cid}")
async def ticket_case(pid: str, key: str, cid: str, body: dict) -> dict:
    try:
        return tickets.update_case(pid, key, cid, body)
    except KeyError:
        raise HTTPException(404, "no such case")


@router.post("/api/qa/products/{pid}/tickets/{key}/runs")
async def ticket_run(pid: str, key: str, body: dict) -> dict:
    try:
        return tickets.start_run(pid, key, str(body.get("by") or "tester"), bool(body.get("include_mutating")))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/api/qa/products/{pid}/tickets/{key}/runs/{rid}/{cid}")
async def ticket_result(pid: str, key: str, rid: str, cid: str, body: dict) -> dict:
    try:
        return tickets.record(pid, key, rid, cid, str(body.get("result") or ""), str(body.get("note") or ""))
    except (ValueError, StopIteration) as exc:
        raise HTTPException(400, str(exc) or "no such run or case")


@router.get("/api/qa/products/{pid}/tickets/{key}/export")
async def ticket_export(pid: str, key: str) -> Response:
    """The ticket's test cases with the latest run's results, as a workbook a team can share."""
    import io

    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    t = _t(pid, key)
    last = (t["runs"] or [{}])[-1]
    res = {r["case"]: r for r in last.get("results", [])}
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = key
    head = ["ID", "Title", "Layer", "Type", "Priority", "Module", "Preconditions", "Steps", "Test data", "Expected", "Changes data", "Source", "Result", "Note"]
    ws.append(head)
    for c in t["cases"]:
        r = res.get(c["id"], {})
        ws.append([c["id"], c["title"], c.get("layer"), c.get("kind"), c.get("priority"), c.get("module"), "\n".join(c.get("preconditions") or []),
                   "\n".join(f"{i}. {s}" for i, s in enumerate(c.get("steps") or [], 1)), c.get("data"), "\n".join(c.get("expected") or []),
                   "yes" if c.get("mutating") else "", c.get("source"), (r.get("result") or "").upper(), r.get("note")])
    fill = {"PASS": "C6EFCE", "FAIL": "FFC7CE", "BLOCKED": "FFEB9C"}
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F2937")
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        if row[12].value in fill:
            row[12].fill = PatternFill("solid", fgColor=fill[row[12].value])
    for col, w in zip("ABCDEFGHIJKLMN", (14, 42, 7, 11, 8, 18, 30, 50, 24, 40, 9, 10, 10, 30)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{key}-test-cases.xlsx"'})


# ── logins entered in the Studio (memory only — see creds.py) ───────────────────────────
@router.get("/api/qa/login")
async def login_status() -> dict:
    return creds.status()


@router.post("/api/qa/login")
async def login(body: dict) -> dict:
    kind, user, secret = str(body.get("kind") or ""), str(body.get("user") or "").strip(), str(body.get("secret") or "")
    if kind not in creds.KINDS or not user or not secret:
        raise HTTPException(400, "enter both fields")
    if kind == "jira":
        try:
            who = await run_in_threadpool(jira.check, user, secret)
        except RuntimeError as exc:
            raise HTTPException(400, str(exc))
        creds.set("jira", user, secret)
        return creds.status() | {"who": who.get("name")}
    creds.set(kind, user, secret)
    return creds.status()


@router.post("/api/qa/logout")
async def logout(body: dict) -> dict:
    creds.clear(str(body.get("kind") or "") or None)
    return creds.status()


# ── Release Scope: paste a release → plan across products → live run ───────────────────
def _s(sid: str) -> dict:
    s = scope.load(sid)
    if not s:
        raise HTTPException(404, "no such scope")
    return s


@router.get("/api/qa/scopes")
async def scopes() -> dict:
    return {"scopes": scope.listing(), "jira": jira.configured()}


@router.post("/api/qa/scopes")
async def scope_create(body: dict) -> dict:
    try:
        s = scope.create(str(body.get("title") or ""), str(body.get("text") or ""))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    scope.analyse(s["id"])
    return s


@router.get("/api/qa/scopes/{sid}")
async def scope_get(sid: str) -> dict:
    s = _s(sid)
    return s | {"analysis": scope.status(sid)}


@router.post("/api/qa/scopes/{sid}/analyse")
async def scope_analyse(sid: str, body: dict) -> dict:
    _s(sid)
    return scope.analyse(sid, body.get("products") or None)


@router.post("/api/qa/scopes/{sid}/cases/{cid}")
async def scope_case(sid: str, cid: str, body: dict) -> dict:
    try:
        return scope.update_case(sid, cid, body)
    except StopIteration:
        raise HTTPException(404, "no such case")


@router.post("/api/qa/scopes/{sid}/upload")
async def scope_upload(sid: str, product: str, file: UploadFile = File(...)) -> dict:
    _s(sid)
    data = await file.read()
    try:
        r = await run_in_threadpool(sheets.parse, product, file.filename or "upload.xlsx", data, sid)
    except Exception as exc:                                # noqa: BLE001
        raise HTTPException(400, f"could not read that file: {exc}")
    if not r["cases"]:
        raise HTTPException(400, "no test cases found in that file")
    return scope.add_cases(sid, product, r["cases"]) | {"added": len(r["cases"])}


@router.post("/api/qa/scopes/{sid}/run")
async def scope_run(sid: str, body: dict, request: Request) -> dict:
    _s(sid)
    try:
        return await run_in_threadpool(scope.run, sid, [str(x) for x in body.get("cases") or []], bool(body.get("allow_mutating")), _who(request))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/qa/scopes/{sid}/export")
async def scope_export(sid: str) -> Response:
    import io

    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    s = _s(sid)
    last = (s.get("runs") or [{}])[-1].get("results") or {}
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    names = {p["id"]: p["name"] for p in sources.products()}
    fill = {"PASS": "C6EFCE", "FAIL": "FFC7CE", "BLOCKED": "FFEB9C"}
    for pid in scope.PRODUCTS:
        cs = [c for c in s["cases"] if c["product"] == pid]
        if not cs:
            continue
        ws = wb.create_sheet(names[pid][:30])
        ws.append(["ID", "Scope item", "Title", "Rule", "Type", "Priority", "Preconditions", "Steps", "Expected", "Run", "Changes data", "Result", "Runner's summary"])
        for c in cs:
            r = last.get(c["id"]) or {}
            ws.append([c["id"], c.get("item"), c["title"], c.get("rule"), c.get("kind"), c.get("priority"), "\n".join(c.get("preconditions") or []),
                       "\n".join(f"{i}. {x}" for i, x in enumerate(c.get("steps") or [], 1)), "\n".join(c.get("expected") or []),
                       c.get("run"), "yes" if c.get("mutating") else "", (r.get("verdict") or "").upper(), r.get("summary")])
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="1F2937")
        for row in ws.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(wrap_text=True, vertical="top")
            if row[11].value in fill:
                row[11].fill = PatternFill("solid", fgColor=fill[row[11].value])
        for col, w in zip("ABCDEFGHIJKLM", (10, 8, 40, 30, 10, 8, 28, 50, 40, 8, 8, 10, 40)):
            ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    name = re.sub(r"[^A-Za-z0-9]+", "-", s["title"]).strip("-") or "scope"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{name}-test-plan.xlsx"'})


# ── the live runner ────────────────────────────────────────────────────────────────────
@router.get("/api/qa/agent/runs")
async def agent_runs() -> dict:
    cur = agent.latest()
    return {"current": cur.view(10**9) if cur and cur.state in ("running", "waiting", "queued") else None, "past": agent.past()}


@router.get("/api/qa/agent/runs/{rid}")
async def agent_run(rid: str, since: int = 0) -> dict:
    r = agent.get(rid)
    if r:
        return r.view(since)
    d = agent.load(rid)
    if not d:
        raise HTTPException(404, "no such run")
    d["events"] = d["events"][since:]
    return d


@router.post("/api/qa/agent/runs/{rid}/answer")
async def agent_answer(rid: str, body: dict) -> dict:
    r = agent.get(rid)
    if not r:
        raise HTTPException(404, "that run is over")
    r.answer(str(body.get("text") or ""))
    return {"ok": True}


@router.post("/api/qa/agent/runs/{rid}/stop")
async def agent_stop(rid: str) -> dict:
    r = agent.get(rid)
    if r:
        r.stop.set()
        r.answer("")
    return {"ok": True}


@router.get("/api/qa/agent/runs/{rid}/shot/{name}")
async def agent_shot(rid: str, name: str) -> Response:
    if not re.fullmatch(r"[\w.-]+\.jpg", name) or not re.fullmatch(r"[\w-]+", rid):
        raise HTTPException(400, "bad name")
    f = agent.DATA / rid / name
    if not f.exists():
        raise HTTPException(404, "no such screenshot")
    return Response(f.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})


def _who(request: Request) -> str | None:
    """The signed-in tester (set by the sign-in gate in main.py; "local" when the Studio runs without one)."""
    u = (request.scope.get("state") or {}).get("user")
    return u["email"] if u else "local"


@router.get("/api/qa/live")
async def live(src: str = "device"):
    """The live screen as MJPEG (an <img> plays it): a run's browser or phone, or device:<id>."""
    import asyncio

    from fastapi.responses import StreamingResponse

    async def frames():
        last = None
        idle_until = time.time() + 600
        while time.time() < idle_until:
            if src.startswith("run:"):                     # run:<id>:<lane>
                _, rid, lane = src.split(":", 2)
                r = agent.get(rid)
                ln = (r.lanes.get(lane) if r else None) or {}
                jpg = devices.frame(ln["device"]) if ln.get("kind") == "android" and ln.get("device") else ln.get("frame")
            else:                                          # device:<where>:<serial>
                jpg = devices.frame(src.split(":", 1)[1]) if ":" in src else None
            if jpg and jpg is not last:
                last = jpg
                yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n"
            await asyncio.sleep(0.2)
    return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame")


# ── Android devices (on testers' laptops, through their phone helpers) ───────────────────
@router.get("/api/qa/devices")
async def device_status(request: Request) -> dict:
    st = await run_in_threadpool(devices.status, _who(request))
    st["apks"] = {p["id"]: apk_scan.meta(p["id"]) for p in sources.products() if p.get("kind") == "android"}
    return st


@router.post("/api/qa/devices/boot")
async def device_boot(body: dict) -> dict:
    try:
        return await run_in_threadpool(devices.boot, str(body.get("where") or ""), str(body.get("avd") or ""))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/api/qa/devices/downloads")
async def device_downloads() -> dict:
    return {"apks": await run_in_threadpool(devices.downloads)}


def _known_apk(f: str) -> bool:
    return f.endswith(".apk") and any(a["file"] == f for a in devices.downloads())


@router.post("/api/qa/devices/install")
async def device_install(body: dict) -> dict:
    f = str(body.get("file") or "")
    if not _known_apk(f):
        raise HTTPException(400, "no such APK")
    try:
        m = await run_in_threadpool(devices.install, str(body.get("device") or ""), body.get("product") or None, f)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    threading.Thread(target=graph.build, args=(m["product"],), kwargs={"force": True}, daemon=True).start()
    return m


@router.post("/api/qa/devices/upload")
async def device_upload(file: UploadFile = File(...)) -> dict:
    """Keep an APK in the Studio's library (then install it on any connected phone)."""
    if not (file.filename or "").endswith(".apk"):
        raise HTTPException(400, "that is not an .apk")
    devices.LIBRARY.mkdir(parents=True, exist_ok=True)
    dest = devices.LIBRARY / re.sub(r"[^\w.()-]+", "_", file.filename)
    with open(dest, "wb") as fh:
        while chunk := await file.read(1 << 20):
            fh.write(chunk)
    return {"file": str(dest), "name": dest.name}


@router.post("/api/qa/devices/control")
async def device_control(body: dict) -> dict:
    """The tester drives a screen by hand: tap (x, y as fractions of the picture), swipe, back, home, type, launch."""
    act, dev = body.get("action"), str(body.get("device") or "")
    try:
        if act == "tap":
            w, h = devices.size(dev)
            await run_in_threadpool(devices.tap, dev, float(body["fx"]) * w, float(body["fy"]) * h)
        elif act == "swipe":
            w, h = devices.size(dev)
            up = body.get("dir", "up") == "up"
            await run_in_threadpool(devices.swipe, dev, w / 2, h * (.7 if up else .3), w / 2, h * (.3 if up else .7))
        elif act in ("back", "home"):
            await run_in_threadpool(devices.key, dev, act)
        elif act == "type":
            await run_in_threadpool(devices.type_text, dev, str(body.get("text") or ""))
        elif act == "launch":
            d = devices.device(dev)
            pkg = devices.installed(d).get(str(body.get("product"))) if d else None
            if not pkg:
                raise HTTPException(400, "that app is not installed on this phone")
            await run_in_threadpool(devices.launch, dev, pkg, True)
        else:
            raise HTTPException(400, "unknown action")
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


@router.post("/api/qa/devices/wifi")
async def device_wifi(body: dict) -> dict:
    """Pair / connect a phone over Wi-Fi through a laptop, or move a USB phone to Wi-Fi."""
    try:
        out = await run_in_threadpool(devices.wifi, str(body.get("where") or ""), str(body.get("action") or ""),
                                      str(body.get("addr") or "").strip(), str(body.get("code") or "").strip(), str(body.get("serial") or ""))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "out": out}


# ── the phone helper (phone_helper.py on a tester's laptop) ──────────────────────────────
HELPER_FILE = Path(__file__).resolve().parent.parent / "helper" / "phone_helper.py"


@router.post("/api/qa/helper/pair")
async def helper_pair(request: Request) -> dict:
    who = _who(request)
    code = helpers.pair(who)
    base = str(request.base_url).rstrip("/")
    pin = os.environ.get("QA_CERT_PIN", "")
    cmd = f"python3 phone_helper.py {base} {code}" + (f" --pin {pin}" if pin else "")
    return {"code": code, "command": cmd, "download": f"{base}/helper/phone_helper.py", "owner": who}


@router.get("/helper/phone_helper.py")
async def helper_file() -> Response:
    return Response(HELPER_FILE.read_bytes(), media_type="text/x-python",
                    headers={"Content-Disposition": "attachment; filename=phone_helper.py"})


@router.post("/api/qa/helper/hello")
async def helper_hello(body: dict) -> dict:
    try:
        return helpers.hello(str(body.get("code") or ""), str(body.get("host") or "laptop"), str(body.get("os") or ""))
    except PermissionError as exc:
        raise HTTPException(403, str(exc))


@router.post("/api/qa/helper/poll")
async def helper_poll(body: dict, request: Request) -> dict:
    try:
        cmds = await run_in_threadpool(helpers.poll, request.headers.get("x-helper", ""), body)
    except PermissionError as exc:
        raise HTTPException(401, str(exc))
    for c in cmds:                                          # where to fetch an APK from
        if c["op"] == "install":
            c["url"] = f"/api/qa/helper/apk/{c['sha']}"
    return {"commands": cmds}


@router.post("/api/qa/helper/reply")
async def helper_reply(body: dict, request: Request) -> dict:
    try:
        helpers.reply(request.headers.get("x-helper", ""), str(body.get("id")), body)
    except PermissionError as exc:
        raise HTTPException(401, str(exc))
    return {"ok": True}


@router.get("/api/qa/helper/apk/{sha}")
async def helper_apk(sha: str, request: Request):
    from fastapi.responses import FileResponse
    try:
        helpers._by_token(request.headers.get("x-helper", ""))
    except PermissionError as exc:
        raise HTTPException(401, str(exc))
    f = helpers.APKS.get(sha)
    if not f:
        raise HTTPException(404, "no such APK")
    return FileResponse(f, media_type="application/vnd.android.package-archive")


