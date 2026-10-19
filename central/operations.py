"""What the admin's buttons actually do on AWS and on the servers.

  provision   new client -> right-sized server(s) from the launch template, cameras
              assigned, API key + video password created, then (background job) wait for
              it to boot and deploy the code. One click, no SSH, no .pem.
  deploy      push the current edge code version to a server (SSM Run Command running
              edge/boot/deploy.sh): verify, switch, restart, health-check, roll back.
  logs        the last lines of one service's log.
  restart     restart one service.

No secret ever goes into an SSM command (SSM keeps command text). The deploy script gets
two links signed by central that expire in 15 minutes and fetches the package and its
config itself, over HTTPS.
"""

import os
import re
import time

from . import sizing
from .cloud import CloudError
from .settings import REPO_ROOT

DEPLOY_SCRIPT = os.path.join(REPO_ROOT, "edge", "boot", "deploy.sh")
LINK_TTL_S = 15 * 60
BASE_UNITS = ("agrocast-api", "mediamtx", "agrocast-boot")
DEPLOY_LOG_UNIT = "deploy-log"
ALLOWED_TYPES = {t for _, t in sizing.LIVE + sizing.AI} | {"t3.xlarge", "g4dn.4xlarge", "g5.xlarge", "g5.2xlarge"}


def default_streams(count):
    """drone, drone2, drone3, ... (the names the original scripts used, so the remote's
    and the website's defaults keep working)."""
    return ["drone"] + [f"drone{i}" for i in range(2, count + 1)]


