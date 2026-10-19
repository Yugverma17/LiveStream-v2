"""The client website's backend: login, "what do I have", and the proxy to the client's
own edge server. Replaces proxy.php.

What changes for safety:
  * the browser never sees an IP or an API key: it names a server or camera by id, and
    central adds the address and key itself;
  * a logged-in client can only reach ITS OWN servers (proxy.php forwarded to any IP
    given to it, for anyone);
  * video signalling (WHEP) is only forwarded to the client's own servers.
"""

import re

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool

from .. import client_passwords, security
from ..cloud import CloudError
from ..deps import (apk_response, client_ip, error, exe_response, json_object, limited_body, same_site_only,
                    user_errors)
from ..edge_client import API_PORT, WHEP_PORT, EdgeUnreachable

COOKIE = "agro_portal"
SESSION_S = 12 * 3600
MIN_PASSWORD = 10
STREAM = re.compile(r"[A-Za-z0-9_\-]{1,40}")
SAFE_PATH = re.compile(r"^[A-Za-z0-9_\-]+(/[A-Za-z0-9_\-]+)*$")
API_TIMEOUT_S = 8
WHEP_TIMEOUT_S = 12            # WHEP handshakes can take ~10 s (same as proxy.php)
# What an edge reply may be passed on as. Anything else (text/html, ...) goes out as a plain
# download, so an edge reply can never become a page running on livestreamxk.com.
RELAY_TYPES = ("application/json", "application/sdp")


def relay_type(content_type):
    base = (content_type or "").split(";")[0].strip().lower()
    return content_type if base in RELAY_TYPES else "application/octet-stream"


