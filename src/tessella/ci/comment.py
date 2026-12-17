"""One short PR/MR comment per run: clusters, verdicts, link to the review queue.

Posted to the pull request (GitHub Actions) or merge request (GitLab CI) the job runs for,
through net.client, with a CI token from the environment. Each run edits Tessella's earlier
comment instead of adding another. Posting is best-effort: it never fails the build."""

from __future__ import annotations

import base64
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote, urlsplit

from tessella import board
from tessella.collect import allure
from tessella.models import Case, Category
from tessella.safety import net

# Hidden in the rendered comment; finds Tessella's own comment on the next run.
MARKER = "<!-- tessella-ci-summary -->"
_ACTIONABLE = (Category.product_bug, Category.test_bug, Category.flaky)


# Where this action's docs live, linked when a runner has no model.
_HOW_TO_ADD_A_MODEL = "https://github.com/sbqeng/tessella#running-in-ci"
_ROWS, _DETAILS = 50, 15  # a comment has a size limit, and a broken build has many failures
_KINDS = (  # (pattern in the error, plain name), first match wins
    (r"time(d)?[ -]?out", "Timeout"),
    (r"connection (refused|reset)|econnrefused|connecterror|name or service not known", "Connection"),
    (r"\b5\d\d\b.*(status|error|server)|(status|server error).*\b5\d\d\b", "Server error (5xx)"),
    (r"\b4\d\d\b.*(status|error|client)|(status|client error).*\b4\d\d\b", "Client error (4xx)"),
    (r"locator|selector|strict mode|element", "Page element"),
    (r"assert|expected|!=", "Assertion"),
)


# What untrusted text must not do in a comment: a cell border, HTML, a link or image, a mention.
_INERT = (("|", "\\|"), ("<", "&lt;"), ("[", "\\["), ("]", "\\]"), ("@", "@\u200b"))


def _one_line(text: str, limit: int = 160) -> str:
    """Text squeezed onto one line and made inert, cut at `limit` characters. Test titles and
    model text are untrusted: they must not break the table, add HTML, links or images, or
    notify anyone with an @mention."""
    line = " ".join((text or "").split())
    for raw, inert in _INERT:
        line = line.replace(raw, inert)
    return line if len(line) <= limit else line[:limit - 1] + "…"


def kind(message: str) -> str:
    """What sort of failure this is, from the error text alone. No model involved."""
    for pattern, name in _KINDS:
        if re.search(pattern, message or "", re.IGNORECASE):
            return name
    return "Error"


def _seen(history: tuple[int, int] | None) -> str:
    """'new', or how many of the earlier runs had this same failure."""
    if not history or not history[1]:
        return "first run here"
    seen, runs = history
    return f"{seen} of last {runs} runs" if seen else "new"


@dataclass
class _BoardView:
    """What the board says about the run's clusters: each one's note, which are already
    filed, which are decided, and the headline and note above the table."""

    notes: dict[str, str] = field(default_factory=dict)
    on_board: set[str] = field(default_factory=set)
    decided: set[str] = field(default_factory=set)
    headline: str | None = None
    note: str | None = None


def _board_view(result, cases: list[Case]) -> _BoardView:
    """The board's view of a finished triage, or an empty one when there is no result."""
    if result is None:
        return _BoardView()
    rows = board.classify(result)
    view = _BoardView(notes={r.signature: r.note for r in rows},
                      on_board={r.signature for r in rows if r.status == board.Status.on_board},
                      decided={r.signature for r in rows if r.status == board.Status.decided},
                      headline=board.headline(result, rows))
    if result.out_of_time:
        view.note = f"Time limit reached: {result.out_of_time} failure(s) were not judged."
    elif not result.used_model and cases:
        view.note = "This runner has no model, so failures are grouped but not judged."
    return view


def _verdict_cell(lead: Case, filed: bool) -> tuple[str, str]:
    """The verdict column and the category for one cluster."""
    if filed:
        return "already filed", "filed"
    if lead.verdict:
        return f"{lead.verdict.category} ({lead.verdict.confidence:.0%})", str(lead.verdict.category)
    return f"{kind(lead.message)}, not judged", "none"


