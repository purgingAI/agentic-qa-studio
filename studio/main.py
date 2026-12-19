"""OpenWallet Test Studio -- the localhost web application.

Run it with::

    .\\run.ps1 studio          (or)      python -m studio.main

Then open the URL it prints (127.0.0.1:8012 by default; STUDIO_PORT in .env)

Security posture: on a laptop this binds to 127.0.0.1 only. It reads and writes files inside
this repository and launches pytest against the configured OpenWallet environment. On the shared
server (deploy/run_server.sh) it serves HTTPS on the network only behind the sign-in gate
below (QA_AUTH_DIR) -- never expose it on a network interface without that gate.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from studio import guardrails, results
from studio.runner import manager
from studio.store import MODULES, PRIORITIES, STATUSES, TestCase, backend_info, store

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
TEMPLATES = Path(__file__).resolve().parent / "templates"
REPORTS = ROOT / "reports"

app = FastAPI(title="OpenWallet Test Studio", version="1.0.0", docs_url="/api/docs")
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


# ── sign-in gate (on the shared server) ───────────────────────────────────────────────
# QA_AUTH_DIR points at the Learn page's folder: the Studio accepts the Learn page's @example.com session cookie
# (cookies are per host, not per port), so whoever is signed in there is signed in here. Phone helpers do not
# have that cookie; they prove themselves with their own pairing code / token (brain/helpers.py).
_AUTH = None
if os.environ.get("QA_AUTH_DIR"):
    import importlib.util
    _spec = importlib.util.spec_from_file_location("learn_auth", os.path.join(os.environ["QA_AUTH_DIR"], "auth.py"))
    _AUTH = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_AUTH)
_OPEN = ("/api/qa/helper/hello", "/api/qa/helper/poll", "/api/qa/helper/reply", "/api/qa/helper/apk/", "/helper/phone_helper.py")
_SIGNIN_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>OpenWallet Test Studio</title><body style="font-family:system-ui;background:#f6f8fb;display:grid;place-items:center;height:100vh;margin:0">
<div style="background:#fff;padding:32px 36px;border-radius:14px;box-shadow:0 8px 30px #0001;max-width:420px">
<h2 style="margin-top:0">OpenWallet Test Studio</h2><p>Sign in with your @example.com email on the Learn page, then come back here.</p>
<p><a href="{login}" style="background:#2563eb;color:#fff;padding:10px 16px;border-radius:8px;text-decoration:none">Sign in</a>
&nbsp; <a href="" onclick="location.reload();return false">I have signed in</a></p></div></body>"""