def build(registry, status, secrets, edge, signer, throttle, cookie_secure, setup=None, remote_apk=None):
    r = APIRouter(prefix="/api/portal", dependencies=[Depends(same_site_only)])

    def current_client(request: Request):
        client_id = signer.verify(request.cookies.get(COOKIE), "portal")
        if not client_id or not registry.client(client_id):
            error(401, "please log in")
        return client_id

    @r.post("/login")
    def login(request: Request, response: Response, data=Depends(json_object)):
        client_id, password = str(data.get("client", "")), str(data.get("password", ""))
        key = (client_ip(request), "portal", client_id)
        if throttle.blocked(key):
            error(429, "too many attempts, try again in a few minutes")
        if not security.verify_password(password, registry.portal_password_hash(client_id)):
            throttle.failed(key)
            error(401, "wrong client or password")
        throttle.succeeded(key)
        response.set_cookie(COOKIE, signer.issue("portal", client_id, SESSION_S), max_age=SESSION_S,
                            httponly=True, secure=cookie_secure, samesite="lax", path="/api/portal")
        return {"status": "ok", "client": client_id}

    @r.post("/password")
    def change_password(request: Request, data=Depends(json_object), client_id=Depends(current_client)):
        """The client changes their own password (admins see the new one in the control room)."""
        current, new = str(data.get("current", "")), str(data.get("new", ""))
        key = (client_ip(request), "password", client_id)
        if throttle.blocked(key):
            error(429, "too many attempts, try again in a few minutes")
        if not security.verify_password(current, registry.portal_password_hash(client_id)):
            throttle.failed(key)
            error(403, "current password is wrong")
        if len(new) < MIN_PASSWORD:
            error(400, f"use at least {MIN_PASSWORD} characters")
        if new == current:
            error(400, "the new password is the same as the old one")
        throttle.succeeded(key)
        with user_errors():
            client_passwords.save(registry, secrets, client_id, new)
        registry.log(client_id, "change_own_password", client_id, client_ip(request))
        return {"status": "ok"}

    # ---------------------------------------------------------------- setting up the client's devices
    def own_device(client_id, device_id):
        dev = registry.device(device_id)
        if not dev or dev["client_id"] != client_id or dev["revoked_at"]:
            error(404, "no such device")
        return dev

    @r.get("/devices")
    def devices(client_id=Depends(current_client)):
        """The drone PCs and MK15 remotes Agrocast prepared for this client."""
        cams = {c["camera_id"]: c["name"] for c in registry.cameras(client_id)}
        return {"devices": [{"id": d["id"], "kind": d["kind"], "label": d["label"], "camera_id": d["camera_id"],
                             "camera_name": cams.get(d["camera_id"], d["camera_id"]), "last_seen": d["last_seen"],
                             "ready": bool(registry.device_nonce(d["id"]))}
                            for d in registry.devices(client_id) if not d["revoked_at"]]}

    @r.get("/remote-app.apk")
    def remote_app(client_id=Depends(current_client)):
        """The Agrocast Remote app for MK15 remotes (the same for everyone; the pairing code
        makes it this client's)."""
        return apk_response(remote_apk)

    @r.get("/devices/{device_id}/setup.exe")
    def device_setup_exe(device_id: int, client_id=Depends(current_client)):
        with user_errors():
            name, data = setup.setup_exe(own_device(client_id, device_id))
        registry.log(client_id, "download_pc_setup", client_id, f"#{device_id}")
        return exe_response(name, data)

    @r.post("/devices/{device_id}/pairing-code")
    def device_pairing_code(device_id: int, client_id=Depends(current_client)):
        dev = own_device(client_id, device_id)
        with user_errors():
            out = setup.pairing_code(dev, client_id)
        registry.log(client_id, "pairing_code", client_id, f"MK15 #{device_id} {dev['camera_id']}")
        return out

    @r.post("/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE, path="/api/portal")
        return {"status": "ok"}

    @r.get("/session")
    def session(client_id=Depends(current_client)):
        c = registry.client(client_id)
        servers = registry.servers(client_id)
        views = status.server_views(servers)
        return {
            "client": client_id, "name": c["name"], "plan": c["plan"],
            "servers": [{"id": s["id"], "role": s["role"], "state": views[s["id"]]["state"]} for s in servers],
            "cameras": [{"camera_id": cam["camera_id"], "name": cam["name"], "stream": cam["stream"],
                         "server_id": cam["server_id"]} for cam in registry.cameras(client_id)],
        }

    def target(client_id, server_id):
        server = registry.server(server_id)
        if not server or server["client_id"] != client_id:
            error(404, "no such server")
        view = status.server_view(server)
        if view["state"] != "running" or not view["ip"]:
            error(503, f"server is {view['state']}")
        try:
            key = secrets.api_key(client_id)
        except CloudError:
            error(503, "try again shortly")
        if not key:
            error(503, "server not configured yet")
        return view["ip"], key

    def relay(client_id, server_id, method, port, path, query, body, content_type, timeout):
        # blocking (AWS lookup + HTTP to the edge): always run in the thread pool
        ip, key = target(client_id, server_id)
        try:
            code, ctype, content = edge.forward(method, ip, port, path, query, body, content_type, key, timeout)
        except EdgeUnreachable:
            error(502, "cannot reach the server")
        return Response(content=content, status_code=code, media_type=relay_type(ctype))

    @r.api_route("/edge/{server_id}/{path:path}", methods=["GET", "POST"])
    async def edge_api(server_id: int, path: str, request: Request, client_id=Depends(current_client)):
        if not SAFE_PATH.fullmatch(path):
            error(400, "bad path")
        body = await limited_body(request) if request.method == "POST" else None
        return await run_in_threadpool(relay, client_id, server_id, request.method, API_PORT, path,
                                       [(k, v) for k, v in request.query_params.multi_items()
                                        if k.lower() != "apikey"],          # never pass a browser's key on
                                       body,
                                       request.headers.get("content-type"), API_TIMEOUT_S)

    @r.post("/video/{server_id}/{stream}/whep")
    async def whep(server_id: int, stream: str, request: Request, client_id=Depends(current_client)):
        # any stream on the client's OWN server (cameras added from the portal included)
        if not STREAM.fullmatch(stream):
            error(400, "bad stream")
        body = await limited_body(request)
        return await run_in_threadpool(relay, client_id, server_id, "POST", WHEP_PORT, f"{stream}/whep",
                                       [], body, "application/sdp", WHEP_TIMEOUT_S)

    return r
