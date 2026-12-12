"""What every route that changes something checks first, and where it sends the browser after."""

from __future__ import annotations

import secrets
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import FormData

_STALE = "Stale or missing form token; reload the page."


def require_token(request: Request, token: str) -> None:
    """Every POST carries the per-process form token (see create_app)."""
    if not secrets.compare_digest(token, request.app.state.csrf):
        raise HTTPException(status_code=403, detail=_STALE)


async def checked_form(request: Request) -> FormData:
    """The posted form, after checking its token."""
    form = await request.form()
    require_token(request, str(form.get("csrf", "")))
    return form


def signed_in_or(request: Request, name: str) -> str:
    """With reviewers configured, a decision is made by the signed-in reviewer, never by a form field."""
    return getattr(request.state, "reviewer", None) or name


def to_case(case_id: str, anchor: str = "case") -> RedirectResponse:
    """Send the browser back to one failure on the dashboard (its card, or its draft editor)."""
    return RedirectResponse(f"/#{anchor}-{quote(case_id)}", status_code=303)


def home() -> RedirectResponse:
    """Send the browser back to the dashboard."""
    return RedirectResponse("/", status_code=303)
