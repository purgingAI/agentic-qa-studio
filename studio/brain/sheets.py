"""Uploaded test cases (xlsx / csv) → the same case shape the generator produces.

Team sheets differ: a header can sit under a cover block, columns are named Sr_No / TC_Scenario / Test-Cases /
Test_Data / Expected_Result / … So each sheet is scanned for its header row (the first row where three or more
cells name known columns), columns are mapped by synonym, and every following row with a title or steps becomes
a case. A sheet with no recognisable header is handed to Claude to convert (and the cases say so).
"""
from __future__ import annotations

import csv
import io
import json
import re
import time

from . import graph, llm

SYN = {
    "ext_id": ["sr_no", "s. no", "s.no", "sno", "sr no", "sr. no", "tc id", "tc_id", "test case id", "id", "#", "case id"],
    "title": ["tc_scenario", "scenario", "test scenario", "title", "test case name", "summary", "name", "test case title"],
    "steps": ["test-cases", "test cases", "test steps", "steps", "procedure", "test case", "description", "action"],
    "data": ["test_data", "test data", "data", "input", "inputs"],
    "expected": ["expected_result", "expected result", "expected", "expected outcome", "expected behaviour", "expected behavior"],
    "priority": ["priority", "severity", "prio"],
    "module": ["module", "feature", "area", "component", "screen", "functionality"],
    "kind": ["tc_type", "type", "category", "test type"],
    "preconditions": ["pre-condition", "pre-conditions", "precondition", "preconditions", "pre-requisites", "prerequisites"],
    "prev_status": ["status", "result", "actual result", "actual"],
    "remarks": ["remarks", "comments", "notes", "openwallet remarks"],
}


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip().lower().replace("\n", " "))


def _header_map(row: list) -> dict[int, str]:
    used, out = set(), {}
    for i, cell in enumerate(row):
        h = _norm(cell)
        if not h:
            continue
        for field, names in SYN.items():
            if field not in used and (h in names or any(h.startswith(n) for n in names if len(n) > 4)):
                out[i] = field
                used.add(field)
                break
    return out


def _split(s: str) -> list[str]:
    s = str(s or "").strip()
    if not s:
        return []
    parts = [p.strip(" -•\t") for p in re.split(r"\n|(?:^|\s)\d+[.)]\s", s) if p.strip(" -•\t")]
    return parts or [s]


def _rows(name: str, data: bytes) -> list[tuple[str, list[list]]]:
    if name.lower().endswith((".csv", ".txt")):
        return [("csv", list(csv.reader(io.StringIO(data.decode("utf-8", "replace")))))]
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    return [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]


def parse(pid: str, name: str, data: bytes, key: str) -> dict:
    sheets, cases, skipped = _rows(name, data), [], []
    for title, rows in sheets:
        hdr_at, hmap = None, {}
        for i, r in enumerate(rows[:40]):
            m = _header_map(r)
            if len(m) >= 3 and ("title" in m.values() or "steps" in m.values()):
                hdr_at, hmap = i, m
                break
        if hdr_at is None:
            skipped.append(title)
            continue
        for r in rows[hdr_at + 1:]:
            rec = {f: r[i] for i, f in hmap.items() if i < len(r) and r[i] not in (None, "")}
            if not (rec.get("title") or rec.get("steps")):
                continue
            t = str(rec.get("title") or rec.get("steps"))[:200]
            kind = _norm(rec.get("kind"))
            cases.append({"title": t, "ext_id": str(rec.get("ext_id") or ""), "sheet": title,
                          "steps": _split(rec.get("steps")) if rec.get("title") else [], "expected": _split(rec.get("expected")),
                          "data": str(rec.get("data") or ""), "preconditions": _split(rec.get("preconditions")),
                          "priority": (str(rec.get("priority")).upper()[:2] if rec.get("priority") else "P2"),
                          "kind": "negative" if "neg" in kind else "positive" if "pos" in kind else "boundary" if "bound" in kind else "functional",
                          "module": str(rec.get("module") or ""), "prev_status": str(rec.get("prev_status") or ""), "notes": str(rec.get("remarks") or "")})
    via = "columns"
    if not cases and llm.available():
        cases, via = _with_claude(sheets), "claude"
    mods = {m["name"] for m in graph.build(pid)["modules"]}
    out = []
    for i, c in enumerate(cases, 1):
        text = " ".join([c["title"], *c.get("steps", []), *c.get("expected", []), c.get("module", "")]).lower()
        if c.get("module") not in mods:
            c["module"] = graph.module_for_path(text) if graph.module_for_path(text) != "Other" else (c.get("module") or "")
        c["layer"] = "BE" if re.search(r"\bapi\b|endpoint|status ?code|http \d|request|response|payload|\bjson\b", text) else "FE"
        c["run"] = "api" if c["layer"] == "BE" else "manual"
        c["mutating"] = bool(re.search(r"refund|payout|transfer|create|delete|update|approve|reject|pay\b", text))
        c.update(id=f"{key}-U{i:02d}", source="uploaded", file=name, status="accepted", created_at=time.time(), cites=[], verified=None)
        out.append(c)
    return {"cases": out, "via": via, "sheets": [s for s, _ in sheets], "skipped": skipped}


CONVERT = """Convert these spreadsheet rows (a QA team's test-case sheet) into test cases. Return JSON only:
{"cases":[{"title":"","steps":[""],"expected":[""],"data":"","preconditions":[""],"priority":"P1|P2|P3","kind":"positive|negative|boundary","module":"","ext_id":""}]}
Keep the team's own wording; do not invent cases that are not in the rows. Skip cover pages, notes and account lists."""


def _with_claude(sheets) -> list[dict]:
    text = []
    for title, rows in sheets:
        body = "\n".join(" | ".join(str(c) for c in r if c not in (None, "")) for r in rows[:150] if any(c not in (None, "") for c in r))
        text.append(f"SHEET {title}:\n{body[:9000]}")
    raw = llm.complete(CONVERT, "\n\n".join(text)[:30000], max_tokens=8000)
    try:
        cs = json.loads(raw[raw.index("{"): raw.rindex("}") + 1]).get("cases") or []
    except ValueError:
        return []
    for c in cs:
        c.setdefault("sheet", "converted")
        c["notes"] = "converted from the sheet by Claude — check against the original"
    return cs
