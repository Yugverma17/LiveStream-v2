"""The real edge/boot/deploy.sh, run by bash inside a temporary folder, against a real
running central and a real control API. Only systemctl is faked (it records calls)."""

import json
import os
import subprocess
import sys

import pytest

from edge.control_api.app import create_app as create_edge_app

from .conftest import Central, free_port, serve
from .test_agent_contract import BASH


@pytest.fixture
def world(tmp_path, aws):
    port = free_port()
    c = Central(tmp_path, *aws, public_url=f"http://127.0.0.1:{port}")
    ids = c.setup_client()
    key = c.secrets.ensure_api_key("acme")
    c.secrets.ensure_publish_password("acme")
    base, server = serve(c.app, port)
    edge_base, edge_server = serve(create_edge_app(key, str(tmp_path / "edge.db"), mediamtx_api="http://127.0.0.1:1"))
    root = tmp_path / "root"
    root.mkdir()
    calls = tmp_path / "systemctl.log"
    fake = tmp_path / "systemctl.sh"
    fake.write_text(f'#!/bin/bash\necho "$@" >> "{calls.as_posix()}"\n', newline="\n")
    env = {**os.environ, "AG_ROOT": root.as_posix(), "AG_SYSTEMCTL": f"bash {fake.as_posix()}",
           "AG_PYTHON": sys.executable.replace("\\", "/"), "AG_HEALTH_URL": f"{edge_base}/health",
           "AG_API_BASE": edge_base, "AG_SKIP_PIP": "1", "AG_HEALTH_TRIES": "3",
           "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")}
    if os.name == "nt":
        env["TAR_OPTIONS"] = "--force-local"
    yield {"c": c, "ids": ids, "root": root, "env": env, "calls": calls, "edge": edge_base, "tmp": tmp_path}
    server.should_exit = edge_server.should_exit = True


def run_deploy(w, rel=None, **env):
    c = w["c"]
    ops = c.app.state.ops
    rel = rel or ops._current_edge("test")
    script = ops.deploy_script(c.registry.server(w["ids"]["server_id"]), rel)
    path = w["tmp"] / "deploy-now.sh"
    path.write_text(script, newline="\n")
    out = subprocess.run([BASH, path.as_posix()], env={**w["env"], **env}, capture_output=True, text=True, timeout=180)
    return out.returncode, out.stdout + out.stderr, rel


@pytest.mark.skipif(BASH is None, reason="needs bash, curl, tar and sha256sum")
def test_deploy_installs_configures_and_registers_cameras(world):
    code, out, rel = run_deploy(world)
    assert code == 0, out
    assert f"DEPLOYED {rel['version']}" in out
    root = world["root"]
    rel_dir = root / "opt" / "agrocast" / "releases" / rel["version"]
    assert (rel_dir / "edge" / "VERSION").read_text().strip() == rel["version"]
    assert (root / "etc" / "agrocast" / "release.env").read_text().strip() == \
        f"PYTHONPATH=/opt/agrocast/releases/{rel['version']}"
    env = (root / "etc" / "agrocast" / "edge.env").read_text()
    assert f"AGROCAST_API_KEY={world['c'].secrets.api_key('acme')}" in env and "AGROCAST_STREAMS=drone" in env
    assert not (root / "etc" / "agrocast" / "config.json.new").exists()          # no secret left lying around
    assert (root / "etc" / "systemd" / "system" / "agrocast-api.service").exists()
    calls = world["calls"].read_text()
    assert "daemon-reload" in calls and "restart agrocast-boot" in calls and "restart mediamtx agrocast-api" in calls
    import requests
    cams = requests.get(f"{world['edge']}/get_cameras", headers={"X-Api-Key": world["c"].secrets.api_key("acme")}).json()
    assert [c["stream"] for c in cams] == ["drone"]
    # the same version again: nothing downloaded
    code, out, _ = run_deploy(world, rel)
    assert code == 0 and "already on this server" in out


@pytest.mark.skipif(BASH is None, reason="needs bash, curl, tar and sha256sum")
def test_corrupted_package_changes_nothing(world):
    code, out, rel = run_deploy(world)
    assert code == 0, out
    edge_releases = world["c"].app.state.edge_releases
    src = world["tmp"] / "edge-src"
    import shutil
    from central.settings import REPO_ROOT
    shutil.copytree(os.path.join(REPO_ROOT, "edge"), src, ignore=shutil.ignore_patterns("__pycache__"))
    (src / "control_api" / "app.py").write_text((src / "control_api" / "app.py").read_text() + "\n# v2\n")
    rel2 = edge_releases.publish(str(src), "test")
    with open(edge_releases.package_path(rel2["version"]), "r+b") as f:
        f.seek(60)
        f.write(b"\x00" * 16)
    code, out, _ = run_deploy(world, rel2)
    assert code == 3 and "CHECKSUM MISMATCH" in out
    assert (world["root"] / "etc" / "agrocast" / "release.env").read_text().strip().endswith(rel["version"])


@pytest.mark.skipif(BASH is None, reason="needs bash, curl, tar and sha256sum")
def test_failed_health_check_rolls_back(world):
    code, out, rel = run_deploy(world)
    assert code == 0, out
    edge_releases = world["c"].app.state.edge_releases
    import shutil
    from central.settings import REPO_ROOT
    src = world["tmp"] / "edge-src"
    shutil.copytree(os.path.join(REPO_ROOT, "edge"), src, ignore=shutil.ignore_patterns("__pycache__"))
    (src / "control_api" / "app.py").write_text((src / "control_api" / "app.py").read_text() + "\n# broken\n")
    rel2 = edge_releases.publish(str(src), "test")
    code, out, _ = run_deploy(world, rel2, AG_HEALTH_URL="http://127.0.0.1:1/health", AG_HEALTH_TRIES="1")
    assert code == 4 and "HEALTH CHECK FAILED" in out and "rolling back" in out
    assert (world["root"] / "etc" / "agrocast" / "release.env").read_text().strip().endswith(rel["version"])