class Operations:
    def __init__(self, registry, fleet, secrets, commands, edge_releases, signer, jobs, status, settings,
                 sleep=time.sleep, clock=time.time, wait_every_s=10.0, wait_timeout_s=20 * 60):
        self.registry, self.fleet, self.secrets, self.commands = registry, fleet, secrets, commands
        self.edge_releases, self.signer, self.jobs, self.status = edge_releases, signer, jobs, status
        self.settings = settings
        self.sleep, self.clock = sleep, clock
        self.wait_every_s, self.wait_timeout_s = wait_every_s, wait_timeout_s
        self.setup = None                         # DeviceSetup, set by the app

    # ------------------------------------------------------------------ helpers
    def _server(self, server_id):
        server = self.registry.server(server_id)
        if not server:
            raise KeyError(f"server {server_id}")
        return server

    def _current_edge(self, actor):
        rel = self.edge_releases.current()
        if not rel:                                   # first time: publish what's on disk
            rel = self.edge_releases.publish(self.settings.edge_source, actor)
            self.registry.log(actor, "publish_edge", rel["version"], "automatic, first deploy")
        return rel

    def _edge_for(self, client_id, actor):
        """The code version this client's servers should run: its own, else the shared one."""
        self._current_edge(actor)
        return self.edge_releases.version_for(self.registry.client(client_id))

    def _wait(self, check, what, say):
        deadline = self.clock() + self.wait_timeout_s
        while True:
            try:
                if check():
                    return
            except CloudError as e:
                say(f"(AWS not answering yet: {e})")
            if self.clock() > deadline:
                raise RuntimeError(f"timed out waiting for {what}")
            self.sleep(self.wait_every_s)

    # ------------------------------------------------------------------ provision
    def provision(self, client_id, actor, specs=None):
        client = self.registry.client(client_id)
        if not client:
            raise KeyError(f"client {client_id}")
        if self.registry.servers(client_id) and not specs:
            # adding more (or replacing one that failed to launch) needs an explicit size
            raise ValueError("this client already has servers; give the server size to add another")
        specs = specs or sizing.recommend(client["plan"], client["cameras"])
        for spec in specs:
            if spec["instance_type"] not in ALLOWED_TYPES:
                raise ValueError(f"instance type {spec['instance_type']} not allowed")
            spec.setdefault("role", client["plan"])
            if spec["role"] not in self.settings.launch_templates:
                raise ValueError(f"no launch template for role {spec['role']}")
        if sum(int(s["cameras"]) for s in specs) < 1:
            raise ValueError("at least one camera")
        self._current_edge(actor)
        self.secrets.ensure_api_key(client_id)
        self.secrets.ensure_publish_password(client_id)

        # new cameras continue after the existing ones: drone, drone2, ... never reused
        taken = {c["stream"] for c in self.registry.cameras(client_id)}
        wanted = sum(int(s["cameras"]) for s in specs)
        streams = [s for s in default_streams(len(taken) + wanted + 1) if s not in taken][:wanted]
        number = len(taken)
        out = {"servers": [], "jobs": []}
        for spec in specs:
            iid = self.fleet.launch(self.settings.launch_templates[spec["role"]], spec["instance_type"],
                                    client_id, spec["role"])
            server = self.registry.add_server(client_id, iid, spec["role"], spec["instance_type"])
            self.registry.record_seen(iid, "pending", None)
            for _ in range(int(spec["cameras"])):
                stream, number = streams.pop(0), number + 1
                self.registry.add_camera(client_id, f"cam_{stream}", f"Drone {number}", stream, server["id"])
                if self.setup:                    # its drone PC file and MK15 entry, ready in the portal
                    self.setup.ensure_for_camera(client_id, f"cam_{stream}", actor)
            self.registry.log(actor, "provision_server", client_id, f"{iid} {spec['instance_type']}")
            job = self.jobs.submit("setup", f"{client_id} {iid}", actor,
                                   lambda say, sid=server["id"]: self._setup(sid, say))
            out["servers"].append(server)
            out["jobs"].append(job)
        return out

    def _setup(self, server_id, say):
        server = self._server(server_id)
        iid = server["instance_id"]
        say(f"waiting for {iid} to start")
        self._wait(lambda: self.status.server_view(server)["state"] == "running", "the server to start", say)
        say("waiting for the SSM agent on the server to come online")
        self._wait(lambda: self.commands.online(iid), "the SSM agent", say)
        self._deploy(server_id, say)

    # ------------------------------------------------------------------ deploy
    def deploy(self, server_id, actor, version=None):
        server = self._server(server_id)
        rel = self.edge_releases.release(version) if version else self._edge_for(server["client_id"], actor)
        if not rel:
            raise KeyError(f"version {version}")
        if rel["client_id"] not in (None, server["client_id"]):
            raise ValueError("that version was made for another client")
        self.registry.log(actor, "deploy", server["client_id"], f"{server['instance_id']} {rel['version']}")
        return self.jobs.submit("deploy", f"{server['client_id']} {server['instance_id']} {rel['version']}",
                                actor, lambda say: self._deploy(server_id, say, rel["version"]))

    def deploy_all(self, actor, client_id=None):
        """Every running server (of one client, or all), each with its own client's version."""
        self._current_edge(actor)
        servers = self.registry.servers(client_id)
        views = self.status.server_views(servers)
        return [self.deploy(s["id"], actor) for s in servers if views[s["id"]]["state"] == "running"]

    def _deploy(self, server_id, say, version=None):
        server = self._server(server_id)
        view = self.status.server_view(server)
        if view["state"] != "running":
            raise RuntimeError(f"server is {view['state']} - start it first")
        rel = (self.edge_releases.release(version) if version
               else self.edge_releases.version_for(self.registry.client(server["client_id"])))
        own = " (this client's own version)" if rel["client_id"] else ""
        say(f"deploying edge {rel['version']}{own} to {server['instance_id']}")
        res = self.commands.run_and_wait(server["instance_id"], self.deploy_script(server, rel),
                                         f"agrocast deploy {rel['version']}",
                                         # the first install on an AI server downloads the AI packages
                                         timeout_s=3600 if server["role"] == "ai" else 1800,
                                         sleep=self.sleep, clock=self.clock)
        for line in res["stdout"].splitlines()[-80:]:
            say(line)
        if res["status"] != "Success":
            for line in res["stderr"].splitlines()[-30:]:
                say(f"! {line}")
            say("Where it stopped: control room -> this server's Logs -> deploy-log")
            raise RuntimeError(f"deploy {res['status']}")
        self.registry.record_deployed(server_id, rel["version"])
        say(f"server {server['instance_id']} now runs {rel['version']}")

    def deploy_script(self, server, rel):
        token = self.signer.issue("edge", f"{server['id']}:{rel['version']}", LINK_TTL_S)
        base = self.settings.public_url
        with open(DEPLOY_SCRIPT, encoding="utf-8") as f:
            body = f.read().replace("\r\n", "\n")
        head = "\n".join([
            f"export AG_VERSION={rel['version']}",
            f"export AG_SHA256={rel['sha256']}",
            f"export AG_BUNDLE_URL='{base}/api/edge/bundle/{rel['version']}.tar.gz?t={token}'",
            f"export AG_CONFIG_URL='{base}/api/edge/config?t={token}'",
        ])
        # SSM runs commands with /bin/sh (dash on Ubuntu), which rejects bash-only lines such
        # as "set -o pipefail": hand the whole script to bash on its stdin. The quoted
        # delimiter means nothing inside is expanded by sh first.
        end = "AGROCAST_DEPLOY_SCRIPT_END"
        assert end not in body
        return f"exec bash <<'{end}'\n{head}\n{body}\n{end}\n"

    # ------------------------------------------------------------------ what the deploy script fetches
    def _link(self, token):
        """(server, version) for a valid link, else None."""
        subject = self.signer.verify(token, "edge")
        if not subject or ":" not in subject:
            return None
        sid, version = subject.split(":", 1)
        server = self.registry.server(int(sid)) if sid.isdigit() else None
        return (server, version) if server else None

    def edge_config(self, token):
        link = self._link(token)
        if not link:
            return None
        server, _ = link
        client_id = server["client_id"]
        cams = [c for c in self.registry.cameras(client_id) if c["server_id"] == server["id"]]
        return {"client": client_id, "role": server["role"], "server_id": server["id"],
                "central_url": self.settings.public_url,
                "api_key": self.secrets.ensure_api_key(client_id),
                "publish_pass": self.secrets.ensure_publish_password(client_id),
                "cameras": [{"stream": c["stream"], "name": c["name"]} for c in cams]}

    def bundle_allowed(self, token, version):
        link = self._link(token)
        return bool(link) and link[1] == version

    # ------------------------------------------------------------------ delete a client
    def delete_client(self, client_id, actor, terminate_servers=True):
        """Terminate the client's servers (if asked), delete its secrets and its records.
        Stops at the first AWS problem with nothing removed from the records, so it can simply
        be run again. Only servers tagged for THIS client are ever terminated."""
        if not self.registry.client(client_id):
            raise KeyError(f"client {client_id}")
        done = {"terminated": [], "kept": []}
        for s in self.registry.servers(client_id):
            iid = s["instance_id"]
            if not terminate_servers:
                done["kept"].append(iid)
                continue
            tag = self.fleet.client_tag(iid)
            if tag is None:                      # already gone from AWS
                continue
            if tag != client_id:
                raise ValueError(f"{iid} is not tagged for {client_id} (tag: {tag or 'none'}) - not terminated; "
                                 "untick 'terminate servers' to just remove it from the control room")
            self.fleet.terminate(iid)
            done["terminated"].append(iid)
            self.registry.log(actor, "terminate_server", client_id, iid)
        self.secrets.delete_all(client_id)
        for rel in self.registry.delete_client(client_id):          # this client's own code versions
            path = os.path.join(self.edge_releases.dir, f"{rel['component']}-{rel['version']}.tar.gz")
            if os.path.exists(path):
                os.remove(path)
        self.registry.log(actor, "delete_client", client_id,
                          f"terminated {len(done['terminated'])}, kept {len(done['kept'])}")
        return done

    # ------------------------------------------------------------------ logs / restart
    def units(self, server_id):
        server = self._server(server_id)
        cams = [c for c in self.registry.cameras(server["client_id"]) if c["server_id"] == server["id"]]
        workers = [f"agrocast-worker@{c['stream']}" for c in cams] if server["role"] == "ai" else []
        return list(BASE_UNITS) + workers + [DEPLOY_LOG_UNIT]

    def _check_unit(self, server_id, unit):
        if unit not in self.units(server_id) or not re.fullmatch(r"[a-z0-9@_\-]+", unit):
            raise ValueError(f"unknown service {unit!r}")

    def _run_short(self, server_id, script, comment):
        server = self._server(server_id)
        res = self.commands.run_and_wait(server["instance_id"], script, comment, timeout_s=60, poll_s=1.0,
                                         sleep=self.sleep, clock=self.clock)
        return {"status": res["status"], "output": res["stdout"] + (("\n" + res["stderr"]) if res["stderr"] else "")}

    def logs(self, server_id, unit, lines=200):
        self._check_unit(server_id, unit)
        lines = max(10, min(int(lines), 2000))
        if unit == DEPLOY_LOG_UNIT:                     # the deploy script's own log (see deploy.sh)
            return self._run_short(server_id, f"tail -n {lines} /var/log/agrocast-deploy.log 2>&1",
                                   "agrocast deploy log")
        return self._run_short(server_id, f"journalctl -u {unit} -n {lines} --no-pager -o short-iso",
                               f"agrocast logs {unit}")

    def restart(self, server_id, unit):
        self._check_unit(server_id, unit)
        return self._run_short(server_id, f"systemctl restart {unit} && sleep 2 && systemctl is-active {unit}",
                               f"agrocast restart {unit}")
