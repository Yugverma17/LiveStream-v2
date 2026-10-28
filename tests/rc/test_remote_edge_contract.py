"""The MK15's agent and a real edge control API over real HTTP: a press in the portal reaches
the gimbal at once (long-poll), and the control delay comes back to the portal."""

import socket
import threading
import time

import pytest
import requests
import uvicorn

from edge.control_api.app import create_app
from rc.gimbal_agent.bridge import Bridge
from rc.gimbal_agent.discovery import Server
from rc.gimbal_agent.link import EdgeApi

from .fakes import FakeGimbal, FakeLink

KEY = "contract-key"


@pytest.fixture(scope="module")
def base_url(tmp_path_factory):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    app = create_app(KEY, str(tmp_path_factory.mktemp("db") / "c.db"), mediamtx_api="http://127.0.0.1:1")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True


class TimedGimbal(FakeGimbal):
    def __init__(self):
        super().__init__(attitude={"yaw": 0, "pitch": 0, "roll": 0}, zoom=1.0)
        self.speeds = []

    def send_speed(self, pan, tilt):
        self.calls.append(("send_speed", pan, tilt))
        self.speeds.append((time.time(), pan, tilt))


def portal(base, path, body):
    return requests.post(f"{base}/{path}", json=body, headers={"X-Api-Key": KEY}, timeout=3).json()


def until(cond, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_press_and_release_reach_the_gimbal_at_once_and_the_delay_is_reported(base_url):
    portal(base_url, "add_camera", {"name": "Drone 1", "stream": "drone"})
    g = TimedGimbal()
    api = EdgeApi(Server(base_url, KEY, "static"), "cam_drone")
    b = Bridge(g, FakeLink(api))
    stop = threading.Event()
    t = threading.Thread(target=b.run, args=(stop.is_set,), daemon=True)
    t.start()
    try:
        assert until(lambda: b.latest is not None)
        time.sleep(0.3)                                            # the remote's poll is now held open
        pressed = time.time()
        portal(base_url, "set_gimbal_cmd", {"camera_id": "cam_drone", "pan": 40, "client": "ptest", "seq": 1})
        assert until(lambda: any(p == 40 for _, p, _ in g.speeds))
        assert next(ts for ts, p, _ in g.speeds if p == 40) - pressed < 0.1      # not up to 0.1 s + a poll
        released = time.time()
        portal(base_url, "set_gimbal_cmd", {"camera_id": "cam_drone", "pan": 0, "client": "ptest", "seq": 2})
        assert until(lambda: any(ts > released and p == 0 for ts, p, _ in g.speeds))
        assert next(ts for ts, p, _ in g.speeds if ts > released and p == 0) - released < 0.1

        def control():
            st = requests.get(f"{base_url}/get_gimbal_status", params={"camera_id": "cam_drone"},
                              headers={"X-Api-Key": KEY}, timeout=3).json()
            return st.get("control") or {}
        assert until(lambda: control().get("seq") == 2)            # told on the remote's next poll
        c = control()
        assert c["client"] == "ptest" and 0 <= c["delay_ms"] < 100
        time.sleep(1.2)                                            # a quiet second: polls held open
        status = requests.get(f"{base_url}/status", headers={"X-Api-Key": KEY}, timeout=3).json()
        assert [x["remote_connected"] for x in status["cameras"] if x["id"] == "cam_drone"] == [True]
    finally:
        stop.set()
        t.join(5)
    assert g.calls[-1] == ("stop",)


def test_an_old_remote_still_gets_its_commands_at_once(base_url):
    portal(base_url, "set_gimbal_cmd", {"camera_id": "cam_old", "pan": 25})
    start = time.time()
    r = requests.get(f"{base_url}/get_gimbal_cmd", params={"camera_id": "cam_old"},
                     headers={"X-Api-Key": KEY}, timeout=3).json()
    r2 = requests.get(f"{base_url}/get_gimbal_cmd", params={"camera_id": "cam_old"},
                      headers={"X-Api-Key": KEY}, timeout=3).json()
    assert r["pan"] == 25 and r2["pan"] == 25 and time.time() - start < 0.5   # no waiting without ?wait
