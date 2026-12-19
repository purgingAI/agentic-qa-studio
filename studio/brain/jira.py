"""Jira tickets: read one from a pasted link (REST API v3), or take pasted text when there is no API access.

.env: JIRA_URL, JIRA_EMAIL, JIRA_API_TOKEN (an Atlassian API token — Atlassian Cloud refuses passwords).
A ticket becomes: key, summary, type, status, priority, description + acceptance criteria as plain text
(Atlassian Document Format flattened), comments, sub-tasks, linked tickets and attachment names.
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request

KEY = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]{1,9}-\d{1,7})(?!\d)")


BASE = os.environ.get("JIRA_URL", "https://your-org.atlassian.net").rstrip("/")


def configured() -> bool:
    from . import creds
    return creds.get("jira") is not None


def keys_in(text: str) -> list[str]:
    """Every ticket key in pasted text — links (…/browse/QA-195, …?selectedIssue=QA-195) or bare keys."""
    return list(dict.fromkeys(KEY.findall(text or "")))


def _get(path: str, login: dict | None = None) -> dict:
    from . import creds
    login = login or creds.get("jira")
    if not login:
        raise RuntimeError("connect Jira first (Jira Tickets → Connect Jira)")
    url = BASE + path
    auth = base64.b64encode(f"{login['user']}:{login['secret']}".encode()).decode()
    req = urllib.request.Request(url, headers={"Authorization": f"Basic {auth}", "Accept": "application/json"})
    try:
        return json.loads(urllib.request.urlopen(req, timeout=25).read())
    except urllib.error.HTTPError as e:
        raise RuntimeError({401: "Jira refused that email / API token",
                            403: "this Jira account cannot see that ticket", 404: "no such ticket (or no permission to see it)"}.get(e.code, f"Jira answered HTTP {e.code}"))


def adf_text(node) -> str:
    """Atlassian Document Format → readable text (paragraphs, lists, headings, tables, code)."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_text(n) for n in node)
    t, kids = node.get("type"), node.get("content") or []
    if t == "text":
        return node.get("text", "")
    if t in ("hardBreak",):
        return "\n"
    if t == "mention":
        return "@" + (node.get("attrs") or {}).get("text", "").lstrip("@")
    if t in ("inlineCard", "blockCard"):
        return (node.get("attrs") or {}).get("url", "")
    inner = "".join(adf_text(k) for k in kids)
    if t == "heading":
        return "\n" + "#" * (node.get("attrs") or {}).get("level", 2) + " " + inner + "\n"
    if t == "listItem":
        return "- " + inner.strip() + "\n"
    if t in ("paragraph", "codeBlock", "blockquote", "panel"):
        return inner + "\n"
    if t == "tableRow":
        return " | ".join(adf_text(k).strip() for k in kids) + "\n"
    return inner


def fetch(key: str) -> dict:
    d = _get(f"/rest/api/3/issue/{key}?fields=summary,description,issuetype,status,priority,assignee,reporter,labels,"
             "components,fixVersions,subtasks,issuelinks,attachment,comment,parent,created,updated&expand=renderedFields")
    f = d["fields"]
    desc = adf_text(f.get("description")).strip()
    ac = ""
    m = re.search(r"(?is)(acceptance criteria|acceptance|AC)\s*:?\s*\n(.+)", desc)
    if m:
        ac = m.group(2).strip()[:4000]
    return {"key": d["key"], "source": "jira", "url": BASE + "/browse/" + d["key"],
            "summary": f.get("summary") or "", "type": (f.get("issuetype") or {}).get("name"), "status": (f.get("status") or {}).get("name"),
            "priority": (f.get("priority") or {}).get("name"), "assignee": (f.get("assignee") or {}).get("displayName"),
            "reporter": (f.get("reporter") or {}).get("displayName"), "labels": f.get("labels") or [],
            "components": [c.get("name") for c in f.get("components") or []], "parent": (f.get("parent") or {}).get("key"),
            "description": desc[:12000], "acceptance": ac,
            "comments": [{"by": (c.get("author") or {}).get("displayName"), "text": adf_text(c.get("body")).strip()[:1500]}
                         for c in ((f.get("comment") or {}).get("comments") or [])[-8:]],
            "subtasks": [{"key": s["key"], "summary": s["fields"]["summary"], "status": s["fields"]["status"]["name"]} for s in f.get("subtasks") or []],
            "links": [{"type": l["type"]["outward" if "outwardIssue" in l else "inward"], "key": (l.get("outwardIssue") or l.get("inwardIssue"))["key"],
                       "summary": (l.get("outwardIssue") or l.get("inwardIssue"))["fields"]["summary"]} for l in f.get("issuelinks") or []],
            "attachments": [a.get("filename") for a in f.get("attachment") or []], "created": f.get("created"), "updated": f.get("updated")}


def from_paste(key: str, text: str) -> dict:
    """No API access: the tester pasted the ticket's text."""
    lines = [l for l in (text or "").strip().splitlines() if l.strip()]
    first = re.sub(rf"^\s*{re.escape(key)}\s*[:\-–—]?\s*", "", lines[0]) if lines else key
    if len(first) > 140:                                    # a summary, not the whole paste
        first = first[:140].rsplit(" ", 1)[0] + "…"
    return {"key": key, "source": "pasted", "url": BASE + "/browse/" + key,
            "summary": first or key, "type": None, "status": None, "priority": None, "description": text[:12000],
            "acceptance": "", "comments": [], "subtasks": [], "links": [], "attachments": [], "labels": [], "components": []}


def check(email: str, token: str) -> dict:
    """Is this login accepted by Jira? Returns who it is."""
    me = _get("/rest/api/3/myself", {"user": email, "secret": token})
    return {"name": me.get("displayName"), "email": me.get("emailAddress")}


def confluence(page_id: str) -> dict:
    """A Confluence page (the BRD) as plain text — same Atlassian site and login as Jira."""
    d = _get(f"/wiki/rest/api/content/{page_id}?expand=body.storage,version,space")
    html = ((d.get("body") or {}).get("storage") or {}).get("value", "")
    text = re.sub(r"</(p|li|h\d|tr|div)>", "\n", html)
    text = re.sub(r"<(td|th)[^>]*>", " | ", text)
    text = re.sub(r"<[^>]+>", "", text)
    import html as _h
    text = re.sub(r"\n{3,}", "\n\n", _h.unescape(text)).strip()
    return {"id": page_id, "title": d.get("title"), "space": (d.get("space") or {}).get("name"),
            "version": (d.get("version") or {}).get("number"), "url": BASE + f"/wiki/pages/viewpage.action?pageId={page_id}",
            "text": text[:40000]}
