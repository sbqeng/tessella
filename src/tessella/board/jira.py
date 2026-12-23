"""Jira as the board: the calls Tessella makes to Jira's REST API.

Filing an approved draft (linking the ticket already labelled for its failure instead of
filing it twice), checking whether a ticket still exists, reading a ticket's status, and
searching the project for possible duplicates. Read calls fail open: when Jira cannot be
reached they answer "nothing known" and the run goes on."""

from __future__ import annotations

import base64
import mimetypes
import re
from pathlib import Path

from tessella.board.port import Filed
from tessella.config import Jira
from tessella.models import Draft
from tessella.safety import net
from tessella.safety.fail_open import quietly


def _error_detail(r) -> str:
    """Jira's 400/403 body names the offending field(s). Surface it instead of a bare status."""
    try:
        data = r.json()
        parts = list(data.get("errorMessages", []))
        parts += [f"{k}: {v}" for k, v in (data.get("errors") or {}).items()]
        return "; ".join(parts) or r.text[:500]
    except ValueError:
        return r.text[:500]


def wiki(markdown: str) -> str:
    """Draft bodies are Markdown; Jira's v2 API reads wiki markup and would show the asterisks
    and code fences literally. Code blocks pass through untouched."""
    out, code = [], False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            out.append("{code}")
            code = not code
        elif code:
            out.append(line)
        else:
            line = re.sub(r"\*\*(.+?)\*\*", r"*\1*", line)
            line = re.sub(r"`([^`]+)`", r"{{\1}}", line)
            line = re.sub(r"^\d+\.\s+", "# ", line)
            out.append(re.sub(r"^-\s+", "* ", line))
    return "\n".join(out)


def auth_header(jira: Jira) -> str:
    """Atlassian Cloud: Basic auth with the account email + API token.
    Self-hosted Server/Data Center (no email set): a Bearer personal access token."""
    if jira.email:
        raw = base64.b64encode(f"{jira.email}:{jira.token}".encode()).decode()
        return f"Basic {raw}"
    return f"Bearer {jira.token}"


def label(signature: str) -> str:
    """The label every ticket for this failure carries, so it can be found again."""
    return f"tessella-{signature}"


def create_issue(jira: Jira, draft: Draft, allow: list[str]) -> tuple[str, str]:
    """Create a Jira bug from an approved draft. Returns (issue key, issue url).

    If an issue already carries this signature's dedup label (filed earlier, or by a
    teammate on another machine), link to it instead of creating a duplicate."""
    key, url, _linked = create_or_link(jira, draft, allow)
    return key, url


def _require_settings(jira: Jira) -> None:
    """Raise RuntimeError, saying what to set, when the site, project or token is missing."""
    missing = [n for n, v in (("jira.url", jira.url), ("jira.project", jira.project)) if not v]
    if missing:
        raise RuntimeError(f"Set {' and '.join(missing)} in tessella.yaml (project must be the "
                           "project KEY, e.g. KAN — not its display name).")
    if jira.token:
        return
    hint = ""
    if len(jira.token_env) > 40 or jira.token_env.startswith("ATATT"):
        hint = (" It looks like the API token itself was pasted into jira.token_env; "
                "token_env must be the NAME of an env var (e.g. JIRA_TOKEN).")
    raise RuntimeError(
        f"No Jira token: the environment variable named by jira.token_env "
        f"('{jira.token_env[:12]}…') is not set.{hint} "
        f"Set token_env to a name like JIRA_TOKEN, then `export JIRA_TOKEN=<your-api-token>`.")


def _rejection(jira: Jira, base: str, client, response) -> RuntimeError:
    """Why Jira refused the issue, with the project's issue types when the type was wrong."""
    detail = _error_detail(response)
    if "issuetype" in detail.lower():
        types = _issue_types(jira, base, client)
        if types:
            detail += (f". Project {jira.project}'s issue types are: {', '.join(types)}"
                       f" — set jira.issue_type to one of these (currently '{jira.issue_type}').")
    return RuntimeError(f"Jira rejected the issue ({response.status_code}): {detail}")


