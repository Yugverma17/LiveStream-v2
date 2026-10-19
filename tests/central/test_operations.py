import hashlib
import re

import pytest

from central.autostop import AutoStop

from .conftest import H, launch


def new_client(central, plan="ai", cameras=5, client="acme"):
    central.login()
    assert central.post("/admin/api/clients", {"id": client, "plan": plan, "cameras": cameras}).status_code == 200


def tags_of(central, iid):
    return {t["Key"]: t["Value"] for t in central.ec2.describe_tags(
        Filters=[{"Name": "resource-id", "Values": [iid]}])["Tags"]}


# ------------------------------------------------------------------ provision
def test_provision_creates_right_sized_servers_cameras_and_deploys(central):
    new_client(central, "ai", 5)
    r = central.post("/admin/api/clients/acme/provision")
    assert r.status_code == 200, r.text
    servers = r.json()["servers"]
    types = [s["instance_type"] for s in servers]
    assert types == ["g4dn.2xlarge", "g4dn.xlarge"]
    for s in servers:
        inst = central.ec2.describe_instances(InstanceIds=[s["instance_id"]])["Reservations"][0]["Instances"][0]
        assert inst["InstanceType"] == s["instance_type"]
        assert tags_of(central, s["instance_id"])["agrocast-client"] == "acme"
    cams = central.registry.cameras("acme")
    assert [c["stream"] for c in sorted(cams, key=lambda c: c["name"])] == ["drone", "drone2", "drone3", "drone4", "drone5"]
    per_server = {}
    for c in cams:
        per_server.setdefault(c["server_id"], []).append(c["camera_id"])
    assert sorted(len(v) for v in per_server.values()) == [2, 3]
    assert central.registry.camera("acme", "cam_drone")["name"] == "Drone 1"
    # background setup ran: each server got a deploy, and remembers its version
    assert len(central.commands.sent) == 2
    for job in r.json()["jobs"]:
        assert central.registry.job(job)["state"] == "succeeded"
    edge_version = central.app.state.edge_releases.current()["version"]
    assert all(s["deployed_version"] == edge_version for s in central.registry.servers("acme"))
    assert central.secrets.api_key("acme") and central.secrets.publish_password("acme")
    # a second provision is refused
    assert central.post("/admin/api/clients/acme/provision").status_code == 400


def test_provision_live_client_uses_live_template_and_custom_spec(central):
    new_client(central, "live", 2)
    r = central.post("/admin/api/clients/acme/provision", {"servers": [{"instance_type": "t3.large", "cameras": 2}]})
    assert r.status_code == 200
    assert r.json()["servers"][0]["role"] == "live" and r.json()["servers"][0]["instance_type"] == "t3.large"
    bad = central.post("/admin/api/clients/acme/provision", {"servers": [{"instance_type": "p5.48xlarge", "cameras": 1}]})
    assert bad.status_code == 400


def test_setup_job_fails_cleanly_if_the_server_never_reaches_ssm(central):
    new_client(central, "live", 1)
    central.app.state.ops.wait_timeout_s = 0
    central.commands.offline = {"*"}
    central.commands.online = lambda iid: False
    r = central.post("/admin/api/clients/acme/provision").json()
    job = central.registry.job(r["jobs"][0])
    assert job["state"] == "failed" and "timed out waiting for the SSM agent" in job["log"]
    assert central.commands.sent == []


# ------------------------------------------------------------------ deploy + signed links
def deployed_script(central):
    ids = central.setup_client()
    r = central.post(f"/admin/api/servers/{ids['server_id']}/deploy", {})
    assert r.status_code == 200, r.text
    return ids, central.commands.sent[-1]["script"]


def test_deploy_script_holds_no_secret_only_short_links(central):
    ids, script = deployed_script(central)
    assert central.secrets.api_key("acme") not in script
    assert central.secrets.publish_password("acme") not in script
    assert "export AG_VERSION=" in script and "set -euo pipefail" in script
    cfg_url = re.search(r"AG_CONFIG_URL='https://central.test(/api/edge/config\?t=[^']+)'", script).group(1)
    cfg = central.http.get(cfg_url).json()
    assert cfg["api_key"] == central.secrets.api_key("acme") and cfg["client"] == "acme"
    assert cfg["cameras"] == [{"stream": "drone", "name": "Drone"}] and cfg["role"] == "live"
    bundle_url = re.search(r"AG_BUNDLE_URL='https://central.test([^']+)'", script).group(1)
    sha = re.search(r"AG_SHA256=([0-9a-f]+)", script).group(1)
    assert hashlib.sha256(central.http.get(bundle_url).content).hexdigest() == sha


