"""Central against a simulated AWS (moto): no real account, instance or cost is touched."""

import os
import socket
import threading
import time

import pytest
from fastapi.testclient import TestClient
from moto import mock_aws

from central import security
from central.app import create_app
from central.cloud import Fleet, Secrets, make_clients
from central.jobs import Jobs
from central.registry import Registry
from central.settings import REPO_ROOT, CentralSettings

REGION = "ap-south-1"
H = {"X-Requested-With": "agrocast"}          # what the real admin/portal pages send
ADMIN, ADMIN_PW = "yug", "correct horse battery"
AMI = "ami-12c6146b"            # one of moto's built-in images (listing them all is slow)


@pytest.fixture(autouse=True)
def no_exchange_rate_site(monkeypatch):
    """Tests never reach the exchange-rate site: a fixed rate stands in."""
    monkeypatch.setattr("central.costs.fetch_usd_inr", lambda timeout=5: (90.0, "2026-10-16"))


@pytest.fixture
def aws(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": REGION}.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        ec2, ssm = make_clients(REGION)
        ami = AMI
        for role in ("live", "ai"):
            ec2.create_launch_template(LaunchTemplateName=f"agrocast-edge-{role}",
                                       LaunchTemplateData={"ImageId": ami})
        yield ec2, ssm


def launch(ec2, instance_type="t3.medium"):
    return ec2.run_instances(ImageId=AMI, MinCount=1, MaxCount=1,
                             InstanceType=instance_type)["Instances"][0]["InstanceId"]


class FakeEdge:
    """Stands in for EdgeHttp: records forwards, answers status probes."""

    def __init__(self):
        self.forwards = []
        self.down = set()             # IPs that don't answer

    def status(self, ip, api_key, timeout=2.0):
        if ip in self.down:
            return None
        return {"version": "5.0", "mediamtx_reachable": True,
                "cameras": [{"id": "cam_drone", "video_in": True, "worker_alive": True}]}

    def forward(self, method, ip, port, path, query, body, content_type, api_key, timeout):
        from central.edge_client import EdgeUnreachable
        if ip in self.down:
            raise EdgeUnreachable("timed out")
        self.forwards.append(dict(method=method, ip=ip, port=port, path=path, query=query,
                                  body=body, content_type=content_type, api_key=api_key))
        if port == 8889:
            return 201, "application/sdp", b"v=0 answer"
        return 200, "application/json", b'{"ok": true}'


class FakeCommands:
    """Stands in for SSM Run Command: records scripts, answers with a scripted result."""

    def __init__(self):
        self.sent = []
        self.offline = set()
        self.reply = {"status": "Success", "stdout": "[deploy] DEPLOYED", "stderr": ""}

    def online(self, instance_id):
        return instance_id not in self.offline

    def run_and_wait(self, instance_id, script, comment, timeout_s=900, poll_s=3.0, sleep=None, clock=None):
        self.sent.append({"instance_id": instance_id, "script": script, "comment": comment})
        return dict(self.reply)


class Central:
    def __init__(self, tmp_path, ec2, ssm, edge=None, fleet=None, secrets=None, public_url="https://central.test"):
        self.settings = CentralSettings(state_dir=str(tmp_path / "central"), public_url=public_url,
                                        region=REGION, agent_source=os.path.join(REPO_ROOT, "rc", "gimbal_agent"),
                                        termux_dir=os.path.join(REPO_ROOT, "rc", "termux"), cookie_secure=False,
                                        background=False)
        self.ec2, self.ssm = ec2, ssm
        self.registry = Registry(self.settings.db_path)
        self.fleet = fleet or Fleet(ec2, cache_s=0)
        self.secrets = secrets or Secrets(ssm)
        self.commands = FakeCommands()
        self.edge = edge or FakeEdge()
        self.app = create_app(self.settings, registry=self.registry, fleet=self.fleet, secrets=self.secrets,
                              commands=self.commands, edge=self.edge, jobs=Jobs(self.registry, run_inline=True),
                              sleep=lambda s: None)
        self.http = TestClient(self.app, raise_server_exceptions=False)
        self.registry.add_admin(ADMIN, security.hash_password(ADMIN_PW))

    def login(self):
        r = self.http.post("/admin/api/login", json={"username": ADMIN, "password": ADMIN_PW}, headers=H)
        assert r.status_code == 200, r.text

    def post(self, path, body=None):
        return self.http.post(path, json=body or {}, headers=H)

    def setup_client(self, client="acme", plan="live", instance_type="t3.medium", camera="cam_drone",
                     stream="drone"):
        """A client with one server, one camera, a portal password; returns ids/tokens."""
        self.login()
        assert self.post("/admin/api/clients", {"id": client, "name": client.title(), "plan": plan,
                                                "cameras": 1}).status_code == 200
        iid = launch(self.ec2, instance_type)
        server = self.post(f"/admin/api/clients/{client}/servers", {"instance_id": iid, "role": plan}).json()
        self.post(f"/admin/api/clients/{client}/cameras", {"camera_id": camera, "name": "Drone",
                                                          "stream": stream, "server_id": server["id"]})
        remote = self.post(f"/admin/api/clients/{client}/devices", {"kind": "remote", "camera_id": camera}).json()
        launcher = self.post(f"/admin/api/clients/{client}/devices", {"kind": "launcher", "camera_id": camera}).json()
        self.post(f"/admin/api/clients/{client}/portal-password", {"password": f"{client}-portal-pw"})
        return {"instance_id": iid, "server_id": server["id"], "remote_token": remote["token"],
                "launcher_token": launcher["token"], "remote_device": remote["id"], "install": remote}


@pytest.fixture
def central(tmp_path, aws):
    return Central(tmp_path, *aws)


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def serve(app, port=None):
    """Run an ASGI app on a local port in a thread; returns (base_url, server)."""
    import uvicorn
    port = port or free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", server
