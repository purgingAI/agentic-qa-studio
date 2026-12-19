"""Test run orchestration.

Studio never imports pytest and runs it in-process. It launches pytest as a *subprocess*
and streams its output. Three reasons:

* A crashed or hung test cannot take the web server down with it.
* Every run starts from a clean interpreter, so no state leaks between runs.
* Cancelling a run is just killing a process.

Live updates work because the pytest plugin prints structured ``##STUDIO## {...}`` lines
alongside its normal human output. We read stdout line by line, parse those events, and
fan everything out to any connected WebSocket. The browser gets a real-time view without
having to scrape pytest's text format.

Concurrency: one run at a time, deliberately. The browser window is visible on the user's
screen -- two runs would fight over focus and produce confusing screenshots. Additional
requests are rejected with a clear message rather than silently queued.
"""
from __future__ import annotations

import asyncio
import json
import shlex
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
EVENT_PREFIX = "##STUDIO##"
MAX_BUFFER_LINES = 4000


@dataclass
class Run:
    id: str
    folders: list[str]
    status: str = "queued"          # queued | running | passed | failed | cancelled | error
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    command: str = ""
    lines: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    report_path: str = ""
    exit_code: int | None = None
    options: dict = field(default_factory=dict)

    def to_dict(self, include_lines: bool = False) -> dict[str, Any]:
        data = {
            "id": self.id,
            "folders": self.folders,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration": round((self.finished_at or time.time()) - self.started_at, 1),
            "command": self.command,
            "summary": self.summary,
            "report_path": self.report_path,
            "exit_code": self.exit_code,
            "options": self.options,
            "line_count": len(self.lines),
        }
        if include_lines:
            data["lines"] = self.lines
            data["events"] = self.events
        return data


