"""Where is my server? Asked by MK15 remotes and OBS launchers, never by browsers.

Every device has its own token, made in the admin room and revocable there. A token
only works for the one client and camera it was made for.

  GET /api/discover/remote?client=..&camera=..     X-Device-Token
    200 {"server_state": "running", "api_base": "http://<ip>:5000", "api_key": "..."}
    200 {"server_state": "stopped"}  (or pending / stopping / ...)
    403 token unknown, revoked, or for another client/camera/kind
    404 camera not registered

  GET /api/discover/launcher?client=..&camera=..   X-Device-Token
    200 {"server_state": "running", "server": "rtmp://<ip>:1935/",
         "stream_key": "<stream>?user=publisher&pass=..", "ingest_url": server + stream_key}
    (only OBS with this password can send video to the server)
"""

import logging

from fastapi import APIRouter, Request

from .. import security
from ..cloud import CloudError
from ..deps import error
from ..edge_client import API_PORT, RTMP_PORT

log = logging.getLogger("discover")


def build(registry, status, secrets):
    r = APIRouter(prefix="/api/discover")

    def resolve(request, client, camera, kind):
        token = request.headers.get("X-Device-Token", "")
        dev = registry.device_by_token(security.token_hash(token)) if token else None
        if not dev or (dev["kind"], dev["client_id"], dev["camera_id"]) != (kind, client, camera):
            error(403, "device not authorised")
        cam = registry.camera(client, camera)
        if not cam:
            error(404, "camera not registered")
        try:
            registry.touch_device(dev["id"])      # "last seen" in the admin room; not critical
        except Exception:
            log.exception("could not record device last-seen")
        server = registry.server(cam["server_id"])
        return cam, status.server_view(server)

    @r.get("/remote")
    def remote(request: Request, client: str, camera: str):
        cam, view = resolve(request, client, camera, "remote")
        if view["state"] != "running" or not view["ip"]:
            return {"server_state": view["state"]}
        try:
            key = secrets.api_key(client)
        except CloudError:
            error(503, "try again shortly")       # the remote keeps its last known server
        if not key:
            return {"server_state": "not_configured"}
        return {"server_state": "running", "api_base": f"http://{view['ip']}:{API_PORT}",
                "api_key": key, "stale": view["stale"]}

    @r.get("/launcher")
    def launcher(request: Request, client: str, camera: str):
        cam, view = resolve(request, client, camera, "launcher")
        if view["state"] != "running" or not view["ip"]:
            return {"server_state": view["state"], "stream": cam["stream"]}
        try:
            password = secrets.publish_password(client)
        except CloudError:
            error(503, "try again shortly")
        if not password:
            return {"server_state": "not_configured", "stream": cam["stream"]}
        server = f"rtmp://{view['ip']}:{RTMP_PORT}/"
        key = f"{cam['stream']}?user=publisher&pass={password}"
        return {"server_state": "running", "stream": cam["stream"], "stale": view["stale"],
                "server": server, "stream_key": key, "ingest_url": server + key}

    return r
