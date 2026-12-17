"""The dashboard, served on this machine. Install with `pip install tessella[queue]`.

Every decision is recorded in memory; approve files to the board (and nothing else does).
The routes for one failure are in `queue/cases.py`, the links from emails in
`queue/review_links.py`; this module puts the app together and serves it.
"""

from __future__ import annotations

import base64
import secrets
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from tessella import report
from tessella.config import Settings
from tessella.memory.store import Store
from tessella.queue import cases, review_links
from tessella.queue.deciding import Deciding
from tessella.queue.housekeeping import Housekeeping
from tessella.queue.served_reports import allure_link, nav_link, report_dirs, reports_address

LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
DASHBOARD_PORT = 8484
_SIGN_IN = "Sign in with your reviewer name and password."


def reviewer(settings: Settings, authorization: str | None) -> str | None:
    """The reviewer named by an HTTP Basic `Authorization` header, if the password matches
    the one in their environment variable. None for anything else."""
    if not authorization or not authorization.lower().startswith("basic "):
        return None
    try:
        name, _, password = base64.b64decode(authorization[6:]).decode().partition(":")
    except (ValueError, UnicodeDecodeError):
        return None
    expected = settings.team.password(name)
    if not expected or not secrets.compare_digest(password.encode(), expected.encode()):
        return None
    return name


@asynccontextmanager
async def _housekeeping_while_serving(app):
    """Keep the store in step with the board while the dashboard runs (see housekeeping)."""
    stop = app.state.housekeeping.start()
    yield
    stop.set()


def _require_sign_in(app: FastAPI, settings: Settings) -> None:
    """Make every page need a reviewer signed in with HTTP Basic auth."""
    @app.middleware("http")
    async def sign_in(request: Request, call_next):
        """With reviewers configured, every page needs one of them signed in."""
        name = reviewer(settings, request.headers.get("authorization"))
        if name is None:
            return PlainTextResponse(_SIGN_IN, status_code=401,
                                     headers={"WWW-Authenticate": 'Basic realm="Tessella"'})
        request.state.reviewer = name
        return await call_next(request)


def _link_allure(data: dict, dirs, base: str) -> None:
    """Give each failure's drawer a link to its test in the served Allure report."""
    links = {case.id: allure_link(cluster["lead"], dirs, base)
             for cluster in data["clusters"] for case in cluster["members"] if case.id in data["details"]}
    for case_id, link in links.items():
        data["details"][case_id]["allure"] = link


def dashboard(request: Request, view: str = "full"):
    """The one screen: every failure, and in each failure's panel its ticket and the
    decision. Built from the live store on every load. `?view=management` is the short page."""
    state = request.app.state
    if view == "full":
        state.store.mark_shown([c.id for c in state.store.open_cases()])  # starts the review clock for "time saved"
    data = report.build(state.settings, state.store)
    base = reports_address(request.url, state.reports_port)
    _link_allure(data, state.report_dirs, base)
    live = report.LivePage(csrf=state.csrf, links=[nav_link(i, d, base) for i, d in enumerate(state.report_dirs)],
                           reviewer=getattr(request.state, "reviewer", None))
    return HTMLResponse(report.render(data, view=view, live=live),
                        headers={"Cache-Control": "no-store"})


def create_app(settings: Settings, reports_port: int = DASHBOARD_PORT + 1) -> FastAPI:
    """The dashboard app: the store, the links to the test reports (served on `reports_port`
    by `create_reports_app`), the form token, the decisions, housekeeping and the routes."""
    app = FastAPI(title="Tessella review queue", lifespan=_housekeeping_while_serving)
    store = Store(settings.storage.path)
    if settings.team.reviewers:
        _require_sign_in(app, settings)
    app.state.settings, app.state.store = settings, store
    app.state.report_dirs, app.state.reports_port = report_dirs(settings), reports_port
    # Every decision form carries this token. A page on another site can make the browser
    # POST to 127.0.0.1:8484 (no CORS check applies to a plain form), but it cannot read the
    # queue page, so it cannot know the token, and so it cannot approve and file a ticket.
    app.state.csrf = secrets.token_urlsafe(32)
    app.state.deciding = Deciding(settings, store)
    app.state.housekeeping = Housekeeping(settings, store, app.state.deciding.file)
    app.add_api_route("/", dashboard, response_class=HTMLResponse)
    app.add_api_route("/report", dashboard, response_class=HTMLResponse)
    app.include_router(cases.router)
    app.include_router(review_links.router)
    return app


