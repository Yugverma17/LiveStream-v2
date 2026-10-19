"""Central: the always-on service behind livestreamxk.com. It knows every client, server,
camera and device; tells remotes, launchers and edge servers what they need; serves the
client portal and the admin control room; creates, deploys, starts and stops servers.

Runs on the website's machine on 127.0.0.1, behind the website's reverse proxy (so it
shares the site's HTTPS and origin: no CORS needed, and none allowed).

Each area is its own route module, and every failure is contained:
  AWS down        -> last known states/IPs are served, marked stale; actions say 503
  an edge down    -> only that server's requests and lights are affected
  a job fails     -> that job is marked failed with its log; nothing else stops
  a bad request   -> a 4xx/500 for that request only
"""

import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import security
from .autostop import AutoStop, Ticker
from .cloud import CloudError, Commands, Fleet, Secrets, make_clients, make_cost_explorer
from .costs import Costs
from .edge_client import EdgeHttp
from .jobs import Jobs
from .operations import Operations
from .registry import Registry
from .releases import AgentReleases, EdgeReleases
from .device_setup import DeviceSetup
from .routes import (admin_routes, agent_routes, discover_routes, edge_routes, login_routes, pair_routes,
                     portal_routes)
from .status import StatusService

log = logging.getLogger("central")

# On every response. They limit the damage if something ever gets into a page: no framing
# (clickjacking), no plugins, no <base>/form redirects, no guessing of content types.
# Not a strict script policy yet: the portal still uses inline onclick handlers.
SECURITY_HEADERS = {
    "Content-Security-Policy": "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}
HSTS = "max-age=15552000"          # HTTPS only from now on (180 days); sent only when cookies are Secure


class FreshStaticFiles(StaticFiles):
    """The web pages, with "check for a newer copy every time" (cheap: the ETag answers 304
    when nothing changed). Without it browsers keep showing an old page after an update."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


def create_app(settings, registry=None, fleet=None, secrets=None, commands=None, edge=None, jobs=None,
               clock=time.time, sleep=time.sleep, costs=None):
    registry = registry or Registry(settings.db_path, clock=clock)
    if fleet is None or secrets is None or commands is None:
        ec2, ssm = make_clients(settings.region)
        fleet = fleet or Fleet(ec2, clock=clock)
        secrets = secrets or Secrets(ssm)
        commands = commands or Commands(ssm)
    edge = edge or EdgeHttp()
    jobs = jobs or Jobs(registry)
    costs = costs or Costs(registry, make_cost_explorer(), clock=clock)
    status = StatusService(registry, fleet, secrets, edge, clock=clock)
    agent_releases = AgentReleases(registry, settings.releases_dir)
    edge_releases = EdgeReleases(registry, settings.releases_dir)
    signer = security.SessionSigner(security.load_or_create_key(os.path.join(settings.state_dir, "session.key")),
                                    clock=clock)
    ops = Operations(registry, fleet, secrets, commands, edge_releases, signer, jobs, status, settings,
                     sleep=sleep, clock=clock)
    autostop = AutoStop(registry, status, fleet, clock=clock)
    setup = DeviceSetup(registry, signer.key, settings, agent_releases)
    ops.setup = setup
    try:
        setup.ensure_all()                        # cameras made before this existed get theirs too
    except Exception:
        log.exception("could not prepare devices for existing cameras")
    ticker = Ticker(autostop.tick, every_s=60)

    @asynccontextmanager
    async def lifespan(_app):
        if settings.background:
            ticker.start()
        yield
        ticker.stop()

    app = FastAPI(title="Agrocast central", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    headers = {**SECURITY_HEADERS, **({"Strict-Transport-Security": HSTS} if settings.cookie_secure else {})}

    @app.middleware("http")
    async def _security_headers(request: Request, call_next):
        resp = await call_next(request)
        for name, value in headers.items():
            resp.headers.setdefault(name, value)
        return resp

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(CloudError)
    async def _cloud_error(_: Request, exc: CloudError):
        return JSONResponse({"error": f"AWS: {exc}"}, status_code=503)

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        log.exception("Unhandled error on %s", request.url.path)
        return JSONResponse({"error": "internal error"}, status_code=500)

    @app.get("/api/health")
    def health():
        return {"status": "running"}

    app.include_router(discover_routes.build(registry, status, secrets))
    app.include_router(agent_routes.build(agent_releases, settings.termux_dir, settings.public_url, registry))
    app.include_router(edge_routes.build(ops, edge_releases))
    app.include_router(login_routes.build(registry, signer, security.LoginThrottle(clock=clock),
                                          settings.cookie_secure, secrets))
    app.include_router(portal_routes.build(registry, status, secrets, edge, signer,
                                           security.LoginThrottle(clock=clock), settings.cookie_secure, setup,
                                           settings.remote_apk))
    app.include_router(pair_routes.build(setup, security.LoginThrottle(max_failures=10, clock=clock),
                                         settings.termux_dir, settings.public_url))
    app.include_router(admin_routes.build(registry, fleet, secrets, status, agent_releases, edge_releases, ops,
                                          signer, security.LoginThrottle(clock=clock), settings, setup, costs))

    # the web pages (plain files; their data comes from the APIs above). The sign-in page and
    # client panel are the website itself, at "/" (and still at /portal/ for old links);
    # "/" is mounted last so every API route and /admin/ match first.
    # "/admin" and "/portal" without the slash: go to the page, not a 404
    for name in ("admin", "portal"):
        app.add_api_route(f"/{name}", lambda name=name: RedirectResponse(f"/{name}/"), include_in_schema=False)
    for name in ("admin", "portal"):
        folder = os.path.join(settings.web_dir, name)
        if os.path.isdir(folder):
            app.mount(f"/{name}", FreshStaticFiles(directory=folder, html=True), name=name)
    portal = os.path.join(settings.web_dir, "portal")
    if os.path.isdir(portal):
        app.mount("/", FreshStaticFiles(directory=portal, html=True), name="site")

    app.state.registry, app.state.status, app.state.releases = registry, status, agent_releases
    app.state.edge_releases, app.state.ops, app.state.autostop = edge_releases, ops, autostop
    app.state.costs = costs
    return app
