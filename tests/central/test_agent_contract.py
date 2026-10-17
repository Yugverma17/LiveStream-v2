"""The MK15 side and central, for real over HTTP:
  * the agent's own Discovery class against a running central;
  * the real start-agent.sh installing, verifying (SHA-256) and swapping agent versions.
"""

import json
import os
import shutil
import subprocess
import sys
import time

import pytest

from central.settings import REPO_ROOT
from rc.gimbal_agent.config import AgentConfig
from rc.gimbal_agent.discovery import Discovery

from .conftest import Central, serve


def test_agent_discovery_against_running_central(tmp_path, aws):
    c = Central(tmp_path, *aws)
    ids = c.setup_client()
    base, server = serve(c.app)
    cfg = AgentConfig(camera_id="cam_drone", central_url=base, client="acme",
                      device_token=ids["remote_token"], state_dir=str(tmp_path / "rc"))
    try:
        s = Discovery(cfg).resolve()
        assert s.source == "central" and s.api_base.endswith(":5000")
        assert s.api_key == c.secrets.api_key("acme")

        c.ec2.stop_instances(InstanceIds=[ids["instance_id"]])
        assert Discovery(cfg).resolve() is None                 # server off: keep the gimbal still
        c.ec2.start_instances(InstanceIds=[ids["instance_id"]])
        assert Discovery(cfg).resolve().source == "central"

        bad = AgentConfig(camera_id="cam_drone", central_url=base, client="acme",
                          device_token="agd_wrong", state_dir=str(tmp_path / "rc"))
        assert Discovery(bad).resolve() is None                 # refused, cache NOT used
    finally:
        server.should_exit = True
    time.sleep(0.5)
    assert Discovery(cfg).resolve().source == "cache"           # central down: last good server


# ------------------------------------------------------------------ start-agent.sh
def find_bash():
    for cand in (r"C:\Program Files\Git\bin\bash.exe", shutil.which("bash")):
        if cand and os.path.exists(cand) and "system32" not in cand.lower():
            return cand
    return None


BASH = find_bash()
SCRIPT = os.path.join(REPO_ROOT, "rc", "termux", "start-agent.sh").replace("\\", "/")


@pytest.mark.skipif(BASH is None, reason="needs bash, curl, tar and sha256sum")
def test_start_agent_installs_verifies_and_swaps(tmp_path, aws):
    c = Central(tmp_path, *aws)
    releases = c.app.state.releases
    src = tmp_path / "src" / "gimbal_agent"
    shutil.copytree(os.path.join(REPO_ROOT, "rc", "gimbal_agent"), src, ignore=shutil.ignore_patterns("__pycache__"))
    v1 = releases.publish(str(src), "test")["version"]
    base, server = serve(c.app)

    home = tmp_path / "home"
    (home / ".agrocast").mkdir(parents=True)
    (home / ".agrocast" / "agent.json").write_text(json.dumps({"central_url": base, "client": "acme",
                                                               "camera_id": "cam_drone", "device_token": "t"}))
    env = {**os.environ, "HOME": home.as_posix(),
           "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")}
    if os.name == "nt":
        env["TAR_OPTIONS"] = "--force-local"          # "C:/..." isn't a remote tape drive
    agent = home / ".agrocast" / "agent"

    def run():
        out = subprocess.run([BASH, SCRIPT, "--update-only"], env=env, capture_output=True, text=True, timeout=60)
        return out.stdout + out.stderr

    def installed():
        return (agent / "gimbal_agent" / "VERSION").read_text().strip()

    try:
        out = run()
        assert installed() == v1, out
        assert (agent / "gimbal_agent" / "__main__.py").exists()

        assert "updating" not in run()                         # same version: nothing to do

        (src / "bridge.py").write_text((src / "bridge.py").read_text() + "\n# v2\n")
        v2 = releases.publish(str(src), "test")["version"]
        run()
        assert installed() == v2
        assert (home / ".agrocast" / "agent.old" / "gimbal_agent" / "VERSION").read_text().strip() == v1

        # a corrupted package is refused and the working version stays
        (src / "bridge.py").write_text((src / "bridge.py").read_text() + "\n# v3\n")
        v3 = releases.publish(str(src), "test")["version"]
        with open(releases.package_path(v3), "r+b") as f:
            f.seek(40)
            f.write(b"\x00" * 16)
        out = run()
        assert "CHECKSUM MISMATCH" in out and installed() == v2

        # rollback from the admin room reaches the remote too
        releases.set_current(v1)
        run()
        assert installed() == v1
    finally:
        server.should_exit = True
