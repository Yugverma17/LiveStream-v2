"""What the MK15 remotes download: the installer, the boot script and agent packages.

Public on purpose: none of it contains a secret (each remote's token is typed into the
install command, and its server and key come from discovery).
"""

import os

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, PlainTextResponse

from .. import security
from ..deps import error, json_object

MAX_LOG_LINES = 200

NO_CACHE = {"Cache-Control": "no-store"}


def build(releases, termux_dir, public_url, registry):
    r = APIRouter(prefix="/api/agent")

    def script(name):
        try:
            with open(os.path.join(termux_dir, name), encoding="utf-8") as f:
                return f.read().replace("\r\n", "\n")
        except OSError:
            error(404, f"{name} not available")

    @r.get("/manifest")
    def manifest(client: str = ""):
        # a client with its own agent version gets that one; everyone else the shared one
        c = registry.client(client) if client else None
        rel = releases.version_for(c) if c else releases.current()
        if not rel:
            error(404, "no agent version published yet")
        return {"version": rel["version"], "sha256": rel["sha256"], "size": rel["size"]}

    @r.get("/package/{version}.tar.gz")
    def package(version: str):
        path = releases.package_path(version)
        if not path:
            error(404, "unknown version")
        return FileResponse(path, media_type="application/gzip")

    @r.get("/package.tar.gz")
    def current_package():
        rel = releases.current()
        if not rel:
            error(404, "no agent version published yet")
        return FileResponse(releases.package_path(rel["version"]), media_type="application/gzip",
                            headers=NO_CACHE)

    @r.post("/log")
    def device_log(request: Request, data=Depends(json_object)):
        """A remote's own log lines (camera answers, zoom, temperature...), for the control room.
        Only with that remote's token, for its own client and camera."""
        token = request.headers.get("X-Device-Token", "")
        dev = registry.device_by_token(security.token_hash(token)) if token else None
        if not dev or (dev["client_id"], dev["camera_id"]) != (data.get("client"), data.get("camera")):
            error(403, "device not authorised")
        lines = data.get("lines")
        if not isinstance(lines, list) or len(lines) > MAX_LOG_LINES or not all(isinstance(x, str) for x in lines):
            error(400, f"lines: a list of up to {MAX_LOG_LINES} strings")
        registry.add_device_log(dev["id"], lines)
        return {"status": "ok"}

    @r.get("/start-agent.sh", response_class=PlainTextResponse)
    def start_agent():
        return PlainTextResponse(script("start-agent.sh"), headers=NO_CACHE)

    @r.get("/install.sh", response_class=PlainTextResponse)
    def install():
        return PlainTextResponse(script("install.sh").replace("__CENTRAL_URL__", public_url), headers=NO_CACHE)

    return r