class SignInGate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if _AUTH is None or scope["type"] not in ("http", "websocket") or scope["path"].startswith(_OPEN):
            return await self.app(scope, receive, send)
        token = None
        for k, v in scope.get("headers") or []:
            if k == b"cookie":
                for part in v.decode("latin-1").split(";"):
                    name, _, val = part.strip().partition("=")
                    if name == "lp_s":
                        token = val
        user = _AUTH.user_for(token) if token else None
        if user:
            scope.setdefault("state", {})["user"] = user
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 4401})
        api = scope["path"].startswith("/api/")
        body = b'{"detail":"sign in first"}' if api else _SIGNIN_PAGE.replace("{login}", os.environ.get("QA_LOGIN_URL", "/")).encode()
        await send({"type": "http.response.start", "status": 401 if api else 200,
                    "headers": [(b"content-type", b"application/json" if api else b"text/html; charset=utf-8"), (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})


app.add_middleware(SignInGate)


@app.get("/api/qa/me")
async def me(request: Request) -> dict:
    u = (request.scope.get("state") or {}).get("user")
    return {"email": u["email"], "name": u["name"]} if u else {"email": None, "name": None}

def _portal_login():
    from studio.brain import creds
    return creds.get("portal")


# product models: what's new, Jira tickets, test-case generation — /api/qa/… (screens live in index.html)
from studio.brain.api import router as qa_router  # noqa: E402
app.include_router(qa_router)


# --------------------------------------------------------------------- models


class TestCaseIn(BaseModel):
    name: str = Field(..., min_length=3, max_length=140)
    description: str = ""
    prompt: str = ""
    module: str = "Cross-cutting"
    priority: str = "P2"
    tags: list[str] = []
    author: str = ""
    requirement: str = ""
    preconditions: list[str] = []
    expected: list[str] = []


class TestCasePatch(BaseModel):
    name: str | None = None
    description: str | None = None
    prompt: str | None = None
    module: str | None = None
    priority: str | None = None
    tags: list[str] | None = None
    author: str | None = None
    requirement: str | None = None
    preconditions: list[str] | None = None
    expected: list[str] | None = None
    status: str | None = None


class RunIn(BaseModel):
    folders: list[str] = []
    #: "selenium" | "playwright" -- which engine executes the selected cases. The
    #: case list is the same either way; the engine decides which suite folder its
    #: keys are resolved against.
    engine: str = "selenium"
    headless: bool = False
    #: "fast" | "normal" | "presentation" -- how watchable the run should be.
    pace: str = "normal"
    slow_mo: int = 250
    screenshots: str = "always"
    markers: str = ""
    exitfirst: bool = False


class ScreenIn(BaseModel):
    prompt: str = ""


# ----------------------------------------------------------------------- page


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse((TEMPLATES / "index.html").read_text(encoding="utf-8"))


@app.get("/api/meta")
async def meta() -> dict[str, Any]:
    from framework.config import settings

    return {
        "modules": MODULES,
        "priorities": PRIORITIES,
        "statuses": STATUSES,
        "environment": {
            "env": settings.env_name,
            "base_url": settings.base_url,
            "api_url": settings.api_url,
            "browser": settings.browser,
            "headless": settings.headless,
            "slow_mo": settings.slow_mo_ms,
            "credentials_configured": bool(settings.username and settings.password) or bool(_portal_login()),
            "user": (_portal_login() or {}).get("user") or settings.username,
        },
        "busy": manager.is_busy(),
        "active_run": manager.active_id,
        "storage": backend_info(),
    }


@app.get("/api/health")
async def health() -> dict[str, Any]:
    """Backend and connection-pool state -- the first thing to check when something is off."""
    info: dict[str, Any] = {"storage": backend_info()}
    if backend_info()["is_database"]:
        from studio.db import healthcheck

        try:
            info["database"] = await asyncio.to_thread(healthcheck)
        except Exception as exc:
            info["database"] = {"connected": False, "error": str(exc)}
    return info


# ------------------------------------------------------------------ test cases


@app.get("/api/testcases")
async def list_testcases() -> dict[str, Any]:
    # Status is derived from the reports on disk rather than read from each testcase.yaml.
    # The yaml is only updated by runs launched from the Studio, so a command-line run left
    # the screen showing numbers that were simply wrong. See studio/results.py.
    cases = results.apply_to([c.to_dict() for c in store.list()])

    by_module: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for case in cases:
        by_module[case["module"]] = by_module.get(case["module"], 0) + 1
        by_status[case["status"]] = by_status.get(case["status"], 0) + 1

    latest = results.latest_results()
    return {
        "testcases": cases,
        "count": len(cases),
        "by_module": by_module,
        "by_status": by_status,
        "next_id": store.next_id(),
        "results_from": max((r.get("run_id") or "" for r in latest.values()), default=""),
    }


@app.get("/api/testcases/{folder:path}/code", response_class=PlainTextResponse)
async def get_code(folder: str) -> str:
    if store.get(folder) is None:
        raise HTTPException(404, f"No test case named {folder!r}")
    return store.code(folder) or "# No code generated yet."


@app.get("/api/testcases/{folder:path}")
async def get_testcase(folder: str) -> dict[str, Any]:
    case = store.get(folder)
    if case is None:
        raise HTTPException(404, f"No test case named {folder!r}")
    payload = case.to_dict()
    payload["code"] = store.code(folder)
    payload["assistant_prompt"] = guardrails.wrap_for_assistant(
        case.prompt, case.name, case.description
    )
    return payload


@app.post("/api/testcases", status_code=201)
async def create_testcase(body: TestCaseIn) -> dict[str, Any]:
    verdict = guardrails.screen(f"{body.name}\n{body.description}\n{body.prompt}")
    if not verdict.allowed:
        return JSONResponse(
            status_code=422,
            content={
                "error": "The prompt was rejected by the safety guardrails.",
                "guardrails": verdict.to_dict(),
            },
        )

    case = TestCase(
        id="",
        name=body.name.strip(),
        description=body.description.strip(),
        prompt=body.prompt.strip(),
        module=body.module,
        priority=body.priority,
        tags=body.tags,
        author=body.author.strip(),
        requirement=body.requirement.strip(),
        preconditions=body.preconditions,
        expected=body.expected,
    )
    try:
        created = store.create(case)
    except FileExistsError as exc:
        raise HTTPException(409, str(exc)) from exc

    return {"testcase": created.to_dict(), "guardrails": verdict.to_dict()}


@app.patch("/api/testcases/{folder:path}")
async def update_testcase(folder: str, body: TestCasePatch) -> dict[str, Any]:
    changes = {k: v for k, v in body.model_dump().items() if v is not None}
    if not changes:
        raise HTTPException(400, "Nothing to update")

    blob = " ".join(str(v) for k, v in changes.items() if k in ("name", "description", "prompt"))
    verdict = guardrails.screen(blob)
    if not verdict.allowed:
        return JSONResponse(
            status_code=422,
            content={
                "error": "The prompt was rejected by the safety guardrails.",
                "guardrails": verdict.to_dict(),
            },
        )
    try:
        updated = store.update(folder, changes)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"testcase": updated.to_dict(), "guardrails": verdict.to_dict()}


@app.delete("/api/testcases/{folder:path}")
async def delete_testcase(folder: str) -> dict[str, str]:
    if store.get(folder) is None:
        raise HTTPException(404, f"No test case named {folder!r}")
    store.delete(folder)
    return {"deleted": folder}


# ------------------------------------------------------------------ guardrails


@app.post("/api/guardrails/screen")
async def screen_prompt(body: ScreenIn) -> dict[str, Any]:
    """Live safety check used by the editor as the author types."""
    return guardrails.screen(body.prompt).to_dict()


@app.get("/api/guardrails/system-prompt", response_class=PlainTextResponse)
async def system_prompt() -> str:
    return guardrails.SYSTEM_PROMPT


# ------------------------------------------------------------------------ runs


@app.post("/api/runs")
async def start_run(body: RunIn) -> dict[str, Any]:
    from framework.config import settings

    if not (settings.username and settings.password) and not _portal_login():
        raise HTTPException(
            400,
            "Sign in to the Merchant Portal first (Login, bottom left).",
        )

    from studio.testcase import ENGINE_LABELS, engine_name

    engine = engine_name(body.engine)
    cases = store.list()

    # Runnable MEANS runnable by the engine that was asked for. A case with Selenium code
    # and no Playwright code is not a missing-code error when Playwright is selected, it
    # is simply not converted yet, and saying so is more useful than refusing the run.
    runnable = {c.folder for c in cases if engine in (c.engines or [])}
    requested = body.folders or sorted(runnable)

    unwritten = [f for f in requested if f not in runnable]
    if unwritten and not body.folders:
        requested = sorted(runnable)                 # run everything that does exist
        unwritten = []
    if unwritten:
        label = ENGINE_LABELS.get(engine, engine)
        raise HTTPException(
            400,
            f"These test cases have no {label} test yet: {', '.join(sorted(unwritten))}. "
            f"Either switch the engine, or ask the assistant to write them for {label}.",
        )
    if not requested:
        label = ENGINE_LABELS.get(engine, engine)
        raise HTTPException(400, f"No test case has been written for {label} yet.")

    try:
        run = await manager.start(
            requested,
            {
                "headless": body.headless,
                "slow_mo": body.slow_mo,
                "pace": body.pace,
                "screenshots": body.screenshots,
                "markers": body.markers,
                "exitfirst": body.exitfirst,
                "engine": engine,
            },
        )
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return run.to_dict()


@app.get("/api/runs")
async def list_runs() -> dict[str, Any]:
    return {"runs": manager.history(), "busy": manager.is_busy(), "active": manager.active_id}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, Any]:
    run = manager.get(run_id)
    if run is None:
        raise HTTPException(404, f"No run named {run_id!r}")
    return run.to_dict(include_lines=True)


