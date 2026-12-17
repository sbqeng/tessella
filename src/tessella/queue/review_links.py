"""Where a link from the email or the drafts page lands. A link never changes anything by
itself (mail scanners open links): a decision, or a download, is confirmed first."""

from __future__ import annotations

from html import escape

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse

from tessella.ci import review
from tessella.queue.forms import checked_form, home, signed_in_or, to_case
from tessella.safety.fail_open import contained

router = APIRouter()

# What a link from the email or the drafts page may ask, and how the confirmation reads.
DECISIONS = {"approve": "File this ticket", "reject:flaky": "Mark as flaky",
             "reject:already_fixed": "Mark as already fixed", "reject:wont_fix": "Mark as won't fix",
             "reject:not_a_bug": "Mark as not a bug", "reject:duplicate": "Mark as a duplicate",
             "reject:test_bug": "Mark as a test bug, no ticket", "reject:environment": "Mark as an environment problem",
             "reject:test_data": "Mark as a test data problem", "reject:no_action": "Mark as no action needed"}
_CONFIRM_PAGE = """<!doctype html><meta charset="utf-8"><title>Tessella</title>
<body style="font:16px/1.5 system-ui,sans-serif;max-width:34em;margin:4rem auto;padding:0 1rem">
<h1 style="font-size:1.3rem">{question}</h1>{fetch}
<form method="post" action="/review"><input type="hidden" name="csrf" value="{csrf}">
<input type="hidden" name="run" value="{run}"><input type="hidden" name="case" value="{case}">
<input type="hidden" name="decide" value="{decide}">
<button style="font:inherit;padding:.5rem 1rem">{button}</button> <a href="/">Cancel</a></form>"""


def _confirm(csrf: str, link: dict[str, str], title: str, where: str) -> HTMLResponse:
    """The page that asks before doing what `link` (run, case, decide) says."""
    what = DECISIONS.get(link["decide"], "")
    question = f"{escape(what)}: <strong>{escape(title)}</strong>?" if what else "Load this CI run?"
    fetch = (f"<p>Tessella will first download the run's results from <strong>{escape(where)}</strong>.</p>"
             if where else "")
    fields = {k: escape(v, quote=True) for k, v in link.items()}
    return HTMLResponse(_CONFIRM_PAGE.format(question=question, fetch=fetch, csrf=csrf, **fields,
                                             button="Confirm" if what else "Download and open"))


def _load_run(state, run: str) -> None:
    """Download a CI run's results and merge them into the store. Returns nothing: a failure
    is reported by the caller."""
    review.load(state.settings, state.store, run)


@router.get("/review", response_class=HTMLResponse)
def review_link(request: Request, run: str = "", case: str = "", decide: str = ""):
    """Ask before doing what the link says."""
    store = request.app.state.store
    known = store.get_case(case) if case else None
    if decide == "edit" or (known is not None and not decide):
        return to_case(case, "edit" if decide == "edit" else "case")
    if decide and decide not in DECISIONS:
        return HTMLResponse("<p>Unknown decision.</p>", status_code=400)
    if known is not None and store.decided(case):
        return to_case(case)
    try:
        where = "" if known is not None else review.describe(run)
    except ValueError as exc:
        return HTMLResponse(f"<p>{escape(str(exc))}</p>", status_code=400)
    title = known.title if known else "this failure"
    return _confirm(request.app.state.csrf, {"run": run, "case": case, "decide": decide}, title, where)


@router.post("/review")
async def review_load(request: Request):
    """Do what the reviewer confirmed: load the run if needed, record the decision if any,
    then show the failure."""
    form = await checked_form(request)
    state = request.app.state
    case_id, decide = str(form.get("case", "")), str(form.get("decide", ""))
    if not (case_id and state.store.get_case(case_id)):
        run = str(form.get("run", ""))
        problem = await run_in_threadpool(
            contained, lambda: _load_run(state, run),
            lambda error: f"Could not load that run: {error}")
        if problem:
            return PlainTextResponse(problem, status_code=502)
    if not case_id:
        return home()
    case = state.store.get_case(case_id)
    if case is None or decide not in DECISIONS or state.store.decided(case_id):
        return to_case(case_id)
    action, _, reason = decide.partition(":")
    if action == "approve" and not case.draft:
        return to_case(case_id)
    problem = await run_in_threadpool(state.deciding.record, case, action, reason or None,
                                      signed_in_or(request, "sdet"))
    return PlainTextResponse(problem, status_code=502) if problem else to_case(case_id)
