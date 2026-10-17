"""Central: the always-on service behind livestreamxk.com. It knows every client, server,
camera and device; tells remotes and launchers where their server is; serves the client
portal's proxy and the admin control room; publishes agent updates.

Runs on the website's machine on 127.0.0.1, behind the website's reverse proxy (so it
shares the site's HTTPS and origin: no CORS needed, and none allowed).

Each area is its own route module, and every failure is contained:
  AWS down        -> last known states/IPs are served, marked stale; start/stop say 503
  an edge down    -> only that server's requests and lights are affected
  a bad request   -> a 4xx/500 for that request only
"""

import logging
import os
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from . import security
from .cloud import CloudError, Fleet, Secrets, make_clients
from .edge_client import EdgeHttp
from .registry import Registry
from .releases import AgentReleases
from .routes import admin_routes, agent_routes, discover_routes, portal_routes
from .status import StatusService

log = logging.getLogger("central")


def create_app(settings, registry=None, fleet=None, secrets=None, edge=None, clock=time.time):
    registry = registry or Registry(settings.db_path, clock=clock)
    if fleet is None or secrets is None:
        ec2, ssm = make_clients(settings.region)
        fleet = fleet or Fleet(ec2, clock=clock)
        secrets = secrets or Secrets(ssm)
    edge = edge or EdgeHttp()
    status = StatusService(registry, fleet, secrets, edge, clock=clock)
    releases = AgentReleases(registry, settings.releases_dir)
    signer = security.SessionSigner(security.load_or_create_key(os.path.join(settings.state_dir, "session.key")),
                                    clock=clock)
    admin_throttle = security.LoginThrottle(clock=clock)
    portal_throttle = security.LoginThrottle(clock=clock)

    app = FastAPI(title="Agrocast central", docs_url=None, redoc_url=None, openapi_url=None)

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
    app.include_router(agent_routes.build(releases, settings.termux_dir, settings.public_url))
    app.include_router(portal_routes.build(registry, status, secrets, edge, signer, portal_throttle,
                                           settings.cookie_secure))
    app.include_router(admin_routes.build(registry, fleet, secrets, status, releases, signer,
                                          admin_throttle, settings))

    app.state.registry, app.state.status, app.state.releases = registry, status, releases
    return app
