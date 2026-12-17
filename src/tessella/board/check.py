"""`tessella doctor --board`: can approving a draft actually file it? Read-only: signs in,
finds the project or repo, checks the issue type and the duplicate search. Files nothing."""

from __future__ import annotations

from dataclasses import dataclass

from tessella.board.duplicates import jira_duplicates
from tessella.board.jira import auth_header, find_by_signature, search_text
from tessella.config import Settings
from tessella.memory.store import Store
from tessella.safety import net


@dataclass
class Check:
    """The result of one check: passed, failed, or a note (None)."""

    name: str
    ok: bool | None  # None: a note, not a failure
    message: str


def _get(url: str, headers: dict, allow: list[str], **params):
    """A GET to the board through the allowlist, following redirects."""
    with net.client(allow, timeout=15, headers=headers, follow_redirects=True) as c:
        return c.get(url, params=params or None)


def _jira_setup_problem(settings: Settings) -> Check | None:
    """What is missing before Jira can be asked at all: the site and project, the token, or the
    site on the allowlist. None when nothing is."""
    jira_settings = settings.jira
    if not (jira_settings.url and jira_settings.project):
        return Check("config", False, "set jira.url and jira.project")
    if not jira_settings.token:
        return Check("token", False, f"the env var {jira_settings.token_env} is not set")
    if not net.is_allowed(jira_settings.url, settings.network.allow):
        return Check("network", False, f"add {jira_settings.url.split('//')[-1].rstrip('/')} to network.allow")
    return None


def _issue_type_checks(jira_settings, project: dict) -> list[Check]:
    """Whether the configured issue type exists in the project, and the numeric ids the drafts
    page needs."""
    types = [t["name"] for t in project.get("issueTypes", [])]
    if jira_settings.issue_type not in types:
        return [Check("issue type", False, f"'{jira_settings.issue_type}' is not one of: {', '.join(types)}")]
    type_id = next(t["id"] for t in project["issueTypes"] if t["name"] == jira_settings.issue_type)
    return [Check("issue type", True, jira_settings.issue_type),
            Check("ids for the drafts page", None,
                  f"jira.project_id: \"{project.get('id')}\", jira.issue_type_id: \"{type_id}\" "
                  "(or the JIRA_PROJECT_ID and JIRA_ISSUE_TYPE_ID variables in CI)")]


def _sign_in_and_project(settings: Settings) -> tuple[list[Check], bool]:
    """Sign in, then look the project up. Returns the checks, and whether every one passed."""
    jira_settings, allow = settings.jira, settings.network.allow
    base = jira_settings.url.rstrip("/")
    headers = {"Authorization": auth_header(jira_settings), "Accept": "application/json"}
    response = _get(f"{base}/rest/api/2/myself", headers, allow)
    if response.status_code >= 400:
        hint = " (Cloud needs jira.email plus an API token)" if response.status_code == 401 else ""
        return [Check("sign-in", False, f"Jira answered {response.status_code}{hint}")], False
    who = response.json()
    out = [Check("sign-in", True, f"as {who.get('displayName') or who.get('name')}")]
    response = _get(f"{base}/rest/api/2/project/{jira_settings.project}", headers, allow)
    if response.status_code >= 400:
        out.append(Check("project", False, f"project {jira_settings.project} not found or not visible "
                                           f"({response.status_code}); use the project KEY"))
        return out, False
    out.append(Check("project", True, jira_settings.project))
    return out + _issue_type_checks(jira_settings, response.json()), True


def jira(settings: Settings) -> list[Check]:
    """Can Tessella file to this Jira: settings, token, network, sign-in, project and issue type?"""
    problem = _jira_setup_problem(settings)
    if problem:
        return [problem]
    try:
        out, reached = _sign_in_and_project(settings)
    except (*net.NETWORK_ERRORS, ValueError) as exc:
        return [Check("connection", False, str(exc)[:200])]
    if not reached:
        return out
    found = search_text(settings.jira, ["tessella"], settings.network.allow, limit=5)
    out.append(Check("duplicate search", None, "search works; finds "
                     + ", ".join(i["key"] for i in found) if found else
                     "search returned nothing (fine on a new board; a failed search also "
                     "returns nothing)"))
    return out


def github(settings: Settings) -> list[Check]:
    """Can Tessella file to this GitHub repository: settings, token, network and access?"""
    github_settings = settings.github
    if not github_settings.repo:
        return [Check("config", False, "set github.repo (owner/repo)")]
    if not github_settings.token:
        return [Check("token", False, f"the env var {github_settings.token_env} is not set")]
    api = "https://api.github.com"
    if not net.is_allowed(api, settings.network.allow):
        return [Check("network", False, "add api.github.com to network.allow")]
    headers = {"Authorization": f"Bearer {github_settings.token}", "Accept": "application/vnd.github+json"}
    try:
        r = _get(f"{api}/repos/{github_settings.repo}", headers, settings.network.allow)
        if r.status_code >= 400:
            return [Check("repo", False, f"GitHub answered {r.status_code} for {github_settings.repo}")]
        repo = r.json()
    except (*net.NETWORK_ERRORS, ValueError) as exc:
        return [Check("connection", False, str(exc)[:200])]
    out = [Check("repo", True, repo.get("full_name", github_settings.repo))]
    if not repo.get("has_issues", True):
        out.append(Check("issues", False, "issues are turned off for this repo"))
    out.append(Check("permission", None, "creating an issue needs a token with Issues: write "
                                         "(fine-grained) or the repo scope (classic)"))
    return out


def filed(settings: Settings) -> list[Check]:
    """For every ticket the store says was filed: would approving that failure again link
    back to it (its signature label), and does duplicate search list it for the failure?"""
    out = []
    seen: set[str] = set()
    for case, d in Store(settings.storage.path).recent_decisions(limit=200):
        if d.board != "jira" or not d.ticket_key or d.ticket_key in seen:
            continue
        seen.add(d.ticket_key)
        hit = find_by_signature(settings.jira, case.signature, settings.network.allow)
        if hit and hit[0] == d.ticket_key:
            out.append(Check(f"{d.ticket_key} link-back", True,
                             f"approving {case.signature[:8]} again links to it"))
        else:
            got = hit[0] if hit else "nothing"
            out.append(Check(f"{d.ticket_key} link-back", False,
                             f"the label tessella-{case.signature} finds {got}: approving "
                             "again would file a new ticket"))
        if case.draft is None:
            continue
        keys = [i["key"] for i in jira_duplicates(case, settings, use_model=False)]
        out.append(Check(f"{d.ticket_key} duplicate search", d.ticket_key in keys,
                         f"lists {', '.join(keys) or 'nothing'}"))
    return out


def _jira_and_filed(settings: Settings) -> list[Check]:
    """The Jira checks and, when they all pass, the checks on tickets Tessella filed there."""
    checks = jira(settings)
    if all(c.ok is not False for c in checks):
        checks += filed(settings)
    return checks


# The checks for each board `board:` can name.
_CHECKS = {"jira": _jira_and_filed, "github": github}


def check(settings: Settings) -> list[Check]:
    """Every check for the configured board (`tessella doctor --board`). Files nothing."""
    checks_for = _CHECKS.get(settings.board or "")
    if checks_for is None:
        return [Check("board", False, "set board: jira or board: github")]
    return checks_for(settings)