def _new_issue_key(jira: Jira, base: str, draft: Draft, allow: list[str]) -> str:
    """Create the issue, labelled for its failure, and return its key."""
    labels = ["tessella"] + ([label(draft.signature)] if draft.signature else [])
    payload = {"fields": {"project": {"key": jira.project}, "summary": draft.title,
                          "description": wiki(draft.body), "issuetype": {"name": jira.issue_type},
                          "labels": labels}}
    headers = {"Authorization": auth_header(jira), "Content-Type": "application/json",
               "Accept": "application/json"}
    with net.client(allow, timeout=20, headers=headers, follow_redirects=True) as client:
        response = client.post(f"{base}/rest/api/2/issue", json=payload)
        if response.status_code >= 400:
            raise _rejection(jira, base, client, response)
    try:
        return response.json()["key"]
    except ValueError:
        raise RuntimeError(
            f"Jira returned {response.status_code} but not JSON — jira.url is probably wrong. "
            f"It must be the site base only (https://your-site.atlassian.net), with no "
            f"/jira/... path. Body starts: {response.text[:200]!r}") from None


def create_or_link(jira: Jira, draft: Draft, allow: list[str]) -> tuple[str, str, bool]:
    """Like create_issue, but also says whether it linked to an existing ticket
    (True: a duplicate was avoided) or filed a new one (False)."""
    _require_settings(jira)
    existing = find_by_signature(jira, draft.signature, allow)
    if existing:
        return existing[0], existing[1], True
    base = jira.url.rstrip("/")
    key = _new_issue_key(jira, base, draft, allow)
    _attach(jira, base, key, draft.images, allow)
    return key, f"{base}/browse/{key}", False


def _attach(jira: Jira, base: str, key: str, images: list[str], allow: list[str]) -> None:
    """Upload the draft's screenshots to the created issue. Best-effort: a failed or
    missing file is skipped, never undoing an issue that was already created."""
    files = [Path(p) for p in images]
    files = [p for p in files if p.is_file()]
    if not files:
        return
    # Multipart upload needs its own client: no application/json Content-Type, and Jira
    # requires the X-Atlassian-Token: no-check header for attachment endpoints.
    headers = {"Authorization": auth_header(jira), "X-Atlassian-Token": "no-check"}
    with net.client(allow, timeout=30, headers=headers) as client:
        for path in files:
            quietly(f"attaching {path.name} to {key}",
                    lambda path=path: _upload(client, f"{base}/rest/api/2/issue/{key}/attachments", path), None)


def _upload(client, url: str, path: Path) -> None:
    """Upload one file as an attachment; raises when Jira refuses it or cannot be reached."""
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    with path.open("rb") as file:
        client.post(url, files={"file": (path.name, file, content_type)}).raise_for_status()


def _issue_types(jira: Jira, base: str, c) -> list[str]:
    """The issue type names available in the project, for a helpful error message."""
    try:
        r = c.get(f"{base}/rest/api/2/project/{jira.project}")
        if r.status_code >= 400:
            return []
        return [t["name"] for t in r.json().get("issueTypes", [])]
    except (*net.NETWORK_ERRORS, ValueError, KeyError):
        return []


def issue_exists(jira: Jira, key: str, allow: list[str]) -> bool:
    """Does this issue still exist in Jira? False only on a hard 404 (deleted). Any other
    outcome — 2xx, auth error, 5xx, network — returns True so we never re-file on doubt."""
    base = jira.url.rstrip("/")
    headers = {"Authorization": auth_header(jira), "Accept": "application/json"}
    with net.client(allow, timeout=15, headers=headers, follow_redirects=True) as c:
        r = c.get(f"{base}/rest/api/2/issue/{key}", params={"fields": "key"})
        return r.status_code != 404


def find_by_signature(jira: Jira, signature: str, allow: list[str]) -> tuple[str, str] | None:
    """Find an issue already labelled for this signature. Returns (key, url) or None.
    Any error returns None (fail open: the caller proceeds to create)."""
    if not signature:
        return None
    base = jira.url.rstrip("/")
    headers = {"Authorization": auth_header(jira), "Accept": "application/json"}
    jql = f'project = "{jira.project}" AND labels = "{label(signature)}"'
    try:
        with net.client(allow, timeout=15, headers=headers, follow_redirects=True) as c:
            # /rest/api/3/search/jql is the current endpoint; /rest/api/2/search is deprecated.
            r = c.get(f"{base}/rest/api/3/search/jql",
                      params={"jql": jql, "fields": "key", "maxResults": 1})
            if r.status_code >= 400:
                return None
            issues = r.json().get("issues", [])
    except (*net.NETWORK_ERRORS, ValueError):
        return None
    if not issues:
        return None
    key = issues[0]["key"]
    return key, f"{base}/browse/{key}"