def _board_note(lead: Case, view: _BoardView, result) -> str:
    """What the board column says for one cluster."""
    note = view.notes.get(lead.signature, "new draft" if lead.draft else "not filed")
    if not lead.verdict and result is not None and lead.signature not in view.on_board:
        checked = getattr(result, "board_checked", False)
        return "no ticket for this failure yet" if checked else "board not checked"
    return note


def _row(members: list[Case], view: _BoardView, result) -> dict:
    """One cluster as a row of the digest: its verdict, cause, board status and ticket fields."""
    lead, draft = members[0], members[0].draft
    past = getattr(result, "decisions", {}).get(lead.signature) if result is not None else None
    history = getattr(result, "history", {}) if result is not None else {}
    verdict, category = _verdict_cell(lead, lead.signature in view.on_board)
    cause = lead.verdict.root_cause if lead.verdict else lead.message
    if draft and draft.possible_duplicates:
        cause += f" Possible duplicate of {', '.join(draft.possible_duplicates)}."
    return {
        "ticket_key": getattr(past, "ticket_key", None), "ticket_url": getattr(past, "ticket_url", None),
        "allure_uid": allure_uid(lead), "case_id": lead.id,
        "open": lead.signature not in view.on_board and lead.signature not in view.decided,
        "title": lead.title, "tests": [c.title for c in members], "verdict": verdict,
        "category": category, "cause": cause, "board": _board_note(lead, view, result),
        "seen": _seen(history.get(lead.signature)),
        "actual": draft.actual_result if draft else "", "expected": draft.expected_result if draft else "",
        "fix": draft.suggested_fix if draft else "", "checked_fix": draft.patch_status if draft else ""}


def digest(cases: list[Case], queue_url: str | None = None, result=None) -> dict:
    """What the run found, as plain data: the comment and the email are both drawn from it,
    and it can be saved so they can be sent after the reports are uploaded."""
    view = _board_view(result, cases)
    clusters: dict[str, list[Case]] = {}
    for case in cases:
        clusters.setdefault(case.signature or case.id, []).append(case)
    history = getattr(result, "history", {}) if result is not None else {}
    return {
        "headline": view.headline, "note": view.note, "queue_url": queue_url,
        "counts": dict(Counter(str(c.verdict.category) if c.verdict else "not judged"
                               for c in cases).most_common()),
        "show_seen": any(runs for _, runs in history.values()),
        "more": max(0, len(clusters) - _ROWS),
        "drafted": sum(1 for m in clusters.values()
                       if m[0].draft and m[0].verdict and m[0].verdict.category in _ACTIONABLE),
        "rows": [_row(members, view, result) for members in list(clusters.values())[:_ROWS]],
    }


def allure_uid(case: Case) -> str | None:
    """This test's id in the Allure report it was read from, for a link straight to it."""
    for ev in case.evidence:
        ref = (ev.ref or "").replace("\\", "/")
        if ev.kind == "report" and "/test-cases/" in ref and ref.endswith(".json"):
            return ref.rsplit("/", 1)[1][:-5]
    return None


def allure_uids(single_file: str | None) -> dict[str, str]:
    """Each test's name with its id inside a single-file Allure report. Allure gives every test a
    new id each time it generates a report, so the id has to come from the very file being
    linked."""
    if not single_file or not Path(single_file).is_file():
        return {}
    out: dict[str, str] = {}
    text = Path(single_file).read_text(encoding="utf-8", errors="replace")
    for uid, blob in re.findall(r"d\('data/test-cases/([0-9a-f]+)\.json','([A-Za-z0-9+/=]+)'\)", text):
        try:
            data = json.loads(base64.b64decode(blob))
        except ValueError:
            continue
        name = allure.test_title(data)
        if name and (name not in out or data.get("status") in ("failed", "broken")):
            out[name] = uid
    return out


def add_allure_links(findings: dict, allure: str | None, uids: dict[str, str] | None = None) -> None:
    """Point each failure at its test in the run's Allure report (a single-file report)."""
    for row in findings["rows"]:
        uid = (uids or {}).get(row["title"]) or (None if uids else row.get("allure_uid"))
        if allure and uid:
            row["allure"] = f"{allure}#testresult/{uid}"


def draft_url(row: dict, drafts: str | None) -> str | None:
    """This failure on the run's page of ticket drafts."""
    return f"{drafts}#case-{row['case_id']}" if drafts and row.get("open") else None