def create_reports_app(settings: Settings) -> FastAPI:
    """The report server: each HTML report folder from inputs.reports at /reports/<n>/, and
    nothing else on disk, behind the same sign-in as the dashboard. It has no store, no form
    token and no route that changes anything (see served_reports)."""
    app = FastAPI(title="Tessella test reports")
    if settings.team.reviewers:
        _require_sign_in(app, settings)
    for i, folder in enumerate(report_dirs(settings)):
        app.mount(f"/reports/{i}", StaticFiles(directory=folder, html=True), name=f"report{i}")
    return app


def _refuse_open_listening(settings: Settings, listen: Listen) -> None:
    """Anyone who can reach the port could otherwise approve and file tickets, and without
    HTTPS every reviewer's password crosses the network in clear text."""
    host = listen.host
    if not (listen.tls_cert and listen.tls_key):
        raise SystemExit(f"Refusing to serve the queue on {host} without HTTPS: reviewers sign "
                         "in with a password. Pass --tls-cert and --tls-key.")
    if not settings.team.reviewers:
        raise SystemExit(f"Refusing to serve the queue on {host} without reviewers: add "
                         "team.reviewers to the config (name: PASSWORD_ENV_VAR).")
    missing = [n for n in settings.team.reviewers if not settings.team.password(n)]
    if missing:
        raise SystemExit("These reviewers have no password in their environment "
                         f"variable: {', '.join(missing)}")


@dataclass
class Listen:
    """Where the dashboard listens: this machine by default, or a team address with HTTPS.
    `no_sign_in` is for a container whose port is published to the host's loopback only
    (compose.yaml), where the host is the boundary."""

    host: str = "127.0.0.1"
    port: int = DASHBOARD_PORT
    tls_cert: str | None = None
    tls_key: str | None = None
    no_sign_in: bool = False


def answer_only_to_this_machine(app: FastAPI) -> None:
    """Refuse a request whose Host header is not this machine. Without sign-in, a web page
    could otherwise point its own domain name at 127.0.0.1 (DNS rebinding), read the dashboard
    with its form token and approve and file tickets."""
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[*LOOPBACK_HOSTS, "[::1]"])


def serve(settings: Settings, listen: Listen | None = None) -> None:
    """Serve on this machine only, or, for a team, on `listen.host` with every reviewer signed in."""
    listen = listen or Listen()
    if listen.host not in LOOPBACK_HOSTS and not listen.no_sign_in:
        _refuse_open_listening(settings, listen)
    dashboard_app, reports_app = create_app(settings, listen.port + 1), create_reports_app(settings)
    if not settings.team.reviewers:
        answer_only_to_this_machine(dashboard_app)
        answer_only_to_this_machine(reports_app)
    if report_dirs(settings):
        threading.Thread(target=_server(reports_app, listen, listen.port + 1).run, daemon=True).start()
    _server(dashboard_app, listen, listen.port).run()


def _server(app: FastAPI, listen: Listen, port: int) -> uvicorn.Server:
    """A web server for `app` on `listen`'s address and TLS files, at `port`."""
    return uvicorn.Server(uvicorn.Config(app, host=listen.host, port=port,
                                         ssl_certfile=listen.tls_cert, ssl_keyfile=listen.tls_key))
