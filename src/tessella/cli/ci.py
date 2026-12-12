"""The CI commands: `tessella ci`, `drafts` and `notify`. Each always exits 0: Tessella must
never fail a build."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import typer

from tessella import config, pipeline
from tessella.ci import comment as ci_comment
from tessella.ci import drafts_page as page
from tessella.ci import email as ci_email
from tessella.cli.common import CONFIG, app, console, offline_verdict, settings
from tessella.memory.store import Store
from tessella.safety import egress
from tessella.safety.fail_open import contained
from tessella.safety.net import is_allowed
from tessella.words import plural

DIGEST = typer.Argument(..., help="The file tessella ci --digest wrote.")
LINK = typer.Option([], "--link", help="A report to link, as NAME=URL. Repeat it.")
ALLURE_URL = typer.Option(None, "--allure-url", help="This run's single-file Allure report; each failure links to its test there.")
ALLURE_FILE = typer.Option(None, "--allure-file", help="That report's file, to find each test in it.")
_MODEL_FAILED = ("The model could not be installed on this runner, so failures are "
                 "grouped but not judged. The next run tries again.")


def _never_fail_the_build(step) -> None:
    """Run a CI step; if it raises anything, print why and carry on: Tessella must never fail
    a build."""
    contained(step, lambda error: console.print(f"[red]Tessella error:[/] {error}"))


def _links(pairs: list[str]) -> list[tuple[str, str]]:
    """NAME=URL options as (name, url), leaving out the ones with no URL."""
    return [tuple(x.split("=", 1)) for x in pairs if "=" in x and x.split("=", 1)[1]]


def _allure_uids(allure_file: Path | None) -> dict[str, str]:
    """Each test's id in the single-file Allure report, so findings can link to it."""
    return ci_comment.allure_uids(str(allure_file) if allure_file else None)


@app.command()
def ci(reports: list[str] = typer.Argument(None), config_file: Path | None = CONFIG,  # noqa: PLR0913 - a Typer command: one parameter per option
       comment: bool | None = typer.Option(None, "--comment/--no-comment", help="Post the summary on the pull/merge request (default: ci.comment)."),
       queue_url: str | None = typer.Option(None, "--queue-url", help="Review queue link for the comment (default: ci.queue_url)."),
       no_rerun: bool = typer.Option(False, "--no-rerun", help="Use artifacts only (fast)."),
       no_model: bool = typer.Option(False, "--no-model", help="Collect and cluster only, for a runner with no model."),
       minutes: float | None = typer.Option(None, "--minutes", help="Stop asking the model after this long (default: ci.max_minutes); the rest are reported as not judged."),
       digest: Path | None = typer.Option(None, "--digest", help="Also save the findings here, for tessella notify after the reports are uploaded."),
       model_failed: bool = typer.Option(False, "--model-failed", help="With --no-model: say the model could not be installed, rather than that this runner has none.")):
    """Run triage (and later probe) in CI, print one summary and optionally comment it on the PR. Always exits 0."""

    def run() -> None:
        """Triage, print the summary, save the digest and post the comment."""
        s = settings(config_file, reports, models=not no_model)
        result = pipeline.triage(s, rerun=not no_rerun, use_model=not no_model, ask_board=True,
                                 minutes=minutes if minutes is not None else s.ci.max_minutes)
        found = ci_comment.digest(result.cases, queue_url or s.ci.queue_url, result)
        if model_failed and result.cases:
            found["note"] = _MODEL_FAILED
        body = ci_comment.markdown(found, ci_comment.run_url())
        console.print(body)
        if digest:
            digest.parent.mkdir(parents=True, exist_ok=True)
            digest.write_text(json.dumps(found), encoding="utf-8")
        if comment if comment is not None else s.ci.comment:
            _post_comment(s, body)

    _never_fail_the_build(run)
    offline_verdict(fail=False)
    raise typer.Exit(0)


@app.command()
def drafts(digest: Path = DIGEST,  # noqa: PLR0913 - a Typer command: one parameter per option
           out: Path = typer.Option(Path("tessella-drafts.html"), "--out", "-o"),
           config_file: Path | None = CONFIG,
           link: list[str] = LINK,
           jira_url: str | None = typer.Option(None, "--jira-url", help="Approve opens this Jira's Create page (default: jira.url)."),
           jira_project_id: str | None = typer.Option(None, "--jira-project-id", help="Numeric project ID (default: jira.project_id; tessella doctor --board prints it)."),
           jira_issue_type_id: str | None = typer.Option(None, "--jira-issue-type-id", help="Numeric issue type ID (default: jira.issue_type_id)."),
           decisions_branch: str | None = typer.Option(None, "--decisions-branch", help="On GitHub, other decisions are committed to this branch."),
           allure_url: str | None = typer.Option(None, "--allure-url", help="This run's single-file Allure report; each draft links to its test there."),
           allure_file: Path | None = ALLURE_FILE):
    """Write one plain page with every ticket draft of a CI run, to publish next to its reports. Always exits 0."""

    def run() -> None:
        """Read the digest and write the drafts page."""
        s = config.load(config_file)
        run = ci_comment.run_url()
        links = _links(link) + ([("CI run", run)] if run else [])
        online = page.Online(
            jira_url=jira_url or s.jira.url or "", project_id=jira_project_id or s.jira.project_id or "",
            issue_type_id=jira_issue_type_id or s.jira.issue_type_id or "",
            github=ci_comment.repo_url() or "", branch=decisions_branch or "",
            folder=ci_comment.repo_folder(s.inputs.repo), at=datetime.now().isoformat(),
            allure_url=allure_url or "", allure_uids=_allure_uids(allure_file))
        run_page = page.RunPage(run, ci_comment.context(), links, s.ci.queue_url or "")
        out.write_text(page.render(json.loads(digest.read_text(encoding="utf-8")), Store(s.storage.path),
                                   run_page, online), encoding="utf-8")
        console.print(f"Drafts written to [bold]{out}[/]")

    _never_fail_the_build(run)
    raise typer.Exit(0)