@app.post("/api/runs/{run_id}/stop")
async def stop_run(run_id: str) -> dict[str, Any]:
    stopped = await manager.stop(run_id)
    if not stopped:
        raise HTTPException(409, "That run is not currently executing.")
    return {"stopped": run_id}


@app.websocket("/ws/runs/{run_id}")
async def run_socket(websocket: WebSocket, run_id: str) -> None:
    """Stream a run's output live.

    On connect we replay whatever has already happened, so a browser that joins late (or
    refreshes) still sees the full picture rather than starting mid-run.
    """
    await websocket.accept()
    run = manager.get(run_id)
    if run is None:
        await websocket.send_json({"type": "error", "message": f"Unknown run {run_id}"})
        await websocket.close()
        return

    queue = manager.subscribe(run_id)
    try:
        await websocket.send_json({"type": "snapshot", "run": run.to_dict(include_lines=True)})
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=20)
                await websocket.send_json(message)
                if message.get("type") == "finished":
                    break
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        manager.unsubscribe(run_id, queue)


# --------------------------------------------------------------------- reports


def _display_time(epoch: float | None) -> str:
    """Format an epoch on the server, in the test machine's own timezone."""
    from framework.reporting.html_report import _fmt_timestamp

    if not epoch:
        return ""
    try:
        return _fmt_timestamp(float(epoch))
    except (TypeError, ValueError):
        return ""