def _detail(row: dict, drafts: str | None = None) -> list[str]:
    """A folded block for a drafted bug or a failure that hit several tests."""
    tests = row["tests"]
    if not row["actual"] and len(tests) == 1:
        return []
    out = [f"<details><summary>{_one_line(row['title'], 90)}</summary>", ""]
    reads = [f"[{name}]({url})" for name, url in (("Open draft", draft_url(row, drafts)),
                                                   ("Open in Allure", row.get("allure"))) if url]
    if reads:
        out += [" · ".join(reads), ""]
    if row["actual"]:
        out += [f"**Actual:** {_one_line(row['actual'], 300)}", "",
                f"**Expected:** {_one_line(row['expected'], 300)}", "",
                f"**Suggested fix:** {_one_line(row['fix'], 300)}", ""]
        if row["checked_fix"]:
            out += [f"**Checked fix:** {_one_line(row['checked_fix'], 200)}", ""]
    if len(tests) > 1:
        out += [f"**{len(tests)} tests fail this way:**", ""]
        out += [f"- {_one_line(t, 120)}" for t in tests[:20]]
        if len(tests) > 20:
            out.append(f"- and {len(tests) - 20} more")
        out.append("")
    return [*out, "</details>", ""]


def _intro(findings: dict, run_link: str | None, links: list[tuple[str, str]]) -> list[str]:
    """The comment's opening: the headline, a note, the report links and how to review."""
    lines = [MARKER, "### Tessella run summary", ""]
    if findings["headline"]:
        lines += [f"**{findings['headline']}**", ""]
    if findings["note"]:
        more = f" [Add a model to CI]({_HOW_TO_ADD_A_MODEL})." if "no model" in findings["note"] else ""
        lines += [f"_{findings['note']}{more}_", ""]
    reports = [*links, *([("CI run", run_link)] if run_link else [])]
    if reports:
        lines += ["**Reports:** " + " · ".join(f"[{name}]({url})" for name, url in reports), ""]
    if run_link and any(r.get("open") for r in findings["rows"]):
        lines += [f"**Review on your machine:** `tessella review {run_link}`", ""]
    if not findings["rows"]:
        lines += ["No failures in the reports.", ""]
    return lines


def _table(findings: dict, drafts: str | None) -> list[str]:
    """The table of failures, then the details of the first few."""
    if not findings["rows"]:
        return []
    seen = findings["show_seen"]
    head = "| Failure | Tests | Verdict | Suspected cause | Board |" + (" Seen before |" if seen else "")
    rule = "| --- | --- | --- | --- | --- |" + (" --- |" if seen else "")
    lines = ["", head, rule]
    for r in findings["rows"]:
        row = (f"| {_one_line(r['title'], 80)} | {len(r['tests'])} | {r['verdict']} "
               f"| {_one_line(r['cause'])} | {_one_line(r['board'], 100)} |")
        lines.append(row + (f" {r['seen']} |" if seen else ""))
    if findings["more"]:
        lines.append(f"\n_And {findings['more']} more failures: see the full report._")
    details = [line for r in findings["rows"][:_DETAILS] for line in _detail(r, drafts)]
    return lines + (["", *details] if details else [])


def _closing(findings: dict, run_link: str | None) -> list[str]:
    """Where the drafts wait for review, and that nothing is filed without approval."""
    lines = []
    if findings["queue_url"]:
        lines = ["", f"Drafts are waiting for review: {findings['queue_url']}"]
    elif findings["drafted"]:
        where = f"`tessella review {run_link}`" if run_link else "`tessella dashboard`"
        lines = ["", f"{findings['drafted']} ticket draft(s) are waiting for review: {where}."]
    return [*lines, "", "_Nothing is filed to Jira without SDET approval._"]


def markdown(findings: dict, run_link: str | None = None, links: list[tuple[str, str]] | None = None,
             drafts: str | None = None) -> str:
    """The digest as the comment GitHub or GitLab shows, and as the CI run's summary page."""
    counts = [f"- **{category}**: {n}" for category, n in findings["counts"].items()]
    lines = [*_intro(findings, run_link, links or []), *counts, *_table(findings, drafts),
             *_closing(findings, run_link)]
    return "\n".join(lines)