@app.command()
def notify(digest: Path = DIGEST,  # noqa: PLR0913 - a Typer command: one parameter per option
           config_file: Path | None = CONFIG,
           link: list[str] = LINK,
           comment: bool = typer.Option(False, "--comment", help="Post the summary on the pull/merge request."),
           email: bool = typer.Option(False, "--email", help="Email the summary to ci.email.to."),
           email_to: str | None = typer.Option(None, "--email-to", help="Recipients, comma separated (default: ci.email.to)."),
           smtp_host: str | None = typer.Option(None, "--smtp-host", help="SMTP server (default: ci.email.host)."),
           smtp_port: int | None = typer.Option(None, "--smtp-port"),
           email_from: str | None = typer.Option(None, "--email-from"),
           drafts_url: str | None = typer.Option(None, "--drafts-url", help="Where CI published tessella drafts' page; each failure links to its draft there."),
           allure_url: str | None = ALLURE_URL,
           allure_file: Path | None = ALLURE_FILE):
    """Send a CI run's findings, with links to its reports: PR comment, email, CI summary page. Always exits 0."""

    def run() -> None:
        """Read the digest and send it everywhere asked."""
        s = config.load(config_file)
        d = json.loads(digest.read_text(encoding="utf-8"))
        links = ([("Ticket drafts", drafts_url)] if drafts_url else []) + _links(link)
        ci_comment.add_allure_links(d, allure_url, _allure_uids(allure_file))
        body = ci_comment.markdown(d, ci_comment.run_url(), links, drafts_url)
        _add_to_step_summary(body)
        if comment:
            _post_comment(s, body)
        if email:
            mail = s.ci.email
            mail.to = [a.strip() for a in email_to.split(",") if a.strip()] if email_to else mail.to
            mail.host, mail.sender = smtp_host or mail.host, email_from or mail.sender
            mail.port = smtp_port or mail.port
            _send_email(s, d, links, drafts_url)

    _never_fail_the_build(run)
    raise typer.Exit(0)


def _add_to_step_summary(body: str) -> None:
    """GitHub Actions shows this file on the run's page."""
    summary_page = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_page:
        with open(summary_page, "a", encoding="utf-8") as fh:
            fh.write(body + "\n")


def _send_email(s: config.Settings, d: dict, links: list, drafts_url: str | None) -> None:
    """Email the summary, with the run and the change request linked, or say plainly why not.
    Never raises."""
    if egress.active():
        console.print("[yellow]Not emailing:[/] offline mode.")
        return
    if not (s.ci.email.to and s.ci.email.host):
        console.print("[yellow]Not emailing:[/] set the recipients and the SMTP host.")
        return
    ctx, run = ci_comment.context(), ci_comment.run_url()
    links = [*links, *([("CI run", run)] if run else []),
             *([(ctx["change"], ctx["change_url"])] if ctx["change_url"] else [])]

    def send() -> None:
        """Send the email and say to how many people."""
        ci_email.send(s.ci.email, ci_email.subject(d, ctx), ci_email.text_body(d, ctx, links, run, drafts_url),
                      ci_email.html_body(d, ctx, links, run, drafts_url), s.network.allow)
        console.print(f"Emailed {plural(len(s.ci.email.to), 'recipient')}.")

    contained(send, lambda error: console.print(f"[yellow]Could not email:[/] {error}"))


def _post_comment(s: config.Settings, body: str) -> None:
    """Comment on the PR/MR, or say plainly why not. Never raises."""
    if egress.active():
        console.print("[yellow]Not commenting:[/] offline mode.")
        return
    target = ci_comment.detect(token_env=s.ci.token_env)
    if target is None:
        console.print(f"[yellow]Not commenting:[/] {ci_comment.why_not(token_env=s.ci.token_env)}.")
        return
    if not is_allowed(target.list_url, s.network.allow):
        console.print(f"[yellow]Not commenting:[/] add {ci_comment.host_of(target)} to network.allow in tessella.yaml.")
        return

    def post() -> None:
        """Post or edit the comment and say which."""
        how = ci_comment.post(target, body, s.network.allow)
        console.print(f"Comment {how} on the {target.host} {'merge' if target.host == 'GitLab' else 'pull'} request.")

    contained(post, lambda error: console.print(f"[yellow]Could not comment on {target.host}:[/] {error}"))