def test_links_are_refused_when_forged_expired_or_for_another_version(central):
    ids, script = deployed_script(central)
    token = re.search(r"config\?t=([^']+)'", script).group(1)
    forged = token[:-1] + ("1" if token[-1] != "1" else "2")         # always a different signature
    assert central.http.get("/api/edge/config", params={"t": forged}).status_code == 403
    assert central.http.get("/api/edge/config").status_code == 403
    assert central.http.get("/api/edge/bundle/0123456789ab.tar.gz", params={"t": token}).status_code == 403
    signer = central.app.state.ops.signer
    old = signer.clock
    signer.clock = lambda: old() + 16 * 60
    assert central.http.get("/api/edge/config", params={"t": token}).status_code == 403
    signer.clock = old


def test_failed_deploy_is_reported_and_version_not_recorded(central):
    ids = central.setup_client()
    central.commands.reply = {"status": "Failed", "stdout": "[deploy] HEALTH CHECK FAILED", "stderr": "boom"}
    job = central.post(f"/admin/api/servers/{ids['server_id']}/deploy", {}).json()["job"]
    j = central.http.get(f"/admin/api/jobs/{job}").json()
    assert j["state"] == "failed" and "HEALTH CHECK FAILED" in j["log"] and "! boom" in j["log"]
    assert central.registry.server(ids["server_id"])["deployed_version"] is None


def test_deploy_to_stopped_server_fails_with_reason(central):
    ids = central.setup_client()
    central.ec2.stop_instances(InstanceIds=[ids["instance_id"]])
    job = central.post(f"/admin/api/servers/{ids['server_id']}/deploy", {}).json()["job"]
    assert "start it first" in central.registry.job(job)["log"]


def test_deploy_all_only_touches_running_servers(central):
    a = central.setup_client()
    b = central.setup_client(client="other", camera="cam_x", stream="x")
    central.ec2.stop_instances(InstanceIds=[b["instance_id"]])
    jobs = central.post("/admin/api/deploy-all", {}).json()["jobs"]
    assert len(jobs) == 1 and central.commands.sent[-1]["instance_id"] == a["instance_id"]


def test_edge_publish_and_rollback(central):
    central.login()
    r1 = central.post("/admin/api/edge/publish").json()
    assert central.http.get("/admin/api/edge/releases").json()["releases"][0]["version"] == r1["version"]
    assert central.post("/admin/api/edge/current", {"version": "0123456789ab"}).status_code == 404
    ov = central.http.get("/admin/api/overview").json()
    assert ov["releases"]["edge"] == r1["version"]


# ------------------------------------------------------------------ logs / restart
def test_logs_and_restart_only_for_known_services(central):
    ids = central.setup_client()
    sid = ids["server_id"]
    assert central.http.get(f"/admin/api/servers/{sid}/units").json()["units"] == ["agrocast-api", "mediamtx", "agrocast-boot", "deploy-log"]
    central.commands.reply = {"status": "Success", "stdout": "line1\nline2", "stderr": ""}
    r = central.http.get(f"/admin/api/servers/{sid}/logs", params={"unit": "mediamtx", "lines": 50})
    assert r.json()["output"].startswith("line1")
    assert central.commands.sent[-1]["script"] == "journalctl -u mediamtx -n 50 --no-pager -o short-iso"
    for bad in ("sshd", "mediamtx; rm -rf /", "agrocast-worker@drone"):        # no AI workers on a live server
        assert central.http.get(f"/admin/api/servers/{sid}/logs", params={"unit": bad}).status_code == 400
    assert central.post(f"/admin/api/servers/{sid}/restart", {"unit": "agrocast-api"}).status_code == 200
    assert "systemctl restart agrocast-api" in central.commands.sent[-1]["script"]
    assert central.registry.audit()[0]["action"] == "restart_service"


def test_ai_server_lists_one_worker_per_camera(central):
    ids = central.setup_client(plan="ai", instance_type="g4dn.xlarge")
    units = central.http.get(f"/admin/api/servers/{ids['server_id']}/units").json()["units"]
    assert "agrocast-worker@drone" in units


# ------------------------------------------------------------------ devices
def test_launcher_device_comes_with_its_config_file(central):
    ids = central.setup_client()
    r = central.post("/admin/api/clients/acme/devices", {"kind": "launcher", "camera_id": "cam_drone"}).json()
    assert r["launcher_config"] == {"central_url": "https://central.test", "client": "acme",
                                    "camera_id": "cam_drone", "device_token": r["token"]}


