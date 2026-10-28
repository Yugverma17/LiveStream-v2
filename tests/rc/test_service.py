"""The agent as an Android-app service: pairing, status, safe self-update, the loop."""

import hashlib
import io
import json
import os
import tarfile

from rc.gimbal_agent import service

from .fakes import FakeGimbal, FakeResponse


class Http:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def _answer(self, url):
        self.calls.append(url)
        for part, resp in self.routes.items():
            if part in url:
                return resp() if callable(resp) else resp
        return FakeResponse(404)

    def get(self, url, **kw):
        return self._answer(url)

    def post(self, url, **kw):
        self.calls.append(("POST", kw.get("json")))
        return self._answer(url)


AGENT = {"central_url": "https://central.test", "client": "acme", "camera_id": "cam_drone",
         "device_token": "agd_x", "camera_name": "Drone 1"}


def test_pairing_saves_settings_and_reports_errors(tmp_path):
    ok_http = Http({"/api/pair": FakeResponse(200, AGENT)})
    assert service.pair(str(tmp_path), "https://central.test", "4821-7730", http=ok_http) == (True, "Drone 1")
    assert ok_http.calls[0] == ("POST", {"code": "48217730"})
    assert json.load(open(tmp_path / "agent.json"))["device_token"] == "agd_x" and service.is_paired(str(tmp_path))
    assert service.pair(str(tmp_path), "x", "123")[0] is False
    bad = Http({"/api/pair": FakeResponse(403)})
    assert "didn't work" in service.pair(str(tmp_path / "b"), "https://central.test", "12345678", http=bad)[1]

    class Offline:
        def post(self, *a, **k):
            raise OSError("no network")
    assert "internet" in service.pair(str(tmp_path / "c"), "https://central.test", "12345678", http=Offline())[1]


def test_unpaired_run_says_so(tmp_path):
    assert service.run(str(tmp_path), should_stop=lambda: False) == "stopped"
    assert service.read_status(str(tmp_path))["state"] == "unpaired"


def test_loop_reports_waiting_then_stops_the_gimbal(tmp_path):
    (tmp_path / "agent.json").write_text(json.dumps(AGENT))
    http = Http({"/api/discover/remote": FakeResponse(200, {"server_state": "stopped"}),
                 "/api/agent/manifest": FakeResponse(404)})
    ticks = iter(range(3))
    clock = iter(float(i) for i in range(100))
    g = FakeGimbal()
    result = service.run(str(tmp_path), should_stop=lambda: next(ticks, None) is None, gimbal=g, http=http,
                         clock=lambda: next(clock), sleep=lambda s: None)
    assert result == "stopped"
    st = service.read_status(str(tmp_path))
    assert st["state"] == "waiting" and "Drone 1" in st["message"]
    assert g.calls[-1] == ("stop",)                       # always leaves the gimbal stopped


