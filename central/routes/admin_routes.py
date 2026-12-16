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
  POST /admin/api/clients/{id}/portal-password   {password} or {generate: true} -> the password
  GET  /admin/api/clients/{id}/portal-password   the client's current password (audited)
  GET  /admin/api/clients/{id}/api-key     reveal (audited)
  POST /admin/api/servers/{id}/start | /stop
  GET  /admin/api/agent/releases     POST /admin/api/agent/publish     POST /admin/api/agent/current {version}
  GET  /admin/api/audit
  GET  /admin/api/admins                   who can sign in to the control room (never their passwords)
  POST /admin/api/admins                   {username, password}: add an admin, or reset one's password
  POST /admin/api/admins/{name}/remove     not yourself, never the last one
  GET  /admin/api/costs?fresh=1            the AWS bill, this month and last: per client, shared, credits, tax
  GET  /admin/api/clients/{id}/costs?fresh=1  one client's part of it
  GET  /admin/api/clients/{id}                          one client's page
  POST /admin/api/clients/{id}/deploy                   deploy this client's version to its servers
  GET  /admin/api/clients/{id}/code/{edge|agent}/versions
  GET  /admin/api/clients/{id}/code/{edge|agent}/{version}/files      (and /file?path=)
  POST /admin/api/clients/{id}/code/{edge|agent}       {base_version, changes: {path: text}, note}
  POST /admin/api/clients/{id}/code/{edge|agent}/use   {version | null}
