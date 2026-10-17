import json

import pytest
import requests

from rc.gimbal_agent import config
from rc.gimbal_agent.config import AgentConfig
from rc.gimbal_agent.discovery import Discovery, Server
from rc.gimbal_agent.link import ServerLink
from rc.gimbal_agent.updater import UpdateWatcher

from .fakes import FakeHttp, FakeResponse

RUNNING = FakeResponse(200, {"server_state": "running", "api_base": "http://3.3.3.3:5000/", "api_key": "k1"})


@pytest.fixture
def cfg(tmp_path):
    return AgentConfig(camera_id="cam_drone", central_url="https://central", client="acme",
                       device_token="tok", state_dir=str(tmp_path))


# ------------------------------------------------------------------ config
def test_config_load_discovery_mode(tmp_path):
    p = tmp_path / "agent.json"
    p.write_text(json.dumps({"central_url": "https://c/", "client": "acme", "device_token": "t"}))
    c = config.load(str(p))
    assert (c.central_url, c.camera_id, c.static, c.state_dir) == ("https://c", "cam_drone", False, str(tmp_path))


def test_config_load_static_mode(tmp_path):
    p = tmp_path / "agent.json"
    p.write_text(json.dumps({"api_base": "http://1.1.1.1:5000/", "api_key": "k"}))
    assert config.load(str(p)).static


def test_config_rejects_incomplete_file(tmp_path):
    p = tmp_path / "agent.json"
    p.write_text(json.dumps({"client": "acme"}))
    with pytest.raises(SystemExit):
        config.load(str(p))


# ------------------------------------------------------------------ discovery
def test_static_mode_never_calls_central(tmp_path):
    c = AgentConfig(api_base="http://1.1.1.1:5000", api_key="k", state_dir=str(tmp_path))
    http = FakeHttp(RuntimeError("must not be called"))
    assert Discovery(c, http).resolve() == Server("http://1.1.1.1:5000", "k", "static")
    assert http.calls == []


def test_central_answer_is_used_and_cached(cfg):
    http = FakeHttp(RUNNING)
    assert Discovery(cfg, http).resolve() == Server("http://3.3.3.3:5000", "k1", "central")
    url, kw = http.calls[0]
    assert url == "https://central/api/discover/remote"
    assert kw["params"] == {"client": "acme", "camera": "cam_drone"}
    assert kw["headers"] == {"X-Device-Token": "tok"}
    assert json.load(open(cfg.cache_path)) == {"api_base": "http://3.3.3.3:5000", "api_key": "k1"}


def test_central_down_falls_back_to_cache(cfg):
    Discovery(cfg, FakeHttp(RUNNING)).resolve()
    down = FakeHttp(requests.ConnectionError("no route"))
    assert Discovery(cfg, down).resolve() == Server("http://3.3.3.3:5000", "k1", "cache")
    assert Discovery(cfg, FakeHttp(FakeResponse(502))).resolve().source == "cache"


def test_central_down_with_no_cache_gives_none(cfg):
    assert Discovery(cfg, FakeHttp(requests.ConnectionError())).resolve() is None


@pytest.mark.parametrize("code", [401, 403, 404])
def test_refused_remote_is_not_rescued_by_the_cache(cfg, code):
    Discovery(cfg, FakeHttp(RUNNING)).resolve()
    assert Discovery(cfg, FakeHttp(FakeResponse(code))).resolve() is None


def test_stopped_server_gives_none(cfg):
    assert Discovery(cfg, FakeHttp(FakeResponse(200, {"server_state": "stopped"}))).resolve() is None


# ------------------------------------------------------------------ link
class ScriptedDiscovery:
    def __init__(self, *servers):
        self.servers = list(servers)
        self.calls = 0

    def resolve(self):
        self.calls += 1
        return self.servers.pop(0) if len(self.servers) > 1 else self.servers[0]


class Api:
    def __init__(self, server, camera_id):
        self.server, self.camera_id = server, camera_id


A = Server("http://1.1.1.1:5000", "k", "central")
B = Server("http://2.2.2.2:5000", "k", "central")


def test_link_discovers_lazily_and_keeps_the_api():
    d = ScriptedDiscovery(A)
    link = ServerLink(d, "cam_drone", api_factory=Api)
    api = link.current(0)
    assert api.server == A and link.current(1) is api and d.calls == 1


def test_link_rediscovers_after_sustained_failures_and_picks_up_a_new_ip():
    d = ScriptedDiscovery(A, B)
    link = ServerLink(d, "cam_drone", api_factory=Api, rediscover_after_s=5, rediscover_every_s=10)
    link.current(0)
    for t in range(0, 12):
        link.report(False, float(t))
    assert link.current(12).server == B
    assert d.calls == 2


def test_link_short_glitch_does_not_rediscover():
    d = ScriptedDiscovery(A)
    link = ServerLink(d, "cam_drone", api_factory=Api)
    link.current(0)
    for t in (11, 12, 13):
        link.report(False, float(t))
    link.report(True, 14)
    link.report(False, 15)
    assert d.calls == 1


def test_link_with_no_server_retries_at_most_every_interval():
    d = ScriptedDiscovery(None)
    link = ServerLink(d, "cam_drone", api_factory=Api, rediscover_every_s=10)
    for t in range(0, 25):
        assert link.current(float(t)) is None
    assert d.calls == 3                  # t = 0, 10, 20


# ------------------------------------------------------------------ updater
def test_updater_flags_only_a_different_version():
    same = UpdateWatcher("https://c", current="1.0", http=FakeHttp(FakeResponse(200, {"version": "1.0"})))
    assert not same.check_once() and not same.update_available.is_set()
    newer = UpdateWatcher("https://c", current="1.0", http=FakeHttp(FakeResponse(200, {"version": "1.1"})))
    assert newer.check_once() and newer.update_available.is_set()


def test_updater_ignores_errors_and_is_off_without_central():
    broken = UpdateWatcher("https://c", current="1.0", http=FakeHttp(requests.Timeout()))
    assert not broken.check_once()
    assert not UpdateWatcher("https://c", current="1.0", http=FakeHttp(FakeResponse(500))).check_once()
    off = UpdateWatcher(None, current="1.0", http=FakeHttp(RuntimeError("must not be called")))
    assert not off.check_once()
    off.start()                          # no thread, no error
