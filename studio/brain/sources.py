"""Git, read-only: every file of every branch, straight from git objects.

The model reads `git show <ref>:<path>` instead of checking branches out, so it can compare env/dev with
env/uat in one pass and never disturbs a developer's working copy. `fetch()` is the only network call
(it uses the machine's stored git credentials).
"""
from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from pathlib import Path

import yaml

PRODUCTS = Path(__file__).resolve().parent.parent / "products"


def products() -> list[dict]:
    out = []
    for f in PRODUCTS.glob("*/product.yaml"):
        p = yaml.safe_load(f.read_text(encoding="utf-8"))
        p["_dir"] = str(f.parent)
        out.append(p)
    return sorted(out, key=lambda p: (p.get("order", 9), p["id"]))


def product(pid: str) -> dict:
    for p in products():
        if p["id"] == pid:
            return p
    raise KeyError(pid)


def repo_path(spec: dict) -> str:
    """The repo on this machine. On the server QA_REPOS_DIR holds copies of them, by folder name."""
    path = os.path.expanduser(spec["repo"])
    if os.environ.get("QA_REPOS_DIR"):
        path = os.path.join(os.environ["QA_REPOS_DIR"], os.path.basename(path.rstrip("/")))
    return path


def _git(repo: str, *args: str, timeout: int = 60) -> str:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args[:3])}: {r.stderr.strip()[:300]}")
    return r.stdout


def fetch(repo: str) -> str:
    """Bring origin's branches up to date (no checkout, no merge)."""
    return _git(repo, "fetch", "--quiet", "--prune", "origin", timeout=300)


def sha(repo: str, ref: str) -> str:
    return _git(repo, "rev-parse", f"origin/{ref}").strip()


def files(repo: str, ref: str, under: str = "") -> list[str]:
    return [l for l in _git(repo, "ls-tree", "-r", "--name-only", f"origin/{ref}", *( [under] if under else [])).splitlines() if l]


@lru_cache(maxsize=20000)
def show(repo: str, commit: str, path: str) -> str:
    """File contents at a commit (cached by commit sha — a sha never changes)."""
    try:
        return _git(repo, "show", f"{commit}:{path}")
    except RuntimeError:
        return ""


def log(repo: str, rng: str, paths: list[str] | None = None, fmt: str = "%H%x1f%an%x1f%at%x1f%s") -> list[list[str]]:
    out = _git(repo, "log", f"--format={fmt}", rng, *(["--", *paths] if paths else []), timeout=120)
    return [l.split("\x1f") for l in out.splitlines() if l.strip()]


def changed(repo: str, rng: str, paths: list[str] | None = None) -> list[tuple[str, str, int, int]]:
    """(status, path, added, removed) for every file that differs across a range like origin/env/uat...origin/env/dev."""
    num = {}
    for l in _git(repo, "diff", "--numstat", rng, *(["--", *paths] if paths else []), timeout=120).splitlines():
        a, d, p = (l.split("\t") + ["", "", ""])[:3]
        num[p] = (int(a) if a.isdigit() else 0, int(d) if d.isdigit() else 0)
    out = []
    for l in _git(repo, "diff", "--name-status", rng, *(["--", *paths] if paths else []), timeout=120).splitlines():
        parts = l.split("\t")
        if len(parts) >= 2:
            p = parts[-1]
            out.append((parts[0][0], p, *num.get(p, (0, 0))))
    return out


def diff(repo: str, rng: str, path: str, limit: int = 12000) -> str:
    return _git(repo, "diff", "--unified=3", rng, "--", path, timeout=60)[:limit]


def has_fe_repo(p: dict) -> bool:
    """False for an app known only from its APK (no source repo to read)."""
    return p["fe"].get("kind", "angular") != "apk"


def fe_module(p: dict, path: str) -> str:
    """The tester module a front-end file belongs to, for either kind of front end."""
    if p["fe"].get("kind") == "flutter":
        from . import index_flutter
        return index_flutter.module_of(path)
    from . import index_fe
    return index_fe.module_of(path, p.get("modules", {}))