def _package(version, files=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in (files or {"gimbal_agent/__init__.py": b"", "gimbal_agent/VERSION": version.encode()}).items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_update_is_verified_and_unpacked_next_to_the_old_one(tmp_path):
    pkg = _package("0123456789ab")
    http = Http({"/api/agent/manifest": FakeResponse(200, {"version": "0123456789ab",
                                                           "sha256": hashlib.sha256(pkg).hexdigest()}),
                 "/api/agent/package/": lambda: type("R", (), {"status_code": 200, "content": pkg})()})
    assert service.install_update(str(tmp_path), "https://central.test", "acme", http=http) == "0123456789ab"
    path = service.current_package(str(tmp_path))
    assert path and open(os.path.join(path, "gimbal_agent", "VERSION")).read() == "0123456789ab"
    assert any("client" not in str(c) for c in http.calls)


def test_bad_update_is_refused_and_current_kept(tmp_path):
    pkg = _package("0123456789ab")
    wrong_sha = Http({"/api/agent/manifest": FakeResponse(200, {"version": "0123456789ab", "sha256": "00" * 32}),
                      "/api/agent/package/": lambda: type("R", (), {"status_code": 200, "content": pkg})()})
    assert service.install_update(str(tmp_path), "https://central.test", "acme", http=wrong_sha) is None
    assert service.current_package(str(tmp_path)) is None
    sneaky = _package("0123456789ab", {"../evil.py": b"x", "gimbal_agent/__init__.py": b""})
    http = Http({"/api/agent/manifest": FakeResponse(200, {"version": "0123456789ab",
                                                           "sha256": hashlib.sha256(sneaky).hexdigest()}),
                 "/api/agent/package/": lambda: type("R", (), {"status_code": 200, "content": sneaky})()})
    service.install_update(str(tmp_path), "https://central.test", "acme", http=http)
    assert not (tmp_path / "agent" / "evil.py").exists() and not (tmp_path / "evil.py").exists()
    assert service.install_update(str(tmp_path), "https://central.test", "acme",
                                  http=Http({"/api/agent/manifest": FakeResponse(200, {"version": "../x", "sha256": "a"})})) is None


def test_unpair_forgets_the_remote(tmp_path):
    (tmp_path / "agent.json").write_text(json.dumps(AGENT))
    service.write_status(str(tmp_path), "connected", "Connected - Drone 1")
    service.unpair(str(tmp_path))
    assert not service.is_paired(str(tmp_path)) and service.read_status(str(tmp_path))["state"] == "starting"


def test_connected_but_camera_silent_says_so_on_the_remote(tmp_path, monkeypatch):
    (tmp_path / "agent.json").write_text(json.dumps(AGENT))

    class Api:
        def poll_cmd(self, wait=0.0, applied=None):
            return {"pan": 0, "tilt": 0, "zoom": 0, "ts": 0}

        def report_status(self, **kw):
            pass

    class Link:
        def __init__(self, *a, **k):
            self.api, self.failing_since = Api(), None

        def current(self, now):
            return self.api

        def report(self, ok, now):
            pass

    monkeypatch.setattr(service, "ServerLink", Link)
    http = Http({"/api/agent/manifest": FakeResponse(404)})
    g = FakeGimbal()
    g.reachable = False
    ticks = iter(range(2))
    clock = iter(float(i) for i in range(100))
    service.run(str(tmp_path), should_stop=lambda: next(ticks, None) is None, gimbal=g, http=http,
                clock=lambda: next(clock), sleep=lambda s: None)
    st = service.read_status(str(tmp_path))
    assert st["state"] == "no_camera" and "camera isn't answering" in st["message"] and "Drone 1" in st["message"]


# ---------------------------------------------------------------- the remote's log, sent to central
def test_log_lines_go_to_central_and_wait_when_it_is_down():
    import logging

    from rc.gimbal_agent import config, remote_log
    cfg = config.AgentConfig(camera_id="cam_drone", central_url="https://central.test", client="acme",
                             device_token="agd_x")
    down = {"on": True}
    posts = []

    class H2:
        def post(self, url, json=None, headers=None, timeout=None):
            if down["on"]:
                raise OSError("offline")
            posts.append((url, json, headers))
            return FakeResponse(200)

    h = remote_log.RemoteLog(cfg, http=H2())
    logger = logging.getLogger("gimbal")
    logger.addHandler(h)
    logger.setLevel(logging.INFO)
    try:
        logger.info("[ZOOM] cmd=+1 NO ACK")
        logging.getLogger("urllib3.connectionpool").warning("retrying")      # never shipped
        assert h.flush_once() is False and len(h.pending) == 1                # kept for later
        down["on"] = False
        assert h.flush_once() is True and not h.pending
        url, body, headers = posts[0]
        assert url == "https://central.test/api/agent/log" and headers == {"X-Device-Token": "agd_x"}
        assert body["client"] == "acme" and body["camera"] == "cam_drone"
        assert len(body["lines"]) == 1 and body["lines"][0].endswith("[ZOOM] cmd=+1 NO ACK")
    finally:
        logger.removeHandler(h)
    assert remote_log.attach(config.AgentConfig(api_base="http://x", api_key="k")) is None   # static: nothing