# ------------------------------------------------------------------ auto-stop
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_auto_stop_after_idle_minutes_only(central):
    ids = central.setup_client()
    assert central.post("/admin/api/clients/acme/auto-stop", {"minutes": 30}).json()["auto_stop_minutes"] == 30
    clock = Clock()
    status = central.app.state.status
    status.probe_cache_s = 0
    auto = AutoStop(central.registry, status, central.fleet, clock=clock)
    busy = {"version": "5.0", "cameras": [{"id": "cam_drone", "video_in": True}]}
    idle = {"version": "5.0", "cameras": [{"id": "cam_drone", "video_in": False, "remote_connected": False}]}
    central.edge.status = lambda ip, key, timeout=2.0: busy
    assert auto.tick() == [] and clock.t
    central.edge.status = lambda ip, key, timeout=2.0: idle
    auto.tick()                                    # idle starts now
    clock.t += 29 * 60
    assert auto.tick() == []
    clock.t += 2 * 60
    assert auto.tick() == [ids["server_id"]]
    inst = central.ec2.describe_instances(InstanceIds=[ids["instance_id"]])["Reservations"][0]["Instances"][0]
    assert inst["State"]["Name"] in ("stopping", "stopped")
    assert central.registry.audit()[0]["actor"] == "auto-stop"


def test_auto_stop_never_stops_what_it_cannot_check(central):
    ids = central.setup_client()
    central.post("/admin/api/clients/acme/auto-stop", {"minutes": 5})
    clock = Clock()
    status = central.app.state.status
    status.probe_cache_s = 0
    central.edge.status = lambda ip, key, timeout=2.0: None          # edge not answering
    auto = AutoStop(central.registry, status, central.fleet, clock=clock)
    for _ in range(5):
        auto.tick()
        clock.t += 10 * 60
    assert auto.tick() == []


def test_auto_stop_off_by_default_and_bounded(central):
    central.setup_client()
    assert central.registry.client("acme")["auto_stop_minutes"] is None
    assert central.post("/admin/api/clients/acme/auto-stop", {"minutes": 1}).status_code == 400
    assert central.post("/admin/api/clients/acme/auto-stop", {"minutes": None}).json()["auto_stop_minutes"] is None


def test_adding_a_server_later_continues_camera_names(central):
    new_client(central, "live", 2)
    central.post("/admin/api/clients/acme/provision")
    r = central.post("/admin/api/clients/acme/provision", {"servers": [{"instance_type": "t3.medium", "cameras": 2}]})
    assert r.status_code == 200, r.text
    streams = sorted(c["stream"] for c in central.registry.cameras("acme"))
    assert streams == ["drone", "drone2", "drone3", "drone4"]
    assert central.registry.camera("acme", "cam_drone4")["name"] == "Drone 4"
    assert len(central.registry.servers("acme")) == 2


def test_first_remote_publishes_the_agent_so_it_has_something_to_install(central):
    central.setup_client()                      # creates a remote device
    m = central.http.get("/api/agent/manifest")
    assert m.status_code == 200 and len(m.json()["version"]) == 12
    assert any(e["action"] == "publish_agent" for e in central.registry.audit(100))


def test_deploy_command_runs_under_plain_sh(central, tmp_path):
    """SSM uses /bin/sh. The command must hand the script to bash, untouched by sh."""
    import shutil
    import subprocess
    ids = central.setup_client()
    ops = central.app.state.ops
    script = ops.deploy_script(central.registry.server(ids["server_id"]), ops._current_edge("t"))
    assert script.startswith("exec bash <<'AGROCAST_DEPLOY_SCRIPT_END'\n")
    assert script.rstrip().endswith("AGROCAST_DEPLOY_SCRIPT_END")
    assert "set -euo pipefail" in script
    sh = shutil.which("sh") or r"C:\Program Files\Git\usr\bin\sh.exe"
    # replace the body's work with a probe: does bash receive the exports and pipefail?
    probe = script.split("\n", 1)[0] + "\nexport AG_VERSION=abc\nset -o pipefail && echo \"bash-ok $AG_VERSION\"\nAGROCAST_DEPLOY_SCRIPT_END\n"
    out = subprocess.run([sh, "-c", probe], capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == "bash-ok abc", out.stderr


def test_deploy_log_can_be_read_from_the_control_room(central):
    ids = central.setup_client()
    central.commands.reply = {"status": "Success", "stdout": "[deploy 10:00:00] pip install -r requirements-gpu.txt", "stderr": ""}
    r = central.http.get(f"/admin/api/servers/{ids['server_id']}/logs", params={"unit": "deploy-log", "lines": 100})
    assert r.status_code == 200 and "pip install" in r.json()["output"]
    assert central.commands.sent[-1]["script"] == "tail -n 100 /var/log/agrocast-deploy.log 2>&1"
