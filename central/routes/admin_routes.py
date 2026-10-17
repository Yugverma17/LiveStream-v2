"""The admin control room's API. Every action needs an admin session and is written to
the audit log (who, what, when).

  POST /admin/api/login | /logout          GET /admin/api/me
  GET  /admin/api/overview                 every client, server state + live IP + edge lights
  GET  /admin/api/sizing?plan=&cameras=    which server(s) to use
  POST /admin/api/clients                  {id, name, plan, cameras}
  POST /admin/api/clients/{id}/servers     {instance_id, role}: attach an existing EC2 server
  POST /admin/api/clients/{id}/cameras     {camera_id, name, stream, server_id}
  POST /admin/api/clients/{id}/devices     {kind: remote|launcher, camera_id, label} -> token ONCE
  POST /admin/api/devices/{id}/revoke
  POST /admin/api/clients/{id}/portal-password   {password}
  GET  /admin/api/clients/{id}/api-key     reveal (audited)
  POST /admin/api/servers/{id}/start | /stop
  GET  /admin/api/agent/releases     POST /admin/api/agent/publish     POST /admin/api/agent/current {version}
  GET  /admin/api/audit
"""

from fastapi import APIRouter, Depends, Request, Response

from .. import security, sizing
from ..deps import client_ip, error, json_object, same_site_only, user_errors
from ..registry import INSTANCE_ID

COOKIE = "agro_admin"
SESSION_S = 8 * 3600
MIN_PASSWORD = 10