def summary(cases: list[Case], queue_url: str | None = None, result=None,
            run_link: str | None = None, links: list[tuple[str, str]] | None = None) -> str:
    """The comment. With the triage `result`, it opens with what the run means for the board
    (already filed, probably filed, new drafts) and gives each cluster its board status. With
    no model on the runner it still groups the failures, names their kind, says which the
    board already has, and how often each one failed before."""
    return markdown(digest(cases, queue_url, result), run_link, links)


def context(env: dict[str, str] | None = None) -> dict[str, str]:
    """Which repository, pull request, branch and commit this CI run is for."""
    env = dict(os.environ if env is None else env)
    if env.get("GITHUB_ACTIONS") == "true":
        server = env.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
        repo, number = env.get("GITHUB_REPOSITORY", ""), _github_pr_number(env)
        return {"repo": repo, "branch": env.get("GITHUB_HEAD_REF") or env.get("GITHUB_REF_NAME", ""),
                "commit": env.get("GITHUB_SHA", "")[:7], "change": f"PR #{number}" if number else "",
                "change_url": f"{server}/{repo}/pull/{number}" if number else ""}
    if env.get("GITLAB_CI") == "true":
        iid, url = env.get("CI_MERGE_REQUEST_IID"), env.get("CI_PROJECT_URL", "")
        return {"repo": env.get("CI_PROJECT_PATH", ""),
                "branch": env.get("CI_MERGE_REQUEST_SOURCE_BRANCH_NAME") or env.get("CI_COMMIT_REF_NAME", ""),
                "commit": env.get("CI_COMMIT_SHORT_SHA", ""), "change": f"MR !{iid}" if iid else "",
                "change_url": f"{url}/-/merge_requests/{iid}" if iid else ""}
    if env.get("TF_BUILD"):  # Azure Pipelines
        return {"repo": env.get("BUILD_REPOSITORY_NAME", ""), "branch": env.get("BUILD_SOURCEBRANCHNAME", ""),
                "commit": env.get("BUILD_SOURCEVERSION", "")[:7], "change": "", "change_url": ""}
    if env.get("JENKINS_URL"):
        return {"repo": env.get("JOB_NAME", ""), "branch": env.get("BRANCH_NAME") or env.get("GIT_BRANCH", ""),
                "commit": env.get("GIT_COMMIT", "")[:7], "change": "", "change_url": ""}
    if env.get("CIRCLECI"):
        return {"repo": f"{env.get('CIRCLE_PROJECT_USERNAME', '')}/{env.get('CIRCLE_PROJECT_REPONAME', '')}",
                "branch": env.get("CIRCLE_BRANCH", ""), "commit": env.get("CIRCLE_SHA1", "")[:7],
                "change": "", "change_url": ""}
    return {"repo": "", "branch": "", "commit": "", "change": "", "change_url": ""}


def repo_url(env: dict[str, str] | None = None) -> str | None:
    """The repository's page on GitHub, where a decision file can be committed."""
    env = dict(os.environ if env is None else env)
    if env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_REPOSITORY"):
        return f"{env.get('GITHUB_SERVER_URL', 'https://github.com').rstrip('/')}/{env['GITHUB_REPOSITORY']}"
    return None


def repo_folder(repo: str, env: dict[str, str] | None = None) -> str:
    """Where `inputs.repo` sits inside the checkout, as a path prefix ("" at its root)."""
    env = dict(os.environ if env is None else env)
    top = env.get("GITHUB_WORKSPACE")
    if not top:
        return ""
    try:
        rel = Path(repo).resolve().relative_to(Path(top).resolve()).as_posix()
    except ValueError:
        return ""
    return "" if rel == "." else rel + "/"


def run_url(env: dict[str, str] | None = None) -> str | None:
    """This CI run's page, where the uploaded reports are."""
    env = dict(os.environ if env is None else env)
    if env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_RUN_ID") and env.get("GITHUB_REPOSITORY"):
        server = env.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
        return f"{server}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    if env.get("GITLAB_CI") == "true":
        return env.get("CI_PIPELINE_URL")
    if env.get("TF_BUILD"):
        return (f"{env.get('SYSTEM_COLLECTIONURI', '').rstrip('/')}/{quote(env.get('SYSTEM_TEAMPROJECT', ''))}"
                f"/_build/results?buildId={env.get('BUILD_BUILDID', '')}")
    if env.get("JENKINS_URL"):
        return env.get("BUILD_URL")
    if env.get("CIRCLECI"):
        return env.get("CIRCLE_BUILD_URL")
    return None


