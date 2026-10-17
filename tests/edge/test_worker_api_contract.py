"""The AI worker and the control API talking over real HTTP, the way they do on a server.

Also plays the website's part (query-string key, like today's site) to prove a website
setting reaches the worker and the worker's output reaches the website and the remote.
"""

import socket
import threading
import time

import pytest
import requests
import uvicorn

from edge.ai_worker.api_client import ControlApi
from edge.ai_worker.comms import Comms
from edge.ai_worker.state import SharedState
from edge.control_api.app import create_app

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


def website(base, path, body=None):
    url = f"{base}/{path}?apikey={KEY}"           # today's website style
    return requests.post(url, json=body or {}, timeout=3) if body is not None else requests.get(url, timeout=3)


def test_worker_and_api_agree_end_to_end(base_url):
    api = ControlApi(base_url, KEY, "cam_drone")
    state = SharedState()
    comms = Comms(api, state, 1920, 1080)

    # website adds a camera and changes settings -> the worker picks them up
    website(base_url, "add_camera", {"name": "Drone 1", "stream": "drone"})
    website(base_url, "set_config", {"camera_id": "cam_drone", "conf": 0.4, "model": "yolov8n.pt",
                                     "classes": {"0": "person", "19": "cow"}, "follow_speed": 30})
    comms._poll_settings()
    s = state.settings()
    assert (s.class_ids, s.conf, s.model, s.follow_speed) == ((0, 19), 0.4, "yolov8n.pt", 30.0)

    # website starts a session -> the worker is told to reset
    website(base_url, "start_session", {})
    comms._poll_settings()
    assert state.take_reset() is True

    # worker publishes counts and boxes -> the website sees them
    state.publish_frame([{"id": 7, "cls": 0, "label": "person", "x": .5, "y": .5, "w": .1, "h": .2}],
                        {"0": {"label": "person", "in_frame": 1, "total": 3, "unique": 2}}, {})
    comms._push_counts()
    comms._push_detections()
    assert website(base_url, "get_counts").json()["cam_drone"]["0"]["total"] == 3
    assert requests.get(f"{base_url}/get_detections", params={"apikey": KEY, "camera_id": "cam_drone"},
                        timeout=3).json()["boxes"][0]["id"] == 7

    # website clicks box 7 -> worker follows -> the remote's poll carries the command
    website(base_url, "set_follow_target", {"camera_id": "cam_drone", "track_id": 7, "class_id": 0})
    comms._poll_target()
    assert state.selection() == (7, 0)
    state.publish_frame([], {}, {}, correction={"pan": 12.0, "tilt": 0.0, "found": True, "ts": time.time()})
    comms._push_follow(time.time())
    remote = requests.get(f"{base_url}/get_gimbal_cmd", params={"apikey": KEY, "camera_id": "cam_drone"},
                          timeout=3).json()
    assert remote["follow"]["pan"] == 12.0 and remote["follow"]["active"] is True

    # heartbeat -> admin status light; session saved on stop
    comms._heartbeat()
    status = requests.get(f"{base_url}/status", headers={"X-Api-Key": KEY}, timeout=3).json()
    assert status["cameras"][0]["worker_alive"] is True
    assert status["cameras"][0]["remote_connected"] is True
    assert api.save_session({"camera": "ZR10 Main", "counts": {"person": {"total": 3}}})
    assert website(base_url, "get_sessions").json()[0]["camera_id"] == "cam_drone"


def test_wrong_key_is_rejected_and_the_worker_just_gets_nothing(base_url):
    bad = ControlApi(base_url, "wrong", "cam_drone")
    assert bad.get_config() is None              # no exception: the worker keeps running
    assert bad.set_counts({}) is False