"""

import re

from fastapi import APIRouter, Depends, Request, Response

from .. import client_passwords, security, sizing
from ..deps import apk_response, client_ip, error, exe_response, json_object, same_site_only, user_errors
from ..cloud import CloudError
from ..mission_planner_addon import build_installer as mission_planner_addon_installer
from ..registry import ADMIN_NAME, INSTANCE_ID

COOKIE = "agro_admin"
SESSION_S = 8 * 3600
MIN_PASSWORD = 10


def build(registry, fleet, secrets, status, releases, edge_releases, ops, signer, throttle, settings, setup,
          costs=None):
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
        ov = status.overview()
        for c in ov["clients"]:                 # the code version each client's servers should run
            c["edge_in_use"] = (edge_releases.version_for(c) or {}).get("version")
        return {**ov,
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
        client_id = str(data.get("id", "")).strip().lower()
        if registry.client(client_id):
            error(409, f"client ID '{client_id}' is already taken - choose another")
        with user_errors():
            c = registry.create_client(client_id, data.get("name"), data.get("plan"), data.get("cameras", 1))
        registry.log(user, "create_client", c["id"], f"{c['plan']} x{c['cameras']}")
        # its website password: made here, shown to the admin, kept so it can be looked up later
        password = client_passwords.new_password(c["id"])
        try:
            client_passwords.save(registry, secrets, c["id"], password)
            registry.log(user, "set_portal_password", c["id"], "generated")
        except CloudError:
            password = None                       # the admin sets one from the client's page
        return {**registry.client(c["id"]), "portal_password": password,
                "recommended": sizing.recommend(c["plan"], c["cameras"])}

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
        setup.ensure_for_camera(client_id, cam["camera_id"], user)      # its PC file + MK15, in the portal
        return cam

    @r.post("/clients/{client_id}/cameras/{camera_id}/video-source")
    def set_video_source(client_id: str, camera_id: str, data=Depends(json_object), user=Depends(admin)):
        """Laptop (OBS) or MK15 remote sends this camera's video; the other stands down
        within ~30 s (each asks central again on that schedule)."""
        client_or_404(client_id)
        with user_errors():
            cam = registry.set_video_source(client_id, camera_id, str(data.get("source", "")))
        registry.log(user, "set_video_source", client_id, f"{camera_id} {cam['video_source']}")
        return cam

    @r.post("/clients/{client_id}/devices")
    def add_device(client_id: str, data=Depends(json_object), user=Depends(admin)):
        client_or_404(client_id)
        with user_errors():
            dev, token = setup.create_device(client_id, str(data.get("camera_id", "")), data.get("kind"),
                                             data.get("label"))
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

    def device_or_404(device_id):
        dev = registry.device(device_id)
        if not dev:
            error(404, "no such device")
        return dev

    @r.get("/remote-app.apk")
    def remote_app(user=Depends(admin)):
        return apk_response(settings.remote_apk)

    @r.get("/mission-planner-addon.cmd")
    def mission_planner_addon(user=Depends(admin)):
        """One file that installs the Agrocast add-on into Mission Planner on a laptop (double-click)."""
        from fastapi.responses import Response
        name, data = mission_planner_addon_installer()
        return Response(content=data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})

    @r.get("/devices/{device_id}/setup.exe")
    def device_setup_exe(device_id: int, user=Depends(admin)):
        with user_errors():
            name, data = setup.setup_exe(device_or_404(device_id))
        return exe_response(name, data)

    @r.post("/devices/{device_id}/pairing-code")
    def device_pairing_code(device_id: int, user=Depends(admin)):
        dev = device_or_404(device_id)
        with user_errors():
            out = setup.pairing_code(dev, user)
        registry.log(user, "pairing_code", dev["client_id"], f"MK15 #{device_id} {dev['camera_id']}")
        return out

    @r.get("/devices/{device_id}/log")
    def device_log(device_id: int, user=Depends(admin)):
        """What this remote reported about itself, newest last."""
        device_or_404(device_id)
        return {"lines": registry.device_log(device_id)}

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
        generate = bool(data.get("generate"))
        password = client_passwords.new_password(client_id) if generate else str(data.get("password", ""))
        if len(password) < MIN_PASSWORD:
            error(400, f"use at least {MIN_PASSWORD} characters")
        with user_errors():
            client_passwords.save(registry, secrets, client_id, password)
        registry.log(user, "set_portal_password", client_id, "generated" if generate else None)
        return {"status": "ok", "password": password}

    @r.get("/clients/{client_id}/portal-password")
    def show_portal_password(client_id: str, user=Depends(admin)):
        client_or_404(client_id)
        with user_errors():
            password = client_passwords.current(secrets, client_id)
        registry.log(user, "reveal_portal_password", client_id)
        return {"password": password, "set": bool(registry.client(client_id)["has_portal_password"])}

    @r.post("/clients/{client_id}/delete")
    def delete_client(client_id: str, data=Depends(json_object), user=Depends(admin)):
        client_or_404(client_id)
        if str(data.get("confirm", "")).strip() != client_id:
            error(400, f"type the client ID ({client_id}) to confirm")
        with user_errors():
            return ops.delete_client(client_id, user, bool(data.get("terminate_servers", True)))

    @r.post("/clients/{client_id}/view-as")
    def view_as(client_id: str, response: Response, user=Depends(admin)):
        """Open this client's own panel, exactly as they see it (logged)."""
        from . import portal_routes
        client_or_404(client_id)
        response.set_cookie(portal_routes.COOKIE, signer.issue("portal", client_id, portal_routes.SESSION_S),
                            max_age=portal_routes.SESSION_S, httponly=True, secure=settings.cookie_secure,
                            samesite="lax", path="/api/portal")
        registry.log(user, "open_client_panel", client_id)
        return {"go": "/portal/"}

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
        try:
            getattr(fleet, action)(server["instance_id"])
        except CloudError as e:
            if "VcpuLimitExceeded" in str(e):
                # this AWS account may run fewer vCPUs of this kind at once than the size needs
                limit = re.search(r"vCPU limit of (\d+)", str(e))
                need = sizing.VCPUS.get(server["instance_type"])
                error(503, f"AWS won't start {server['instance_type'] or 'this size'}"
                           + (f" ({need} vCPUs)" if need else "") + ": this AWS account may run only "
                           + (f"{limit.group(1)} vCPUs" if limit else "a limited number of vCPUs")
                           + " of these servers at once. Press Size and pick one within the limit, or ask AWS "
                             "for more: AWS Console > Service Quotas > Amazon EC2 > \"Running On-Demand G and VT "
                             "instances\" > Request increase.")
            if "InsufficientInstanceCapacity" in str(e):
                # AWS has none of this size left in the server's zone (often, for GPU servers)
                error(503, f"AWS has no spare {server['instance_type'] or 'servers of this size'} in this "
                           "server's zone right now. Press Start again in a few minutes, or press Size and "
                           "start it one size bigger for today (then Back to usual size after stopping).")
            error(503, f"AWS: {e}")
        registry.log(user, f"{action}_server", server["client_id"], server["instance_id"])
        return {"server_id": server_id, **status.server_view(server)}

    @r.post("/servers/{server_id}/start")
    def start(server_id: int, user=Depends(admin)):
        return server_action(server_id, user, "start")

    @r.post("/servers/{server_id}/stop")
    def stop(server_id: int, user=Depends(admin)):
        return server_action(server_id, user, "stop")

    @r.post("/servers/{server_id}/reserve")
    def reserve(server_id: int, user=Depends(admin)):
        """Have AWS hold one machine of this server's size in its zone: Start then always works.
        Billed by the hour until cancelled, running or not."""
        server = registry.server(server_id)
        if not server:
            error(404, "no such server")
        if fleet.reservations().get(server["instance_id"]):
            error(409, "This server already has a reservation")
        try:
            rid = fleet.reserve(server["instance_id"], server["client_id"])
        except CloudError as e:
            if "InsufficientInstanceCapacity" in str(e):
                error(503, "AWS has no spare server of this size to reserve in this zone right now either. "
                           "Try again later (book the evening before a flight); once reserved, Start always works.")
            error(503, f"AWS: {e}")
        registry.log(user, "reserve_server", server["client_id"], f"{server['instance_id']} {rid}")
        return {"server_id": server_id, "reservation": fleet.reservations().get(server["instance_id"]) or {"id": rid}}

    @r.post("/servers/{server_id}/unreserve")
    def unreserve(server_id: int, user=Depends(admin)):
        server = registry.server(server_id)
        if not server:
            error(404, "no such server")
        rv = fleet.reservations().get(server["instance_id"])
        if not rv:
            error(404, "This server has no reservation")
        with user_errors():
            fleet.cancel_reservation(rv["id"])
        registry.log(user, "unreserve_server", server["client_id"], f"{server['instance_id']} {rv['id']}")
        return {"server_id": server_id, "reservation": None}

    @r.post("/servers/{server_id}/size")
    def resize(server_id: int, data=Depends(json_object), user=Depends(admin)):
        """Switch a stopped server to another size ({"instance_type"}), or back to the size it
        normally runs at ({"usual": true}). {"make_usual": true}: the new size becomes its usual."""
        server = registry.server(server_id)
        if not server:
            error(404, "no such server")
        view = status.server_view(server)
        if view["stale"]:
            error(503, "AWS can't be reached right now: try again in a minute")
        if view["state"] != "stopped":
            error(409, "Stop the server first: AWS changes the size of stopped servers only")
        current = view["instance_type"]
        usual = server.get("usual_type") or current
        target = usual if data.get("usual") else str(data.get("instance_type", ""))
        if target not in sizing.sizes_for(server["role"]):
            error(400, f"size must be one of {', '.join(sizing.sizes_for(server['role']))}")
        limit, need = fleet.vcpu_limit(sizing.quota_code(target)), sizing.VCPUS.get(target)
        if limit is not None and need and need > limit and not data.get("usual"):
            # AWS would take the new size, then refuse to start it: don't leave it stuck there
            error(400, f"{target} needs {need} vCPUs, but this AWS account may run only {limit} of these at "
                       "once: AWS would refuse to start it. Ask AWS for more first (Service Quotas > Amazon EC2 "
                       "> \"Running On-Demand G and VT instances\").")
        if target != current:
            with user_errors():
                fleet.resize(server["instance_id"], target)
        if data.get("make_usual"):
            usual = target
        registry.record_size(server_id, target, usual)
        registry.log(user, "resize_server", server["client_id"], f"{server['instance_id']} {current} -> {target}"
                     + (" (usual)" if target == usual else f" (usual {usual})"))
        return {"server_id": server_id, "usual_type": usual, **status.server_view(registry.server(server_id))}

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

    # ---------------------------------------------------------------- what each client costs
    @r.get("/costs")
    def all_costs(fresh: int = 0, user=Depends(admin)):
        try:
            return costs.bill(fresh=bool(fresh))
        except CloudError as e:
            error(503, f"AWS did not answer: {e}")

    @r.get("/clients/{client_id}/costs")
    def client_costs(client_id: str, fresh: int = 0, user=Depends(admin)):
        client_or_404(client_id)
        try:
            return costs.client(client_id, fresh=bool(fresh))
        except CloudError as e:
            error(503, f"AWS did not answer: {e}")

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

    # ---------------------------------------------------------------- one client's page and code
    @r.get("/clients/{client_id}")
    def client_page(client_id: str, user=Depends(admin)):
        client_or_404(client_id)
        ov = status.overview()
        c = next(x for x in ov["clients"] if x["id"] == client_id)
        edge_rel = edge_releases.version_for(registry.client(client_id))
        agent_rel = releases.version_for(registry.client(client_id))
        c["code"] = {"edge": edge_rel, "agent": agent_rel}
        c["jobs"] = [j for j in registry.jobs(200) if (j["target"] or "").split(" ")[0] == client_id][:20]
        c["audit"] = [e for e in registry.audit(300) if e["target"] == client_id][:30]
        return {"client": c, "aws_reachable": ov["aws_reachable"]}

    @r.post("/clients/{client_id}/deploy")
    def deploy_client(client_id: str, user=Depends(admin)):
        client_or_404(client_id)
        with user_errors():
            return {"jobs": ops.deploy_all(user, client_id)}

    def store(component):
        if component not in ("edge", "agent"):
            error(404, "component is edge or agent")
        return edge_releases if component == "edge" else releases

    def visible_version(client_id, component, version):
        """A version this client may see: a shared one or its own, never another client's."""
        rel = store(component).release(version)
        if not rel or rel["client_id"] not in (None, client_id):
            error(404, "no such version for this client")
        return rel

    @r.get("/clients/{client_id}/code/{component}/versions")
    def code_versions(client_id: str, component: str, user=Depends(admin)):
        client_or_404(client_id)
        st = store(component)
        current = st.version_for(registry.client(client_id))
        shared = st.current()
        rows = registry.releases_for(st.component, client_id)
        return {"in_use": current and current["version"], "shared_current": shared and shared["version"],
                "versions": rows}

    @r.get("/clients/{client_id}/code/{component}/{version}/files")
    def code_files(client_id: str, component: str, version: str, user=Depends(admin)):
        client_or_404(client_id)
        visible_version(client_id, component, version)
        with user_errors():
            return {"files": store(component).file_list(version)}

    @r.get("/clients/{client_id}/code/{component}/{version}/file")
    def code_file(client_id: str, component: str, version: str, path: str, user=Depends(admin)):
        client_or_404(client_id)
        visible_version(client_id, component, version)
        with user_errors():
            return {"path": path, "text": store(component).read_file(version, path)}

    @r.post("/clients/{client_id}/code/{component}")
    def code_save(client_id: str, component: str, data=Depends(json_object), user=Depends(admin)):
        """Save edited files as a NEW version for this client only, and make it the one its
        servers (or remotes) use. Press Deploy to send it to the servers."""
        client_or_404(client_id)
        base = str(data.get("base_version", ""))
        visible_version(client_id, component, base)
        changes = data.get("changes")
        if not isinstance(changes, dict) or not all(isinstance(v, str) for v in changes.values()):
            error(400, "changes: {path: text}")
        st = store(component)
        with user_errors():
            rel = st.publish_edit(base, changes, user, client_id, str(data.get("note", "")))
            registry.set_client_version(client_id, st.component, rel["version"])
        registry.log(user, f"edit_{component}_code", client_id, f"{rel['version']} from {base}: {rel['note']}")
        return rel

    @r.post("/clients/{client_id}/code/{component}/use")
    def code_use(client_id: str, component: str, data=Depends(json_object), user=Depends(admin)):
        client_or_404(client_id)
        st = store(component)
        version = data.get("version") or None
        if version:
            visible_version(client_id, component, version)
        with user_errors():
            registry.set_client_version(client_id, st.component, version)
        registry.log(user, f"use_{component}_version", client_id, version or "shared")
        return {"in_use": (st.version_for(registry.client(client_id)) or {}).get("version")}

    @r.get("/audit")
    def audit(limit: int = 100, user=Depends(admin)):
        return {"entries": registry.audit(min(max(limit, 1), 1000))}

    # ---------------------------------------------------------------- admins
    @r.get("/admins")
    def admins(user=Depends(admin)):
        return {"admins": registry.admins(), "you": user}

    @r.post("/admins")
    def save_admin(data=Depends(json_object), user=Depends(admin)):
        name, password = str(data.get("username", "")).strip(), str(data.get("password", ""))
        if not ADMIN_NAME.fullmatch(name):
            error(400, "username: 2-40 letters, digits or . _ @ - (no spaces)")
        if len(password) < security.MIN_ADMIN_PASSWORD:
            error(400, f"use at least {security.MIN_ADMIN_PASSWORD} characters")
        exists = bool(registry.admin_password_hash(name))
        if not exists and registry.client(name.lower()):
            error(409, f"{name} is a client ID; pick another username")    # one sign-in box for both
        registry.add_admin(name, security.hash_password(password))
        registry.log(user, "reset_admin_password" if exists else "add_admin", name)
        return {"status": "reset" if exists else "added", "username": name}

    @r.post("/admins/{name}/remove")
    def remove_admin(name: str, user=Depends(admin)):
        if name == user:
            error(400, "you can't remove yourself; ask another admin")
        with user_errors():
            registry.remove_admin(name)
        registry.log(user, "remove_admin", name)
        return {"status": "removed"}

    return r
