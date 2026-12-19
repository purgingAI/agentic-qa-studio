"""Claude, for reasoning over what the model retrieved and for the live runner's eyes. Two ways in:

  a Claude Code session  `claude -p` on this machine (no tools, no plugins, nothing persisted), authenticated by the
                         token from `claude setup-token` (QA_CLAUDE_TOKEN_FILE; on the server the Agent Studio's
                         data/claude_token) or the machine's own Claude login. Used first, for everything.
  the Anthropic API      ANTHROPIC_API_KEY in .env — only when no session is available (or QA_LLM=api).
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

MODEL = os.environ.get("QA_MODEL", "claude-sonnet-5-5")
FAST = os.environ.get("QA_FAST_MODEL", "claude-haiku-5-5")
CLI = os.environ.get("QA_CLAUDE_CLI") or shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")
TOKEN_FILE = os.environ.get("QA_CLAUDE_TOKEN_FILE") or str(Path(__file__).resolve().parent.parent.parent / "data" / "claude_token")
_slots = threading.Semaphore(int(os.environ.get("QA_CLI_CONCURRENCY", "4")))   # parallel lanes each think at once


def key() -> str | None:
    return os.environ.get("ANTHROPIC_API_KEY") or None


def _token() -> str | None:
    try:
        t = Path(TOKEN_FILE).read_text(encoding="utf-8").strip()
        return t if len(t) > 20 else None
    except OSError:
        return None


def session_ok() -> bool:
    if os.environ.get("QA_LLM", "session") != "session" or not (CLI and os.path.exists(CLI)):
        return False
    return bool(_token() or os.path.exists(os.path.expanduser("~/.claude/.credentials.json")))


def available() -> bool:
    return session_ok() or bool(key())


def status() -> dict:
    return {"session": session_ok(), "auth": "token" if _token() else "login" if session_ok() else None, "api_key": bool(key())}


def _cli(system: str, content: list[dict] | str, model: str, timeout: int = 180) -> str:
    """One turn with a Claude Code session. content: plain text, or message blocks (images + text) via stream-json."""
    env = dict(os.environ)
    tok = _token()
    if tok:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = tok
    env.pop("ANTHROPIC_API_KEY", None)                       # the session's own auth, never the API key
    base = [CLI, "-p", "--model", model, "--system-prompt", system, "--tools", "", "--no-session-persistence",
            "--strict-mcp-config", "--disable-slash-commands"]
    if isinstance(content, str):
        args, stdin = base + ["--output-format", "json"], content
    else:
        args = base + ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
        stdin = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
    with _slots:
        p = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout, env=env, cwd="/tmp")
    out = None
    for line in p.stdout.splitlines() if not isinstance(content, str) else [p.stdout]:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "result" or "result" in d:
            out = d
    if not out:
        raise RuntimeError(f"claude session: {(p.stderr or p.stdout)[:200]}")
    if out.get("is_error"):
        raise RuntimeError(f"claude session: {str(out.get('result'))[:200]}")
    return str(out.get("result") or "")


def _api(payload: dict, timeout: int = 120) -> dict:
    if not key():
        raise RuntimeError("no Claude session on this machine and no ANTHROPIC_API_KEY in .env")
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(payload).encode(), headers={
        "x-api-key": key(), "anthropic-version": "2023-06-01", "content-type": "application/json"})
    for attempt in range(3):
        try:
            return json.loads(urllib.request.urlopen(req, timeout=timeout).read())
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 529) and attempt < 2:
                time.sleep(3 * (attempt + 1))
                continue
            raise RuntimeError(f"Claude: {exc.code} {exc.read()[:200]!r}")
    return {}


def complete(system: str, prompt: str, max_tokens: int = 1500, model: str | None = None) -> str:
    if session_ok():
        try:
            return _cli(system, prompt, model or MODEL)
        except Exception:                                   # noqa: BLE001 — fall back to the API if there is a key
            if not key():
                raise
    r = _api({"model": model or MODEL, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": prompt}]})
    return "".join(b.get("text", "") for b in r.get("content", []))


def see(system: str, text: str, jpeg: bytes | None = None, max_tokens: int = 900, model: str | None = None, tool: dict | None = None) -> str:
    """One look at a screen: a screenshot plus the question, answered in text (the live runner's eyes).
    tool: the answer's JSON shape. The API gets it as a tool; a session gets it as an instruction (the runner
    reads the JSON out of the text either way)."""
    content = []
    for img in (jpeg if isinstance(jpeg, list) else [jpeg] if jpeg else []):   # several screens: earlier ones first
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(img).decode()}})
    content.append({"type": "text", "text": text})
    if session_ok():
        sys_ = system
        if tool:
            sys_ += ("\n\nANSWER FORMAT: reply with ONE JSON object only (no prose, no code fences) — the input of the tool "
                     f"`{tool['name']}`: {tool.get('description', '')}\nJSON schema: {json.dumps(tool['input_schema'])}")
        try:
            return _cli(sys_, content, model or MODEL, timeout=120)
        except Exception:                                   # noqa: BLE001
            if not key():
                raise
    payload = {"model": model or MODEL, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": content}]}
    if tool:                                                # a tool call keeps the answer well-formed JSON (the model is told to always call it)
        payload |= {"tools": [tool], "tool_choice": {"type": "auto"}}
    r = _api(payload, timeout=90)
    for b in r.get("content", []):
        if b.get("type") == "tool_use":
            return json.dumps(b.get("input") or {})
    return "".join(b.get("text", "") for b in r.get("content", []))
