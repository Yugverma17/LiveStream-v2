"""The app's tiny Python bootstrap (runs inside Agrocast Remote): status, pairing, and
loading a downloaded agent version instead of the built-in one."""

import importlib.util
import json
import os
import sys

import pytest
import requests

from central.settings import REPO_ROOT

from .fakes import FakeResponse

RC = os.path.join(REPO_ROOT, "rc")
BOOT = os.path.join(RC, "android", "app", "src", "main", "python", "agrocast_bootstrap.py")


@pytest.fixture
def boot(monkeypatch):
    # in the app, gimbal_agent is a top-level package next to the bootstrap
    monkeypatch.syspath_prepend(RC)
    spec = importlib.util.spec_from_file_location("agrocast_bootstrap", BOOT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    yield mod
    for name in [m for m in sys.modules if m == "gimbal_agent" or m.startswith("gimbal_agent.")]:
        del sys.modules[name]


def test_status_before_pairing(boot, tmp_path):
    assert json.loads(boot.status(str(tmp_path)))["state"] == "unpaired"


def test_pair_then_status_then_unpair(boot, tmp_path, monkeypatch):
    agent = {"central_url": "https://livestreamxk.com", "client": "acme", "camera_id": "cam_drone",
             "device_token": "agd_x", "camera_name": "Drone 1", "client_name": "Acme"}
    seen = {}

    def fake_post(url, json=None, timeout=None):
        seen["url"], seen["json"] = url, json
        return FakeResponse(200, agent)
    monkeypatch.setattr(requests, "post", fake_post)
    res = json.loads(boot.pair(str(tmp_path), "4821 7730"))
    assert res == {"ok": True, "message": "Drone 1"}
    assert seen == {"url": "https://livestreamxk.com/api/pair", "json": {"code": "48217730"}}
    assert json.loads(boot.status(str(tmp_path)))["state"] == "starting"
    boot.unpair(str(tmp_path))
    assert json.loads(boot.status(str(tmp_path)))["state"] == "unpaired"


def test_downloaded_agent_version_is_used(boot, tmp_path):
    pkg = tmp_path / "agent" / "0123456789ab" / "gimbal_agent"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "service.py").write_text("WHICH = 'downloaded'\n")
    (tmp_path / "agent" / "current").write_text("0123456789ab")
    svc = boot._service(str(tmp_path))
    assert getattr(svc, "WHICH", None) == "downloaded"


def test_broken_download_falls_back_to_the_built_in_agent(boot, tmp_path):
    pkg = tmp_path / "agent" / "0123456789ab" / "gimbal_agent"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "service.py").write_text("this is not python(\n")
    (tmp_path / "agent" / "current").write_text("0123456789ab")
    svc = boot._service(str(tmp_path))
    assert hasattr(svc, "run") and not hasattr(svc, "WHICH")
