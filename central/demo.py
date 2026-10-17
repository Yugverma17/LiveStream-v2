"""Try the whole system on a laptop, with NO AWS account and no cost:

    python -m central demo

* AWS is simulated in memory (moto): "Create server", Start, Stop all work and show IPs.
* One real edge control API runs locally and stands in for every client server, so the
  client portal shows real cameras, settings, gimbal buttons, counts and sessions.
* Deploys run the real signed-link flow: the fake server fetches its config from central
  and registers its cameras. (The deploy script itself only runs on a real Linux server.)
* Video needs a real mediamtx, so the portal shows the cameras as offline.

Everything lives in ./demo-state and starts fresh every time the demo starts.
"""

import json
import logging
import os
import re
import secrets
import shutil
import socket
import threading
import time
import urllib.request

DEMO_REGION = "ap-south-1"
DEMO_AMI = "ami-12c6146b"                  # one of moto's built-in images


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class DemoCommands:
    """Plays the SSM agent of every simulated server."""

    def __init__(self, edge_base, edge_key_for):
        self.edge_base = edge_base
        self.edge_key_for = edge_key_for

    def online(self, instance_id):
        return True

    def run_and_wait(self, instance_id, script, comment, timeout_s=900, poll_s=3.0, sleep=None, clock=None):
        if "AG_CONFIG_URL" not in script:
            return {"status": "Success", "stderr": "",
                    "stdout": f"[demo] on a real server this would run:\n  {script}\n[demo] simulated servers have no logs"}
        url = re.search(r"AG_CONFIG_URL='([^']+)'", script).group(1)
        version = re.search(r"AG_VERSION=(\w+)", script).group(1)
        out = [f"[demo] {instance_id}: fetching config through the signed link"]
        with urllib.request.urlopen(url, timeout=10) as r:
            cfg = json.load(r)
        key = self.edge_key_for()
        for cam in cfg["cameras"]:
            body = json.dumps({"name": cam["name"], "stream": cam["stream"]}).encode()
            req = urllib.request.Request(f"{self.edge_base}/add_camera", data=body, method="POST",
                                         headers={"Content-Type": "application/json", "X-Api-Key": key})
            urllib.request.urlopen(req, timeout=5).read()
            out.append(f"[cameras] {cam['stream']} ({cam['name']}) ok")
        out.append(f"[deploy] DEPLOYED {version} (simulated)")
        return {"status": "Success", "stdout": "\n".join(out), "stderr": ""}


def main():
    try:
        from moto import mock_aws
    except ImportError:
        raise SystemExit("demo mode needs the dev packages: pip install -r requirements-dev.txt")
    import uvicorn

    from edge.control_api.app import create_app as create_edge_app

    from . import security
    from .app import create_app
    from .cloud import Fleet, Secrets, make_clients
    from .edge_client import API_PORT, EdgeHttp
    from .registry import Registry
    from .settings import REPO_ROOT, CentralSettings

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    for k, v in {"AWS_ACCESS_KEY_ID": "demo", "AWS_SECRET_ACCESS_KEY": "demo", "AWS_DEFAULT_REGION": DEMO_REGION}.items():
        os.environ[k] = v
    state = os.path.abspath("demo-state")
    shutil.rmtree(state, ignore_errors=True)      # simulated AWS starts empty, so the records must too
    port = int(os.environ.get("AGROCAST_CENTRAL_PORT", "8000"))

    aws = mock_aws()
    aws.start()
    ec2, ssm = make_clients(DEMO_REGION)
    for role in ("live", "ai"):
        ec2.create_launch_template(LaunchTemplateName=f"agrocast-edge-{role}", LaunchTemplateData={"ImageId": DEMO_AMI})

    secrets_store = Secrets(ssm)
    # one local control API stands in for every server; it accepts every client's key
    edge_key = {"value": None}
    edge_port = _free_port()

    def demo_key():
        return edge_key["value"]

    class OneKeyForAll(EdgeHttp):
        def status(self, ip, api_key, timeout=2.0):
            st = super().status(ip, demo_key(), timeout)
            if st is not None:
                st["public_ip"] = ip            # simulated: a real server reports what it wrote at boot
            return st

        def forward(self, method, ip, port_, path, query, body, content_type, api_key, timeout):
            return super().forward(method, ip, port_, path, query, body, content_type, demo_key(), timeout)

    edge_key["value"] = security.new_api_key()
    edge_app = create_edge_app(edge_key["value"], os.path.join(state, "edge-control.db"),
                               mediamtx_api="http://127.0.0.1:9")
    edge_server = uvicorn.Server(uvicorn.Config(edge_app, host="127.0.0.1", port=edge_port, log_level="warning"))
    threading.Thread(target=edge_server.run, daemon=True).start()
    edge_base = f"http://127.0.0.1:{edge_port}"

    settings = CentralSettings(state_dir=state, public_url=f"http://127.0.0.1:{port}", region=DEMO_REGION,
                               agent_source=os.path.join(REPO_ROOT, "rc", "gimbal_agent"),
                               termux_dir=os.path.join(REPO_ROOT, "rc", "termux"),
                               cookie_secure=False, port=port)
    registry = Registry(settings.db_path)
    password = secrets.token_urlsafe(9)
    registry.add_admin("admin", security.hash_password(password))
    app = create_app(settings, registry=registry, fleet=Fleet(ec2), secrets=secrets_store,
                     commands=DemoCommands(edge_base, demo_key),
                     edge=OneKeyForAll(url_for=lambda ip, p: edge_base if p == API_PORT else f"http://127.0.0.1:{p}"))

    print("\n" + "=" * 64)
    print("  Agrocast DEMO (simulated AWS, nothing real is created or billed)")
    print(f"  Admin room : http://127.0.0.1:{port}/admin/   user: admin   password: {password}")
    print(f"  Portal     : http://127.0.0.1:{port}/portal/  (set a portal password in the admin room)")
    print("  Stop with Ctrl+C. Each start begins with an empty demo.")
    print("=" * 64 + "\n", flush=True)
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        edge_server.should_exit = True
        aws.stop()
