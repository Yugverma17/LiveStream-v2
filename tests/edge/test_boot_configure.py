import json
import os

import pytest

from edge.boot import configure

CONFIG = {"client": "acme", "role": "ai", "server_id": 3, "central_url": "https://livestreamxk.com",
          "api_key": "agk_abc-DEF_123", "publish_pass": "a" * 40,
          "cameras": [{"stream": "drone", "name": "Drone 1"}, {"stream": "drone2", "name": "Field cam"}]}


def test_write_config_and_read_back(tmp_path):
    paths = configure.Paths(str(tmp_path))
    configure.write_config(CONFIG, paths)
    env = configure.read_env(paths)
    assert env["AGROCAST_API_KEY"] == "agk_abc-DEF_123" and env["AGROCAST_ROLE"] == "ai"
    assert env["AGROCAST_STREAMS"] == "drone,drone2"
    assert json.load(open(paths.cameras)) == [{"stream": "drone", "name": "Drone 1"},
                                              {"stream": "drone2", "name": "Field cam"}]
    if os.name != "nt":
        assert oct(os.stat(paths.env).st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("key,value", [("api_key", "x\nAGROCAST_ROLE=live"), ("api_key", "a b"), ("api_key", "abc\n"),
                                       ("client", ""), ("role", "gpu"), ("central_url", "http://x/$(id)")])
def test_unsafe_or_missing_values_are_refused_and_nothing_written(tmp_path, key, value):
    paths = configure.Paths(str(tmp_path))
    with pytest.raises(ValueError):
        configure.write_config({**CONFIG, key: value}, paths)
    assert not os.path.exists(paths.env)


def test_bad_stream_refused(tmp_path):
    with pytest.raises(ValueError):
        configure.write_config({**CONFIG, "cameras": [{"stream": "../x", "name": "x"}]}, configure.Paths(str(tmp_path)))


def test_render_mediamtx_puts_ip_and_password_in():
    tmpl = open(configure.TEMPLATE).read()
    out = configure.render_mediamtx(tmpl, "13.1.2.3", "ab" * 20)
    assert "webrtcAdditionalHosts: [13.1.2.3]" in out and f"pass: {'ab' * 20}" in out
    assert "__" not in out
    with pytest.raises(ValueError):
        configure.render_mediamtx(tmpl, "not-an-ip", "ab" * 20)
    with pytest.raises(ValueError):
        configure.render_mediamtx(tmpl, "13.1.2.3", "")


def test_mediamtx_template_keeps_api_local_and_publishing_locked():
    tmpl = open(configure.TEMPLATE).read()
    assert "apiAddress: 127.0.0.1:9997" in tmpl
    assert "authMethod: internal" in tmpl and "user: publisher" in tmpl


def test_worker_plan():
    ai = {"AGROCAST_ROLE": "ai", "AGROCAST_STREAMS": "drone,drone2"}
    assert configure.worker_plan(ai, ["agrocast-worker@drone.service", "agrocast-worker@old.service"]) == (
        ["agrocast-worker@drone.service", "agrocast-worker@drone2.service"], ["agrocast-worker@old.service"])
    live = {"AGROCAST_ROLE": "live", "AGROCAST_STREAMS": "drone"}
    assert configure.worker_plan(live, ["agrocast-worker@drone.service"]) == ([], ["agrocast-worker@drone.service"])


def test_boot_renders_mediamtx_from_current_ip(tmp_path, monkeypatch):
    paths = configure.Paths(str(tmp_path))
    assert configure.boot(paths, systemctl="") == 0          # nothing deployed yet: fine, no-op
    assert not os.path.exists(paths.mediamtx)
    configure.write_config(CONFIG, paths)
    monkeypatch.setenv("AGROCAST_PUBLIC_IP", "3.4.5.6")
    assert configure.boot(paths, systemctl="") == 0
    assert "webrtcAdditionalHosts: [3.4.5.6]" in open(paths.mediamtx).read()
    monkeypatch.setenv("AGROCAST_PUBLIC_IP", "7.7.7.7")           # restarted: new IP
    configure.boot(paths, systemctl="")
    assert "webrtcAdditionalHosts: [7.7.7.7]" in open(paths.mediamtx).read()


def test_boot_records_the_ip_for_the_control_api(tmp_path, monkeypatch):
    from edge.control_api.routes.health_routes import configured_ip
    paths = configure.Paths(str(tmp_path))
    configure.write_config(CONFIG, paths)
    monkeypatch.setenv("AGROCAST_PUBLIC_IP", "3.4.5.6")
    configure.boot(paths, systemctl="")
    assert configured_ip(paths.public_ip) == "3.4.5.6"
    assert configured_ip(str(tmp_path / "missing")) is None