def ticket_status(jira: Jira, key: str, allow: list[str]) -> dict | None:
    """What Jira says about one ticket: status, resolution and dates. Read-only.

    Returns None on any problem (not configured, no token, network, 404, bad JSON): the caller
    leaves what it already knew, so a flaky board never erases a recorded outcome."""
    if not (jira.url and jira.token):
        return None
    base = jira.url.rstrip("/")
    headers = {"Authorization": auth_header(jira), "Accept": "application/json"}
    try:
        with net.client(allow, timeout=15, headers=headers, follow_redirects=True) as c:
            r = c.get(f"{base}/rest/api/2/issue/{key}",
                      params={"fields": "status,resolution,created,resolutiondate"})
            if r.status_code >= 400:
                return None
            fields = r.json().get("fields", {})
    except (*net.NETWORK_ERRORS, ValueError):
        return None
    status = fields.get("status") or {}
    resolution = fields.get("resolution") or {}
    return {"status": status.get("name"),
            "category": (status.get("statusCategory") or {}).get("key"),
            "resolution": resolution.get("name"),
            "created": fields.get("created"), "resolved": fields.get("resolutiondate")}


def search_text(jira: Jira, words: list[str], allow: list[str], limit: int = 20) -> list[dict]:
    """Issues in the project whose text mentions any of these words, newest first. Read-only.

    Returns [{key, summary, status, url}]. Any problem (not configured, no token, network,
    4xx/5xx, bad JSON) returns [] — a missed duplicate costs a reviewer a look, never a run."""
    words = [w for w in words if w.isalnum()]  # JQL text search: plain words only, no quoting
    if not words:
        return []
    return search(jira, f'text ~ "{" OR ".join(words)}"', allow, limit)


def search_tessella(jira: Jira, allow: list[str], limit: int = 100) -> list[dict]:
    """Every issue Tessella filed in the project (they all carry the `tessella` label), so
    duplicate search scores them all, whatever Jira's text index makes of their wording."""
    return search(jira, 'labels = "tessella"', allow, limit)


def search(jira: Jira, clause: str, allow: list[str], limit: int = 20) -> list[dict]:
    """Issues in the project matching a JQL clause, newest first. Read-only, fails open ([])."""
    if not (jira.url and jira.project and jira.token):
        return []
    base = jira.url.rstrip("/")
    headers = {"Authorization": auth_header(jira), "Accept": "application/json"}
    jql = f'project = "{jira.project}" AND {clause} ORDER BY updated DESC'
    try:
        with net.client(allow, timeout=15, headers=headers, follow_redirects=True) as c:
            r = c.get(f"{base}/rest/api/3/search/jql",
                      params={"jql": jql, "fields": "summary,status", "maxResults": limit})
            if r.status_code >= 400:
                return []
            issues = r.json().get("issues", [])
    except (*net.NETWORK_ERRORS, ValueError):
        return []
    out = []
    for i in issues:
        fields = i.get("fields") or {}
        out.append({"key": i["key"], "summary": fields.get("summary") or "",
                    "status": (fields.get("status") or {}).get("name"),
                    "url": f"{base}/browse/{i['key']}"})
    return out


class JiraBoard:
    """The Jira project as a `ports.Board`."""

    name = "jira"

    def __init__(self, jira: Jira, allow: list[str]):
        self._jira, self._allow = jira, allow

    def can_file(self) -> bool:
        """Are the site and the project set?"""
        return bool(self._jira.url and self._jira.project)

    def can_read(self) -> bool:
        """Can the board be asked about tickets: site, project and a token?"""
        return self.can_file() and bool(self._jira.token)

    def file(self, draft: Draft) -> Filed:
        """File the draft, or link the ticket already labelled for its failure."""
        return Filed(*create_or_link(self._jira, draft, self._allow))

    def exists(self, key: str) -> bool:
        """False only when Jira says the ticket is gone (404)."""
        return issue_exists(self._jira, key, self._allow)

    def find(self, signature: str) -> Filed | None:
        """The ticket labelled for this failure, as a link to it, or None."""
        found = find_by_signature(self._jira, signature, self._allow)
        return Filed(*found, linked=True) if found else None
