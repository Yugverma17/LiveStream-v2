"""The control API ("notice board") for one edge server.

Same routes, inputs and replies as the original detection_api.py, so the current website
and remote keep working during the switch-over. Underneath: per-camera resets, SQLite
persistence, constant-time key checks, and a /status endpoint for the admin panel.

Each area is its own route module; an error in one request becomes a 500 for that
request only, never a crash of the server.
"""

import logging

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .auth import make_key_check
from .mediamtx import MediamtxProbe
from .routes import (cameras_routes, counts_routes, follow_routes, gimbal_routes,
                     health_routes, measure_routes, settings_routes)
from .store import LiveState, PersistentStore

log = logging.getLogger("control_api")


def create_app(api_key, db_path, legacy_json=None, mediamtx_api="http://127.0.0.1:9997"):
    store = PersistentStore(db_path)
    if legacy_json and store.import_legacy_json(legacy_json):
        log.info("Imported cameras, settings, presets and sessions from %s", legacy_json)
    live = LiveState()
    probe = MediamtxProbe(mediamtx_api)

    app = FastAPI(title="Agrocast control API", docs_url=None, redoc_url=None)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    @app.exception_handler(HTTPException)
    async def _http_error(_: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)   # original shape

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception):
        log.exception("Unhandled error on %s", request.url.path)
        return JSONResponse({"error": "internal error"}, status_code=500)

    key = [Depends(make_key_check(api_key))]
    app.include_router(health_routes.build_public())
    app.include_router(settings_routes.build(store), dependencies=key)
    app.include_router(cameras_routes.build(store, live), dependencies=key)
    app.include_router(counts_routes.build(store, live), dependencies=key)
    app.include_router(gimbal_routes.build(store, live), dependencies=key)
    measurer = measure_routes.Measurer(store, live)
    app.include_router(follow_routes.build(live, measurer.annotate), dependencies=key)
    app.include_router(measure_routes.build(store, live, measurer), dependencies=key)
    app.include_router(health_routes.build(store, live, probe), dependencies=key)

    app.state.store, app.state.live = store, live
    return app