@app.get("/api/reports")
async def list_reports() -> dict[str, Any]:
    if not REPORTS.exists():
        return {"reports": []}
    items = []
    for folder in REPORTS.iterdir():
        if not folder.is_dir():
            continue
        report = folder / "report.json"
        if not report.exists():
            continue
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        html_file = folder / "report.html"
        # What this run actually covered. Runs recorded before this existed carry no such
        # field, so it is worked out from their tests -- the misleading history is the one
        # that already exists, and deleting it to fix the display would throw away runs
        # somebody may still need.
        suite = data.get("suite")
        if not suite:
            from framework.reporting.plugin import suite_of
            suite = suite_of(t.get("nodeid", "") for t in (data.get("tests") or []))
        from framework.reporting.plugin import SUITE_LABEL, SUITE_NOTE

        items.append(
            {
                "run_id": data.get("run_id", folder.name),
                "folder": folder.name,
                "suite": suite,
                "suite_label": data.get("suite_label") or SUITE_LABEL.get(suite, suite),
                "suite_note": data.get("suite_note") or SUITE_NOTE.get(suite, ""),
                "summary": data.get("summary", {}),
                "duration": data.get("duration"),
                "started_at": data.get("started_at"),
                "finished_at": data.get("finished_at"),
                # Formatted HERE, on the machine that ran the test, not in the browser.
                # A run time is a fact about the test machine; it must not change based on
                # who is looking at it. Letting the browser format the epoch made the table
                # render UTC while the run folder name said UTC+4 -- a four-hour lie.
                "started_at_display": _display_time(data.get("started_at")),
                "finished_at_display": _display_time(data.get("finished_at")),
                "environment": {"env": (data.get("environment") or {}).get("env", "")},
                "has_html": html_file.exists(),
                "has_pdf": (folder / "report.pdf").exists(),
                "size_kb": round(html_file.stat().st_size / 1024) if html_file.exists() else 0,
            }
        )

    # Sort by when the run actually started, which is the column the table displays.
    # Sorting by folder mtime (the previous behaviour) could disagree with the visible
    # dates, because writing a PDF or re-rendering the HTML updates the folder's mtime.
    items.sort(key=lambda r: r.get("started_at") or 0, reverse=True)
    return {"reports": items[:60], "total": len(items)}


def _report_dir(folder: str) -> Path:
    """Resolve a run folder, refusing anything that escapes reports/."""
    path = (REPORTS / folder).resolve()
    if not str(path).startswith(str(REPORTS.resolve())) or not path.is_dir():
        raise HTTPException(404, "Report not found")
    return path