class RunManager:
    def __init__(self) -> None:
        self.runs: dict[str, Run] = {}
        self.active_id: str | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._subscribers: dict[str, list[asyncio.Queue]] = {}
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------- subscriptions

    def subscribe(self, run_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subscribers.setdefault(run_id, []).append(queue)
        return queue

    def unsubscribe(self, run_id: str, queue: asyncio.Queue) -> None:
        listeners = self._subscribers.get(run_id, [])
        if queue in listeners:
            listeners.remove(queue)
        if not listeners:
            self._subscribers.pop(run_id, None)

    def _publish(self, run_id: str, message: dict) -> None:
        for queue in list(self._subscribers.get(run_id, [])):
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                pass

    # ------------------------------------------------------------------ state

    def is_busy(self) -> bool:
        return self.active_id is not None and self.runs.get(self.active_id, Run("", [])).status == "running"

    def get(self, run_id: str) -> Run | None:
        return self.runs.get(run_id)

    def history(self, limit: int = 40) -> list[dict]:
        ordered = sorted(self.runs.values(), key=lambda r: r.started_at, reverse=True)
        return [r.to_dict() for r in ordered[:limit]]

    # -------------------------------------------------------------- launching

    def _build_command(self, folders: list[str], run_id: str, options: dict) -> list[str]:
        """Turn a selection of case folders into a pytest command for one engine.

        A case is one case whichever engine runs it, and both suites use the same folder
        key, so choosing an engine is choosing which root those keys are resolved
        against. Folders with no test under that root are dropped rather than passed to
        pytest, which would abort the whole run with a collection error over one case
        that simply has not been converted yet.
        """
        from studio.testcase import engine_name, suite_root

        engine = engine_name(options.get("engine"))
        root = suite_root(engine)
        root_name = root.name

        if folders:
            runnable = [f for f in folders
                        if (root / f).is_dir() and any((root / f).glob("test_*.py"))]
            targets = [f"{root_name}/{f}" for f in runnable]
        else:
            targets = [root_name]

        if not targets:
            raise RuntimeError(
                f"None of the selected test cases have been written for {engine} yet, "
                f"so there is nothing to run. Selected: {sorted(folders)}. Switch the "
                "engine, or pick cases that carry that engine badge."
            )
        cmd = [sys.executable, "-u", "-m", "pytest", *targets, "--run-id", run_id, "--color=no"]

        if options.get("screenshots") in ("always", "on-failure", "never"):
            cmd += ["--screenshots", options["screenshots"]]
        if options.get("markers"):
            cmd += ["-m", options["markers"]]
        if options.get("verbose", True):
            cmd.append("-v")
        if options.get("exitfirst"):
            cmd.append("-x")
        return cmd

    async def start(self, folders: list[str], options: dict | None = None) -> Run:
        async with self._lock:
            if self.is_busy():
                raise RuntimeError(
                    "A run is already in progress. Only one run executes at a time because "
                    "the browser window is shared. Wait for it to finish, or stop it."
                )

            options = options or {}
            run_id = time.strftime("%Y-%m-%d_%H-%M-%S") + "_" + uuid.uuid4().hex[:4]
            run = Run(id=run_id, folders=folders, options=options)
            cmd = self._build_command(folders, run_id, options)
            run.command = " ".join(shlex.quote(c) for c in cmd)
            self.runs[run_id] = run
            self.active_id = run_id

        env = _child_env(options)
        try:
            self._process = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(ROOT),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                # Linux / macOS: its own process group, so Stop can end pytest AND every Chrome it
                # started in one call (Windows uses taskkill /T for the same thing, below)
                start_new_session=sys.platform != "win32",
            )
        except Exception as exc:
            run.status = "error"
            run.finished_at = time.time()
            self._append(run, f"Failed to launch pytest: {exc}", stream="error")
            self.active_id = None
            raise

        run.status = "running"
        self._publish(run_id, {"type": "status", "run": run.to_dict()})
        asyncio.create_task(self._pump(run))
        return run

    async def _pump(self, run: Run) -> None:
        assert self._process is not None
        process = self._process
        try:
            while True:
                raw = await process.stdout.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                # An event can arrive glued to the tail of pytest's own output, because
                # pytest writes progress markers like "PASSED [100%]" without a newline.
                # Splitting on the marker recovers the event either way.
                if EVENT_PREFIX in text:
                    head, _, tail = text.partition(EVENT_PREFIX)
                    if head.strip():
                        self._append(run, head.rstrip())
                    self._handle_event(run, tail.strip())
                else:
                    self._append(run, text)
            await process.wait()
            run.exit_code = process.returncode
        except Exception as exc:
            run.exit_code = -1
            self._append(run, f"Runner error: {exc}", stream="error")
        finally:
            run.finished_at = time.time()
            if run.status == "cancelled":
                pass
            elif run.exit_code == 0:
                run.status = "passed"
            else:
                failed = run.summary.get("failed", 0) + run.summary.get("error", 0)
                run.status = "failed" if failed or run.exit_code == 1 else "error"
            self._record_outcomes(run)
            self.active_id = None
            self._process = None
            self._publish(run.id, {"type": "finished", "run": run.to_dict()})

    @staticmethod
    def _record_outcomes(run: Run) -> None:
        """Fold each test's outcome back into its testcase.yaml status.

        Without this the Studio's status badges would sit on 'generated' forever and the
        Passing / Broken counters would never move -- the run would be invisible to
        anyone who did not watch it happen.
        """
        outcomes: dict[str, str] = {}
        for event in run.events:
            if event.get("event") != "test_finished":
                continue
            nodeid = event.get("nodeid") or ""
            # The store keys a case by "module/case" (store_fs._key), e.g.
            # "store_list/TC_010_assign_popup_lists_managers". Taking only parts[-2] gave
            # the leaf, so _safe_folder resolved a path that does not exist and every
            # result was silently dropped -- which is why no testcase.yaml has ever carried
            # a last_run_at. Both segments are needed.
            parts = nodeid.split("::", 1)[0].split("/")
            if len(parts) >= 3:
                outcomes["/".join(parts[-3:-1])] = event.get("outcome", "")
            elif len(parts) >= 2:
                outcomes[parts[-2]] = event.get("outcome", "")
        if not outcomes:
            return
        try:
            from studio.store import store

            store.mark_results(outcomes)
        except Exception as exc:  # never let bookkeeping break a finished run
            print(f"[runner] could not record outcomes: {exc}")

    def _append(self, run: Run, text: str, stream: str = "out") -> None:
        entry = {"t": round(time.time() - run.started_at, 2), "text": text, "stream": stream}
        run.lines.append(entry)
        if len(run.lines) > MAX_BUFFER_LINES:
            del run.lines[: len(run.lines) - MAX_BUFFER_LINES]
        self._publish(run.id, {"type": "line", **entry})

    def _handle_event(self, run: Run, payload: str) -> None:
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            return
        run.events.append(event)

        kind = event.get("event")
        if kind == "run_finished":
            run.summary = event.get("summary", {}) or {}
            run.report_path = event.get("report", "")
        elif kind == "test_finished":
            run.summary.setdefault("completed", 0)
            run.summary["completed"] += 1

        self._publish(run.id, {"type": "event", "event": event})

    # ------------------------------------------------------------- cancelling

    async def stop(self, run_id: str) -> bool:
        run = self.runs.get(run_id)
        if not run or run.status != "running" or self._process is None:
            return False
        run.status = "cancelled"
        self._append(run, "-- run stopped by user --", stream="error")
        # Kill the whole process TREE, not just pytest.
        #
        # Killing pytest alone leaves Chrome running, because a terminated process never
        # gets to run its fixture teardown -- the code that calls browser.quit(). That
        # orphaned window keeps holding the merchant's session, so the NEXT run logs in as
        # a second device and the portal answers with "Logout due to duplicated login from
        # other devices". Stopping a run was quietly poisoning the run after it.
        #
        # chromedriver is a child of pytest and Chrome is a child of chromedriver, so the
        # tree is exactly the right unit to kill.
        await self._kill_tree(self._process)
        return True

    @staticmethod
    async def _kill_tree(process) -> None:
        """End a process and everything it started."""
        pid = getattr(process, "pid", None)
        if pid is None:
            return

        if sys.platform == "win32":
            try:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill", "/F", "/T", "/PID", str(pid),
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(killer.wait(), timeout=10)
            except Exception:
                pass    # fall through to the plain terminate below

        if sys.platform != "win32":
            import os
            import signal
            try:
                pgid = os.getpgid(pid)
                os.killpg(pgid, signal.SIGTERM)             # pytest, Playwright's driver and every Chrome
                try:
                    await asyncio.wait_for(process.wait(), timeout=8)
                except asyncio.TimeoutError:
                    pass
                os.killpg(pgid, signal.SIGKILL)             # anything that ignored the polite request
            except (ProcessLookupError, PermissionError):
                pass

        try:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=8)
            except asyncio.TimeoutError:
                process.kill()
        except ProcessLookupError:
            pass


def _child_env(options: dict) -> dict:
    """Environment for the pytest subprocess.

    Runtime toggles from the UI (headless, pacing) are passed as environment variables so
    the child's Settings picks them up without us rewriting .env.
    """
    import os

    env = os.environ.copy()
    if "headless" in options:
        env["P10_HEADLESS"] = "true" if options["headless"] else "false"
    if options.get("slow_mo") is not None:
        env["P10_SLOW_MO"] = str(int(options["slow_mo"]))
    # Pace decides the on-screen rhythm. Only set when chosen, because its presence is what
    # tells the framework to prefer it over the standing P10_SLOW_MO default in .env.
    if options.get("pace"):
        env["P10_PACE"] = str(options["pace"])
    from studio.brain import creds                    # a login entered in the Studio wins over .env
    portal = creds.get("portal")
    if portal:
        env["P10_USER"], env["P10_PASS"] = portal["user"], portal["secret"]
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


manager = RunManager()