@dataclass
class Target:
    """Where the comment goes: one pull/merge request's comment list."""

    host: str  # GitHub or GitLab, for messages
    list_url: str  # GET existing comments, POST a new one
    item_url: str  # format with {id}: PATCH/PUT an existing comment
    headers: dict[str, str]
    edit_method: str  # PATCH (GitHub) or PUT (GitLab)


def _github_pr_number(env: dict[str, str]) -> int | None:
    """The pull request number of this GitHub Actions run, from GITHUB_REF or the event file, or
    None."""
    ref = env.get("GITHUB_REF", "")  # refs/pull/42/merge on pull_request events
    if ref.startswith("refs/pull/"):
        part = ref.split("/")[2]
        if part.isdigit():
            return int(part)
    path = env.get("GITHUB_EVENT_PATH")
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                event = json.load(fh)
        except (OSError, ValueError):
            return None
        pr = event.get("pull_request") or {}
        if isinstance(pr.get("number"), int):
            return pr["number"]
    return None


def detect(env: dict[str, str] | None = None, token_env: str | None = None) -> Target | None:
    """The PR/MR this CI job runs for, from the CI's own variables. None: not a PR/MR job,
    or no token (the reason is in `why_not`)."""
    env = dict(os.environ if env is None else env)
    if env.get("GITHUB_ACTIONS") == "true":
        repo, number = env.get("GITHUB_REPOSITORY"), _github_pr_number(env)
        token = env.get(token_env or "GITHUB_TOKEN")
        if not (repo and number and token):
            return None
        api = env.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
        return Target("GitHub", f"{api}/repos/{repo}/issues/{number}/comments",
                      f"{api}/repos/{repo}/issues/comments/{{id}}",
                      {"Authorization": f"Bearer {token}",
                       "Accept": "application/vnd.github+json"}, "PATCH")
    if env.get("GITLAB_CI") == "true":
        project, iid = env.get("CI_PROJECT_ID"), env.get("CI_MERGE_REQUEST_IID")
        token = env.get(token_env or "GITLAB_TOKEN")
        if not (project and iid and token):
            return None
        api = env.get("CI_API_V4_URL", "https://gitlab.com/api/v4").rstrip("/")
        base = f"{api}/projects/{quote(project, safe='')}/merge_requests/{iid}/notes"
        return Target("GitLab", base, f"{base}/{{id}}", {"PRIVATE-TOKEN": token}, "PUT")
    return None


def why_not(env: dict[str, str] | None = None, token_env: str | None = None) -> str:
    """Why `detect` found no PR/MR to comment on, in one sentence."""
    env = dict(os.environ if env is None else env)
    if env.get("GITHUB_ACTIONS") == "true":
        if not _github_pr_number(env):
            return "this GitHub Actions run is not for a pull request"
        return f"the token variable {token_env or 'GITHUB_TOKEN'} is not set"
    if env.get("GITLAB_CI") == "true":
        if not env.get("CI_MERGE_REQUEST_IID"):
            return "this GitLab pipeline is not a merge request pipeline"
        return f"the token variable {token_env or 'GITLAB_TOKEN'} is not set"
    return "not running in GitHub Actions or GitLab CI"


def host_of(target: Target) -> str:
    """The allowlist entry the comment needs, e.g. api.github.com."""
    parts = urlsplit(target.list_url)
    return f"{parts.hostname}:{parts.port}" if parts.port else parts.hostname or ""


def post(target: Target, body: str, allow: list[str]) -> str:
    """Create Tessella's comment, or edit the one an earlier run left. Returns 'created' or
    'updated'. Raises on an HTTP error or a host outside network.allow; the caller reports it."""
    with net.client(allow, timeout=20, headers=target.headers, follow_redirects=True) as client:
        existing = _existing_comment(client, target)
        if existing is not None:
            response = client.request(target.edit_method, target.item_url.format(id=existing),
                                      json={"body": body})
            response.raise_for_status()
            return "updated"
        response = client.post(target.list_url, json={"body": body})
        response.raise_for_status()
        return "created"


def _existing_comment(client, target: Target):
    """The id of the comment an earlier run left (it carries MARKER), or None."""
    response = client.get(target.list_url, params={"per_page": 100})
    if response.status_code >= 400:
        return None
    return next((item["id"] for item in response.json() if MARKER in (item.get("body") or "")), None)