def _refresh_if_stale(report_dir: Path) -> Path:
    """Re-render report.html from report.json when it predates the current template.

    Reports are written once, at the end of a run, so a template improvement would
    otherwise only reach runs executed afterwards. Because report.json holds everything
    needed to rebuild the page, old runs can simply be re-rendered on demand -- which is
    how they pick up things like the print stylesheet.
    """
    from framework.reporting.html_report import TEMPLATE_VERSION, render_from_json

    html_path = report_dir / "report.html"
    json_path = report_dir / "report.json"
    if not json_path.exists():
        return html_path

    version = -1
    if html_path.exists():
        try:
            head = html_path.read_text(encoding="utf-8")[:4000]
            match = re.search(r'name="p10-template-version"\s+content="(\d+)"', head)
            version = int(match.group(1)) if match else 0
        except (OSError, ValueError):
            version = -1

    if version < TEMPLATE_VERSION:
        html_path.write_text(render_from_json(json_path), encoding="utf-8")
    return html_path


@app.get("/reports/{folder}/report.html")
async def serve_report(folder: str) -> FileResponse:
    report_dir = _report_dir(folder)
    path = await asyncio.to_thread(_refresh_if_stale, report_dir)
    if not path.exists():
        raise HTTPException(404, "Report not found")
    # Explicitly inline: the browser must render this in the new tab, never download it.
    return FileResponse(
        path,
        media_type="text/html",
        headers={"Content-Disposition": "inline"},
    )


#: Serialises PDF generation. Each render starts a Chrome process, so letting several run
#: at once would fight for CPU and could exhaust memory on a laptop.
_pdf_lock = asyncio.Lock()


@app.get("/api/reports/{folder}/pdf")
async def download_report_pdf(folder: str, force: bool = False):
    """Render the report to PDF and return it as a download.

    ``asyncio.to_thread`` matters here. Rendering starts a browser and blocks for several
    seconds; running that directly inside this async handler would stall the event loop and
    freeze the entire Studio -- live run streaming included -- until it finished.
    """
    from studio.pdf import build_report_pdf

    report_dir = _report_dir(folder)
    if not (report_dir / "report.json").exists():
        raise HTTPException(404, "That run has no report.json to render from")

    async with _pdf_lock:
        try:
            # A hung Chrome must not hold the lock forever and block every later request.
            pdf_path = await asyncio.wait_for(
                asyncio.to_thread(build_report_pdf, report_dir, force), timeout=240
            )
        except asyncio.TimeoutError as exc:
            raise HTTPException(
                504, "Rendering the PDF took too long and was abandoned."
            ) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                500,
                f"Could not render the PDF: {exc}. This needs Google Chrome installed, "
                "which the test framework also requires.",
            ) from exc

    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        filename=f"openwallet-test-report-{folder}.pdf",
    )


@app.get("/api/reports/{folder}")
async def report_json(folder: str) -> dict[str, Any]:
    path = (REPORTS / folder / "report.json").resolve()
    if not str(path).startswith(str(REPORTS.resolve())) or not path.exists():
        raise HTTPException(404, "Report not found")
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------------------ main


def main() -> None:
    import uvicorn

    # The host and port come from Settings, which loads .env. They used to be read with a
    # bare os.getenv() here -- before .env had ever been loaded -- so the config file was
    # silently ignored and the hardcoded fallback always won.
    from framework.config import settings
    from studio.store import ACTIVE_BACKEND, BACKEND_REASON

    host, port = settings.studio_host, settings.studio_port

    print()
    print(f"  OpenWallet Test Studio  ->  http://{host}:{port}")
    print(f"  environment        :  {settings.env_name}  ({settings.base_url})")
    if ACTIVE_BACKEND == "mysql":
        print(f"  storage            :  MySQL {settings.db_name} "
              f"@ {settings.db_host}:{settings.db_port} (pool {settings.db_pool_size})")
    else:
        print("  storage            :  FILESYSTEM  <- MySQL was not reachable")
        print(f"                        {BACKEND_REASON}")
    print("  Ctrl+C to stop")
    print()

    ssl = {"ssl_certfile": os.environ["QA_SSL_CERT"], "ssl_keyfile": os.environ["QA_SSL_KEY"]} if os.environ.get("QA_SSL_CERT") else {}
    uvicorn.run(app, host=host, port=port, log_level="warning", **ssl)


if __name__ == "__main__":
    main()
