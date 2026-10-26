"""Where is my server? Asked by MK15 remotes and OBS launchers, never by browsers.

Every device has its own token, made in the admin room and revocable there. A token
only works for the one client and camera it was made for.

  GET /api/discover/remote?client=..&camera=..     X-Device-Token
    200 {"server_state": "running", "api_base": "http://<ip>:5000", "api_key": "...",
         "video_source": "laptop"}
        with "video_source": "remote" also the video ingest, as the launcher gets it:
         "stream", "server", "stream_key", "ingest_url"
    200 {"server_state": "stopped"}  (or pending / stopping / ...)
    403 token unknown, revoked, or for another client/camera/kind
    404 camera not registered

  GET /api/discover/launcher?client=..&camera=..   X-Device-Token
    200 {"server_state": "running", "server": "rtmp://<ip>:1935/",
         "stream_key": "<stream>?user=publisher&pass=..", "ingest_url": server + stream_key}
    200 {"server_state": "video_from_remote", "stream": ..}  this camera's MK15 sends the video
    (only OBS with this password can send video to the server)

Each camera's video comes from one sender only (cameras.video_source, set in the control
room): mediamtx lets a new publisher take a stream over, so two would keep cutting each
other off. Only the chosen one is given the publish password.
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
        source = cam["video_source"] or "laptop"
        try:
            key = secrets.api_key(client)
            password = secrets.publish_password(client) if source == "remote" else None
        except CloudError:
            error(503, "try again shortly")       # the remote keeps its last known server
        if not key:
            return {"server_state": "not_configured"}
        out = {"server_state": "running", "api_base": f"http://{view['ip']}:{API_PORT}",
               "api_key": key, "stale": view["stale"], "video_source": source}
        if source == "remote" and password:
            out.update(ingest(view["ip"], cam["stream"], password))
        return out

    @r.get("/launcher")
    def launcher(request: Request, client: str, camera: str):
        cam, view = resolve(request, client, camera, "launcher")
        if (cam["video_source"] or "laptop") != "laptop":
            return {"server_state": "video_from_remote", "stream": cam["stream"]}
        if view["state"] != "running" or not view["ip"]:
            return {"server_state": view["state"], "stream": cam["stream"]}
        try:
            password = secrets.publish_password(client)
        except CloudError:
            error(503, "try again shortly")
        if not password:
            return {"server_state": "not_configured", "stream": cam["stream"]}
        return {"server_state": "running", "stale": view["stale"], **ingest(view["ip"], cam["stream"], password)}

    return r


def ingest(ip, stream, password):
    """Where and how to send a camera's video (what OBS and the MK15 fill in)."""
    server = f"rtmp://{ip}:{RTMP_PORT}/"
    key = f"{stream}?user=publisher&pass={password}"
    return {"stream": stream, "server": server, "stream_key": key, "ingest_url": server + key}
