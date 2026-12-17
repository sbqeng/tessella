"""The routes for one failure: its images, the decision, filing, editing its draft."""

from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse

from tessella.draft import ticket as tickets
from tessella.models import Category, Verdict
from tessella.queue.deciding import NO_BOARD
from tessella.queue.forms import checked_form, home, require_token, signed_in_or, to_case
from tessella.safety.redact_image import is_image_file

router = APIRouter(prefix="/cases/{case_id}")
# A picture is shown as a picture: never sniffed as another type, never run as a page.
_IMAGE_HEADERS = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"}


@router.get("/image/{n}")
def image(request: Request, case_id: str, n: int):
    """Serve the n-th image of a case: its screenshots, then evidence images (diffs).
    Only paths recorded on the case can be served; nothing else on disk is reachable."""
    case = request.app.state.store.get_case(case_id)
    images = (case.screenshots + [e.image for e in case.evidence if e.image]) if case else []
    if n < 0 or n >= len(images) or not is_image_file(images[n]):
        raise HTTPException(status_code=404)
    return FileResponse(images[n], headers=_IMAGE_HEADERS)


@router.post("/decide")
def decide(request: Request, case_id: str, action: str = Form(...),  # noqa: PLR0913 - a FastAPI route: one parameter per form field
           reason: str | None = Form(None), by: str = Form("sdet"), csrf: str = Form("")):
    """Record a reviewer's decision on a failure, filing the ticket on approval, then go back to
    the dashboard."""
    require_token(request, csrf)
    store = request.app.state.store
    case = store.get_case(case_id)
    # Already decided: a double-submit, or a retry after a slow or failed board call. Never
    # file to the board twice.
    if case is None or store.decided(case_id):
        return home()
    problem = request.app.state.deciding.record(case, action, reason, signed_in_or(request, by))
    return PlainTextResponse(problem, status_code=502) if problem else home()


@router.post("/file")
async def file_now(request: Request, case_id: str):
    """File an approval that filed nothing because no board was set up then."""
    await checked_form(request)
    state = request.app.state
    case = state.store.get_case(case_id)
    past = state.deciding.unfiled_approval(case)
    if past is None:
        return to_case(case_id)
    if not state.settings.board:
        return PlainTextResponse(NO_BOARD, status_code=409)
    problem = state.deciding.file_approval(case, past)
    return PlainTextResponse(problem, status_code=502) if problem else to_case(case_id)


@router.post("/reopen")
async def reopen(request: Request, case_id: str):
    """Take back a decision, so the failure waits for a new one."""
    await checked_form(request)
    case = request.app.state.store.get_case(case_id)
    if case is not None:
        request.app.state.deciding.take_back(case)
    return to_case(case_id)


@router.post("/draft")
async def write_draft(request: Request, case_id: str):
    """A person says this failure is a bug though Tessella wrote no ticket: an empty draft
    to fill in, with every required field saying what is not known."""
    await checked_form(request)
    store = request.app.state.store
    case = store.get_case(case_id)
    if case is None or case.draft or store.decided(case_id):
        return to_case(case_id)
    known = case.verdict or Verdict(category=Category.product_bug, confidence=0.0,
                                    root_cause="Not determined by the model.")
    case.verdict = known.model_copy(update={"category": Category.product_bug})
    case.draft = tickets.ticket(case)
    store.save_case(case)
    return to_case(case_id, "edit")


def _editable(request: Request, case_id: str):
    """The case a reviewer may still change: drafted and not decided."""
    store = request.app.state.store
    case = store.get_case(case_id)
    return case if case and case.draft and not store.decided(case_id) else None


@router.post("/edit")
async def edit(request: Request, case_id: str):
    """Save a reviewer's changes to a draft. Filing still needs Approve."""
    form = await checked_form(request)
    case = _editable(request, case_id)
    if case is None:
        return home()
    by = signed_in_or(request, str(form.get("by", "sdet")))
    tickets.edit(case, {n: str(form[n]) for n in tickets.EDITABLE if n in form}, by)
    request.app.state.store.save_case(case)
    return to_case(case_id)


@router.post("/undo-edits")
async def undo_edits(request: Request, case_id: str):
    """Put back the text Tessella wrote."""
    await checked_form(request)
    case = _editable(request, case_id)
    if case is None:
        return home()
    tickets.undo_edits(case)
    request.app.state.store.save_case(case)
    return to_case(case_id)
