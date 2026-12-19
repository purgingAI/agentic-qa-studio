"""Index the Spring back end: every endpoint the portal can call, and the rules behind it.

Per module (MerchantPortal, UserManagement, …) at one commit:
  context path  server.servlet.context-path from application.yml (/merchant-portal …)
  endpoints     class @RequestMapping + method @Get/Post/Put/Delete/PatchMapping → METHOD /context/class/method,
                with the Java method, its @RequestParam / @PathVariable names and @RequestBody type
  validations   bean-validation rules on request DTOs (@NotNull, @NotBlank, @Size, @Pattern, @Min, @Max, @Email…)
                with their messages — the negative test cases write themselves from these
  errors        messages thrown by the module's services (what a tester should see when a rule fails)
"""
from __future__ import annotations

import re

from . import sources

_CTX = re.compile(r"context-path:\s*([/\w-]+)")
_CLASS_MAP = re.compile(r"@RequestMapping\s*\(\s*(?:value\s*=\s*|path\s*=\s*)?\{?\s*\"([^\"]*)\"")
_METHOD_MAP = re.compile(r"@(Get|Post|Put|Delete|Patch|Request)Mapping\s*(\(([^)]*)\))?")
_MAP_PATH = re.compile(r"(?:value\s*=\s*|path\s*=\s*)?\{?\s*\"([^\"]*)\"")
_REQ_METHOD = re.compile(r"RequestMethod\.(\w+)")
_SIG = re.compile(r"(?:public|protected)\s+[\w<>?,\s\[\]]+?\s+(\w+)\s*\(([^)]*(?:\([^)]*\)[^)]*)*)\)", re.S)
_PARAM = re.compile(r"@(RequestParam|PathVariable|RequestHeader)\s*(?:\(([^)]*)\))?\s*(?:final\s+)?[\w<>?,\[\]]+\s+(\w+)")
_BODY = re.compile(r"@RequestBody\s*(?:@Valid\s*|@Validated\s*)?(?:final\s+)?([\w<>?,]+)\s+\w+")
_VALID = re.compile(r"@(NotNull|NotBlank|NotEmpty|Size|Pattern|Min|Max|Email|Positive|PositiveOrZero|Digits|DecimalMin|DecimalMax|Past|Future|Valid)\b(\([^)]*\))?")
_FIELD = re.compile(r"(?:private|protected|public)\s+[\w<>?,\[\]\s]+?\s+(\w+)\s*(?:=[^;]*)?;")
_MSG = re.compile(r"message\s*=\s*\"([^\"]+)\"")
_THROW = re.compile(r"throw\s+new\s+(\w+)\s*\(\s*(?:[\w.]+\s*,\s*)?\"([^\"]{6,160})\"")


def _join(*parts: str) -> str:
    p = "/" + "/".join(x.strip("/") for x in parts if x and x.strip("/"))
    return re.sub(r"\{[^}]*\}", "{}", p)


def index(p: dict, ref: str) -> dict:
    be = p["be"]
    repo = sources.repo_path(be)
    commit = sources.sha(repo, ref)
    out = {"ref": ref, "commit": commit, "modules": [], "endpoints": [], "dtos": {}, "errors": []}
    for mod in be["modules"]:
        files = sources.files(repo, ref, mod)
        java = [f for f in files if f.endswith(".java") and "/src/main/" in f]
        ymls = [f for f in files if re.search(r"src/main/resources/application[^/]*\.ya?ml$", f)]
        ctx = ""
        for y in ymls:
            m = _CTX.search(sources.show(repo, commit, y))
            if m:
                ctx = m.group(1)
                break
        n_ep = 0
        dto_src = {f.rsplit("/", 1)[-1][:-5]: f for f in java}
        for f in java:
            src = sources.show(repo, commit, f)
            if "Controller" not in src or "Mapping" not in src:
                if "throw new" in src and ("/service/" in f.lower() or "Service" in f):
                    for m in _THROW.finditer(src):
                        out["errors"].append({"module": mod, "exception": m.group(1), "message": m.group(2), "file": f})
                continue
            cls_at = src.find(" class ")
            cm = _CLASS_MAP.search(src[:cls_at if cls_at > 0 else len(src)])
            base = cm.group(1) if cm else ""
            body = src[cls_at:] if cls_at > 0 else src
            for m in _METHOD_MAP.finditer(body):
                kind, args = m.group(1), m.group(3) or ""
                if kind == "Request":
                    rm = _REQ_METHOD.search(args)
                    http = rm.group(1).upper() if rm else "ANY"
                else:
                    http = kind.upper()
                pm = _MAP_PATH.search(args)
                sub = pm.group(1) if pm else ""
                sig = _SIG.search(body, m.end())
                if not sig or sig.start() - m.end() > 600:
                    continue
                name, params = sig.group(1), sig.group(2)
                bm = _BODY.search(params)
                body_type = re.sub(r"<.*", "", bm.group(1)) if bm else None
                line = src.count("\n", 0, cls_at + m.start()) + 1
                out["endpoints"].append({
                    "method": http, "path": _join(ctx, base, sub), "module": mod, "controller": f.rsplit("/", 1)[-1][:-5],
                    "java": name, "file": f, "line": line,
                    "params": [{"in": k, "name": n} for k, _, n in _PARAM.findall(params)], "body": body_type})
                n_ep += 1
                if body_type and body_type in dto_src and body_type not in out["dtos"]:
                    out["dtos"][body_type] = _dto(sources.show(repo, commit, dto_src[body_type]), dto_src[body_type])
        out["modules"].append({"name": mod, "context": ctx, "java_files": len(java), "endpoints": n_ep})
    return out


def _dto(src: str, file: str) -> dict:
    """Fields of a request DTO with the validation annotations just above each one."""
    fields = []
    pending: list[str] = []
    for line in src.splitlines():
        s = line.strip()
        if s.startswith("@"):
            for m in _VALID.finditer(s):
                rule = m.group(1) + (m.group(2) or "")
                pending.append(rule)
            continue
        fm = _FIELD.match(s)
        if fm and "(" not in s.split("=")[0]:
            msgs = [x for r in pending for x in _MSG.findall(r)]
            fields.append({"name": fm.group(1), "rules": [re.sub(r",?\s*message\s*=\s*\"[^\"]*\"", "", r) for r in pending], "messages": msgs})
            pending = []
        elif s and not s.startswith(("//", "*", "/*")):
            pending = []
    return {"file": file, "fields": fields}