def build(registry, fleet, secrets, status, releases, edge_releases, ops, signer, throttle, settings):
    r = APIRouter(prefix="/admin/api", dependencies=[Depends(same_site_only)])

    def admin(request: Request):
        user = signer.verify(request.cookies.get(COOKIE), "admin")
        if not user or not registry.admin_password_hash(user):
            error(401, "please log in")
        return user

    def client_or_404(client_id):
        c = registry.client(client_id)
        if not c:
            error(404, "no such client")
        return c

    # ---------------------------------------------------------------- session
    @r.post("/login")
    def login(request: Request, response: Response, data=Depends(json_object)):
        user, password = str(data.get("username", "")), str(data.get("password", ""))
        key = (client_ip(request), "admin", user)
        if throttle.blocked(key):
            error(429, "too many attempts, try again in a few minutes")
        if not security.verify_password(password, registry.admin_password_hash(user)):
            throttle.failed(key)
            registry.log(user or "?", "login_failed", detail=client_ip(request))
            error(401, "wrong username or password")
        throttle.succeeded(key)
        registry.log(user, "login", detail=client_ip(request))
        response.set_cookie(COOKIE, signer.issue("admin", user, SESSION_S), max_age=SESSION_S,
                            httponly=True, secure=settings.cookie_secure, samesite="strict", path="/admin")
        return {"status": "ok", "user": user}

    @r.post("/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE, path="/admin")
        return {"status": "ok"}

    @r.get("/me")
    def me(user=Depends(admin)):
        return {"user": user}

    # ---------------------------------------------------------------- overview
    @r.get("/overview")
    def overview(user=Depends(admin)):
        edge_rel, agent_rel = edge_releases.current(), releases.current()
        return {**status.overview(),
                "releases": {"edge": edge_rel and edge_rel["version"], "gimbal_agent": agent_rel and agent_rel["version"]},
                "jobs": registry.jobs(15)}

    @r.get("/sizing")
    def sizing_(plan: str, cameras: int, user=Depends(admin)):
        if plan not in ("live", "ai"):
            error(400, "plan is live or ai")
        return {"servers": sizing.recommend(plan, cameras)}

    # ---------------------------------------------------------------- clients
    @r.post("/clients")
    def create_client(data=Depends(json_object), user=Depends(admin)):
        with user_errors():
            c = registry.create_client(str(data.get("id", "")).strip(), data.get("name"),
                                       data.get("plan"), data.get("cameras", 1))
        registry.log(user, "create_client", c["id"], f"{c['plan']} x{c['cameras']}")
        return {**c, "recommended": sizing.recommend(c["plan"], c["cameras"])}

    @r.post("/clients/{client_id}/servers")
    def attach_server(client_id: str, data=Depends(json_object), user=Depends(admin)):
        client_or_404(client_id)
        instance_id = str(data.get("instance_id", "")).strip()
        role = data.get("role")
        with user_errors():
            if not INSTANCE_ID.fullmatch(instance_id):
                raise ValueError("instance id looks like i-0123456789abcdef0")
            inst = fleet.describe([instance_id])[instance_id]
            if inst.state in ("missing", "terminated", "shutting-down"):
                raise ValueError(f"{instance_id} not found in this AWS account/region")
            server = registry.add_server(client_id, instance_id, role, inst.instance_type)
            # a "last known" from the start, in case AWS can't be reached later
            registry.record_seen(instance_id, inst.state, inst.public_ip if inst.state == "running" else None)
            fleet.tag_for_client(instance_id, client_id, role)
            secrets.ensure_api_key(client_id)           # in Parameter Store, read by the edge at boot
        secrets.ensure_publish_password(client_id)
        registry.log(user, "attach_server", client_id, instance_id)
        return server

    @r.post("/clients/{client_id}/cameras")
    def add_camera(client_id: str, data=Depends(json_object), user=Depends(admin)):
        client_or_404(client_id)
        with user_errors():
            cam = registry.add_camera(client_id, str(data.get("camera_id", "")), data.get("name"),
                                      str(data.get("stream", "")), int(data.get("server_id", 0)))
        registry.log(user, "add_camera", client_id, cam["camera_id"])
        return cam

    @r.post("/clients/{client_id}/devices")
    def add_device(client_id: str, data=Depends(json_object), user=Depends(admin)):
        client_or_404(client_id)
        token = security.new_device_token()
        with user_errors():
            dev = registry.add_device(client_id, str(data.get("camera_id", "")), data.get("kind"),
                                      data.get("label"), security.token_hash(token))
        registry.log(user, "add_device", client_id, f"{dev['kind']} #{dev['id']} {dev['camera_id']}")
        out = {**dev, "token": token, "note": "shown once - copy it now"}
        if dev["kind"] == "remote":
            if not releases.current():                 # the remote would have nothing to install
                with user_errors():
                    rel = releases.publish(settings.agent_source, user)
                registry.log(user, "publish_agent", rel["version"], "automatic, first remote")
            out["install_command"] = (f"curl -fsSL {settings.public_url}/api/agent/install.sh | "
                                      f"bash -s -- {client_id} {dev['camera_id']} {token}")
        else:                                   # saved next to the launcher as agrocast-launcher.json
            out["launcher_config"] = {"central_url": settings.public_url, "client": client_id,
                                      "camera_id": dev["camera_id"], "device_token": token}
        return out

    @r.post("/devices/{device_id}/revoke")
    def revoke_device(device_id: int, user=Depends(admin)):
        dev = registry.device(device_id)
        if not dev:
            error(404, "no such device")
        with user_errors():
            registry.revoke_device(device_id)
        registry.log(user, "revoke_device", dev["client_id"], f"#{device_id}")
        return {"status": "revoked"}

    @r.post("/clients/{client_id}/portal-password")
    def portal_password(client_id: str, data=Depends(json_object), user=Depends(admin)):
        client_or_404(client_id)
        password = str(data.get("password", ""))
        if len(password) < MIN_PASSWORD:
            error(400, f"use at least {MIN_PASSWORD} characters")
        registry.set_portal_password(client_id, security.hash_password(password))
        registry.log(user, "set_portal_password", client_id)
        return {"status": "ok"}

    @r.get("/clients/{client_id}/api-key")
    def reveal_api_key(client_id: str, user=Depends(admin)):
        client_or_404(client_id)
        with user_errors():
            key = secrets.api_key(client_id)
        if not key:
            error(404, "no key yet - attach a server first")
        registry.log(user, "reveal_api_key", client_id)
        return {"api_key": key, "parameter": secrets.parameter_name(client_id)}

    # ---------------------------------------------------------------- servers
    def server_action(server_id, user, action):
        server = registry.server(server_id)
        if not server:
            error(404, "no such server")
        with user_errors():
            getattr(fleet, action)(server["instance_id"])
        registry.log(user, f"{action}_server", server["client_id"], server["instance_id"])
        return {"server_id": server_id, **status.server_view(server)}

    @r.post("/servers/{server_id}/start")
    def start(server_id: int, user=Depends(admin)):
        return server_action(server_id, user, "start")

    @r.post("/servers/{server_id}/stop")
    def stop(server_id: int, user=Depends(admin)):
        return server_action(server_id, user, "stop")

    # ---------------------------------------------------------------- agent releases
    @r.get("/agent/releases")
    def agent_releases(user=Depends(admin)):
        return {"releases": releases.list()}

    @r.post("/agent/publish")
    def agent_publish(user=Depends(admin)):
        with user_errors():
            rel = releases.publish(settings.agent_source, user)
        registry.log(user, "publish_agent", rel["version"])
        return rel

    @r.post("/agent/current")
    def agent_current(data=Depends(json_object), user=Depends(admin)):
        version = str(data.get("version", ""))
        with user_errors():
            releases.set_current(version)
        registry.log(user, "set_agent_version", version)
        return {"current": version}

    @r.post("/clients/{client_id}/auto-stop")
    def auto_stop(client_id: str, data=Depends(json_object), user=Depends(admin)):
        minutes = data.get("minutes")
        with user_errors():
            registry.set_auto_stop(client_id, None if minutes in (None, "", 0) else int(minutes))
        registry.log(user, "set_auto_stop", client_id, str(minutes))
        return {"auto_stop_minutes": registry.client(client_id)["auto_stop_minutes"]}

    # ---------------------------------------------------------------- provisioning and deploys
    @r.post("/clients/{client_id}/provision")
    def provision(client_id: str, data=Depends(json_object), user=Depends(admin)):
        specs = data.get("servers")
        if specs is not None:
            if not isinstance(specs, list) or not all(isinstance(s, dict) for s in specs):
                error(400, "servers: a list of {instance_type, cameras}")
            specs = [{"instance_type": str(s.get("instance_type")), "cameras": int(s.get("cameras", 1)),
                      **({"role": s["role"]} if s.get("role") else {})} for s in specs]
        with user_errors():
            return ops.provision(client_id, user, specs)

    @r.post("/servers/{server_id}/deploy")
    def deploy(server_id: int, data=Depends(json_object), user=Depends(admin)):
        with user_errors():
            return {"job": ops.deploy(server_id, user, data.get("version") or None)}

    @r.post("/deploy-all")
    def deploy_all(data=Depends(json_object), user=Depends(admin)):
        with user_errors():
            return {"jobs": ops.deploy_all(user, data.get("client_id") or None)}

    @r.get("/servers/{server_id}/units")
    def units(server_id: int, user=Depends(admin)):
        with user_errors():
            return {"units": ops.units(server_id)}

    @r.get("/servers/{server_id}/logs")
    def logs(server_id: int, unit: str, lines: int = 200, user=Depends(admin)):
        with user_errors():
            return ops.logs(server_id, unit, lines)

    @r.post("/servers/{server_id}/restart")
    def restart(server_id: int, data=Depends(json_object), user=Depends(admin)):
        unit = str(data.get("unit", ""))
        with user_errors():
            out = ops.restart(server_id, unit)
        registry.log(user, "restart_service", str(server_id), unit)
        return out

    @r.get("/jobs")
    def jobs(user=Depends(admin)):
        return {"jobs": registry.jobs(50)}

    @r.get("/jobs/{job_id}")
    def job(job_id: int, user=Depends(admin)):
        j = registry.job(job_id)
        if not j:
            error(404, "no such job")
        return j

    @r.get("/edge/releases")
    def edge_list(user=Depends(admin)):
        return {"releases": edge_releases.list()}

    @r.post("/edge/publish")
    def edge_publish(user=Depends(admin)):
        with user_errors():
            rel = edge_releases.publish(settings.edge_source, user)
        registry.log(user, "publish_edge", rel["version"])
        return rel

    @r.post("/edge/current")
    def edge_current(data=Depends(json_object), user=Depends(admin)):
        version = str(data.get("version", ""))
        with user_errors():
            edge_releases.set_current(version)
        registry.log(user, "set_edge_version", version)
        return {"current": version}

    @r.get("/audit")
    def audit(limit: int = 100, user=Depends(admin)):
        return {"entries": registry.audit(min(max(limit, 1), 1000))}

    return r
