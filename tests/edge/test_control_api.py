"""Control API: same behaviour as the original detection_api.py, plus the fixes."""

import json
import warnings

import pytest

warnings.filterwarnings("ignore", category=DeprecationWarning)
from fastapi.testclient import TestClient  # noqa: E402

from edge.control_api.app import create_app  # noqa: E402
from edge.control_api.routes import follow_routes  # noqa: E402

KEY = "test-key"
H = {"X-Api-Key": KEY}


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(KEY, str(tmp_path / "c.db"), mediamtx_api="http://127.0.0.1:1"))


def post(c, path, body=None):
    return c.post(f"/{path}", headers=H, json=body if body is not None else {})


def get(c, path, **params):
    return c.get(f"/{path}", headers=H, params=params)


# ---------------------------------------------------------------- auth
def test_health_needs_no_key(client):
    assert client.get("/health").json() == {"status": "running", "version": "5.0"}


def test_key_works_as_header_or_query_and_bad_keys_get_the_original_error(client):
    assert client.get("/get_cameras", headers=H).status_code == 200
    assert client.get("/get_cameras", params={"apikey": KEY}).status_code == 200
    bad = client.get("/get_cameras", params={"apikey": "nope"})
    assert bad.status_code == 403 and bad.json() == {"error": "unauthorized"}


# ---------------------------------------------------------------- cameras + settings
def test_add_camera_is_idempotent_and_seeds_default_settings(client):
    a = post(client, "add_camera", {"name": "Drone 1", "stream": "drone"}).json()
    assert a["camera"]["id"] == "cam_drone" and a["camera"]["ai_stream"] == "drone_ai"
    post(client, "add_camera", {"name": "Renamed", "stream": "drone"})
    cams = get(client, "get_cameras").json()
    assert len(cams) == 1 and cams[0]["name"] == "Renamed"
    assert get(client, "get_config", camera_id="cam_drone").json()["classes"] == {
        "0": "person", "56": "chair", "63": "laptop"}


def test_rename_and_remove_camera(client):
    post(client, "add_camera", {"name": "D", "stream": "drone2"})
    assert post(client, "rename_camera", {"id": "cam_drone2", "name": "North"}).json()["camera"]["name"] == "North"
    assert post(client, "rename_camera", {"id": "nope", "name": "x"}).status_code == 404
    post(client, "set_counts", {"camera_id": "cam_drone2", "counts": {"0": {}}})
    post(client, "remove_camera", {"id": "cam_drone2"})
    assert get(client, "get_cameras").json() == []
    assert "cam_drone2" not in get(client, "get_all_configs").json()
    assert "cam_drone2" not in get(client, "get_counts").json()


def test_set_config_merges_and_clamps_follow_speed(client):
    r = post(client, "set_config", {"camera_id": "cam_x", "conf": 0.4, "follow_speed": 500,
                                    "follow_enabled": False}).json()
    assert r["config"] == {"conf": 0.4, "model": "yolov8s.pt", "classes": {},
                           "follow_speed": 60.0, "follow_enabled": False}
    post(client, "set_config", {"camera_id": "cam_x", "follow_speed": -3})
    assert get(client, "get_config", camera_id="cam_x").json()["follow_speed"] == 2.0


def test_settings_validation_matches_the_original(client):
    assert post(client, "set_classes", {"camera_id": "c"}).status_code == 400
    assert client.post("/set_config", headers=H).status_code == 400          # no body
    assert post(client, "set_overlay", {"camera_id": "c", "overlay": False}).json()["overlay"] is False


# ---------------------------------------------------------------- counts, resets, sessions
def test_resets_are_per_camera_so_every_drone_resets(client):
    """The multi-drone bug: one global flag meant only the first worker to read it reset."""
    post(client, "add_camera", {"name": "1", "stream": "drone"})
    post(client, "add_camera", {"name": "2", "stream": "drone2"})
    post(client, "start_session")
    assert get(client, "get_reset_flag", camera_id="cam_drone").json() == {"reset": True}
    assert get(client, "get_reset_flag", camera_id="cam_drone2").json() == {"reset": True}
    assert get(client, "get_reset_flag", camera_id="cam_drone").json() == {"reset": False}


def test_reset_with_a_camera_id_only_resets_that_camera(client):
    post(client, "add_camera", {"name": "1", "stream": "drone"})
    post(client, "add_camera", {"name": "2", "stream": "drone2"})
    post(client, "reset_counts", {"camera_id": "cam_drone2"})
    assert get(client, "get_reset_flag", camera_id="cam_drone").json()["reset"] is False
    assert get(client, "get_reset_flag", camera_id="cam_drone2").json()["reset"] is True


def test_session_lifecycle(client):
    assert post(client, "stop_session").json() == {"error": "No active session"}
    post(client, "start_session")
    assert get(client, "get_session_status").json()["active"] is True
    post(client, "set_counts", {"camera_id": "cam_drone", "counts": {"0": {"total": 4}}})
    s = post(client, "stop_session", {"camera": "Drone 1", "camera_id": "cam_drone",
                                      "model": "yolov8n.pt"}).json()["session"]
    assert s["counts"] == {"cam_drone": {"0": {"total": 4}}} and s["model"] == "yolov8n.pt"
    assert get(client, "get_session_status").json()["active"] is False
    post(client, "save_session", {"camera_id": "cam_drone", "counts": {"person": {}}})
    sessions = get(client, "get_sessions").json()
    assert len(sessions) == 2 and sessions[0]["counts"] == {"person": {}}     # newest first
    post(client, "clear_sessions")
    assert get(client, "get_sessions").json() == []


def test_only_the_last_100_sessions_are_kept(client):
    for i in range(105):
        post(client, "save_session", {"camera": str(i)})
    sessions = get(client, "get_sessions").json()
    assert len(sessions) == 100 and sessions[0]["camera"] == "104"


# ---------------------------------------------------------------- gimbal
def test_gimbal_command_is_clamped_and_one_shots_fire_once(client):
    post(client, "set_gimbal_cmd", {"pan": 500, "tilt": -7, "zoom": 3})
    post(client, "gimbal_center")
    first = get(client, "get_gimbal_cmd").json()
    assert (first["pan"], first["tilt"], first["zoom"], first["center"]) == (100, -7, 1, True)
    assert get(client, "get_gimbal_cmd").json()["center"] is False


def test_one_shot_validation(client):
    assert post(client, "gimbal_focus", {"touch_x": "a"}).status_code == 400
    post(client, "set_gimbal_zoom_target", {"zoom": 99})
    assert get(client, "get_gimbal_cmd").json()["zoom_target"] == 30.0


def test_presets_save_with_the_gimbals_true_angle_then_recall(client):
    assert post(client, "gimbal_request_save_preset", {}).status_code == 400
    post(client, "gimbal_request_save_preset", {"preset_id": "p1", "name": "Gate"})
    assert get(client, "get_gimbal_cmd").json()["save_preset_request"] == {"preset_id": "p1", "name": "Gate"}
    post(client, "gimbal_save_preset", {"preset_id": "p1", "name": "Gate", "yaw": 12.5, "pitch": -30})
    assert get(client, "get_gimbal_presets").json() == {"p1": {"name": "Gate", "yaw": 12.5, "pitch": -30.0}}
    post(client, "gimbal_recall_preset", {"preset_id": "p1"})
    assert get(client, "get_gimbal_cmd").json()["attitude_target"] == {"yaw": 12.5, "pitch": -30.0}
    assert post(client, "gimbal_recall_preset", {"preset_id": "zzz"}).status_code == 404
    post(client, "remove_gimbal_preset", {"preset_id": "p1"})
    assert get(client, "get_gimbal_presets").json() == {}


def test_gimbal_status_readouts_merge(client):
    post(client, "report_gimbal_status", {"yaw": 5})
    post(client, "report_gimbal_status", {"zoom": 3.5})
    s = get(client, "get_gimbal_status").json()
    assert s["yaw"] == 5 and s["zoom"] == 3.5


# ---------------------------------------------------------------- follow
def test_follow_target_and_command_flow(client):
    assert post(client, "set_follow_target", {}).status_code == 400
    assert post(client, "set_follow_target", {"track_id": "x"}).status_code == 400
    post(client, "set_follow_target", {"track_id": 7, "class_id": 0})
    assert get(client, "get_follow_target").json()["track_id"] == 7
    post(client, "set_follow_cmd", {"pan": 12, "tilt": 0, "active": True, "track_id": 7})
    assert get(client, "get_gimbal_cmd").json()["follow"]["pan"] == 12
    assert get(client, "get_follow_status").json()["following"] is True


def test_a_late_lost_report_cannot_wipe_a_newer_click(client):
    post(client, "set_follow_target", {"track_id": 9})                  # user clicked 9
    post(client, "set_follow_cmd", {"active": False, "track_id": 7})    # stale report about 7
    assert get(client, "get_follow_target").json()["track_id"] == 9
    post(client, "set_follow_cmd", {"active": False, "track_id": 9})
    assert get(client, "get_follow_target").json() == {}


def test_stop_follow(client):
    post(client, "set_follow_target", {"track_id": 3})
    post(client, "stop_follow")
    assert get(client, "get_follow_target").json() == {}
    assert get(client, "get_gimbal_cmd").json()["follow"]["active"] is False


def test_stale_detections_are_hidden(client, monkeypatch):
    post(client, "push_detections", {"boxes": [{"id": 1}], "w": 1920, "h": 1080})
    assert get(client, "get_detections").json()["boxes"] == [{"id": 1}]
    real = follow_routes.time.time
    monkeypatch.setattr(follow_routes.time, "time", lambda: real() + 4)
    assert get(client, "get_detections").json()["boxes"] == []


# ---------------------------------------------------------------- status lights
def test_status_reports_worker_remote_and_unknown_video(client):
    post(client, "add_camera", {"name": "D1", "stream": "drone"})
    s = get(client, "status").json()["cameras"][0]
    assert (s["worker_alive"], s["remote_connected"], s["video_in"]) == (False, False, None)
    post(client, "worker_heartbeat", {"camera_id": "cam_drone", "uptime_s": 40})
    get(client, "get_gimbal_cmd", camera_id="cam_drone")
    s = get(client, "status").json()["cameras"][0]
    assert s["worker_alive"] and s["remote_connected"] and s["worker_uptime_s"] == 40


def test_status_reads_mediamtx_when_available(client, monkeypatch):
    from edge.control_api.mediamtx import MediamtxProbe
    post(client, "add_camera", {"name": "D1", "stream": "drone"})
    monkeypatch.setattr(MediamtxProbe, "paths", lambda self: {
        "drone": {"ready": True, "readers": 2}, "drone_ai": {"ready": False, "readers": 0}})
    s = get(client, "status").json()
    assert s["mediamtx_reachable"] is True
    cam = s["cameras"][0]
    assert (cam["video_in"], cam["ai_video_out"], cam["viewers"]) == (True, False, 2)


# ---------------------------------------------------------------- persistence + robustness
def test_data_survives_a_restart(tmp_path):
    db = str(tmp_path / "p.db")
    c1 = TestClient(create_app(KEY, db))
    post(c1, "add_camera", {"name": "D1", "stream": "drone"})
    post(c1, "set_config", {"camera_id": "cam_drone", "conf": 0.6})
    post(c1, "gimbal_save_preset", {"preset_id": "p", "yaw": 1, "pitch": 2})
    post(c1, "save_session", {"camera": "D1"})
    c2 = TestClient(create_app(KEY, db))
    assert get(c2, "get_cameras").json()[0]["id"] == "cam_drone"
    assert get(c2, "get_config", camera_id="cam_drone").json()["conf"] == 0.6
    assert "p" in get(c2, "get_gimbal_presets").json()
    assert len(get(c2, "get_sessions").json()) == 1


def test_the_original_data_file_is_imported_once(tmp_path):
    legacy = tmp_path / "agrocast_data.json"
    legacy.write_text(json.dumps({
        "cameras": [{"id": "cam_drone", "name": "Old", "stream": "drone", "ai_stream": "drone_ai", "added_at": 1}],
        "sessions": [{"id": "s2"}, {"id": "s1"}],
        "camera_configs": {"cam_drone": {"conf": 0.3, "model": "yolov8m.pt", "classes": {"0": "person"}}},
        "gimbal_presets": {"cam_drone": {"p1": {"name": "Gate", "yaw": 3, "pitch": 4}}},
    }))
    c = TestClient(create_app(KEY, str(tmp_path / "n.db"), legacy_json=str(legacy)))
    assert get(c, "get_cameras").json()[0]["name"] == "Old"
    assert get(c, "get_config", camera_id="cam_drone").json()["model"] == "yolov8m.pt"
    assert [s["id"] for s in get(c, "get_sessions").json()] == ["s2", "s1"]   # order kept
    assert get(c, "get_gimbal_presets", camera_id="cam_drone").json()["p1"]["name"] == "Gate"


def test_an_internal_error_fails_one_request_not_the_server(tmp_path):
    # behave like a real HTTP client: get the 500 instead of re-raising inside the test
    client = TestClient(create_app(KEY, str(tmp_path / "e.db")), raise_server_exceptions=False)
    store = client.app.state.store
    original = store.cameras
    store.cameras = lambda: (_ for _ in ()).throw(RuntimeError("disk error"))
    r = get(client, "get_cameras")
    assert r.status_code == 500 and r.json() == {"error": "internal error"}
    store.cameras = original
    assert get(client, "get_gimbal_cmd").status_code == 200        # still serving
    assert get(client, "get_cameras").status_code == 200


# ---------------------------------------------------------------- input checks (security)
def test_set_config_accepts_only_the_four_models(client):
    post(client, "add_camera", {"name": "D", "stream": "drone"})
    for model in ("yolov8n.pt", "yolov8s.pt", "yolov8m.pt", "yolov8x.pt"):
        assert post(client, "set_config", {"camera_id": "cam_drone", "model": model}).status_code == 200
    for bad in ("https://example.com/evil.pt", "../../tmp/evil.pt", "/tmp/evil.pt", "yolov8s", "", None, 5):
        r = post(client, "set_config", {"camera_id": "cam_drone", "model": bad, "conf": 0.9})
        assert r.status_code == 400 and "model must be one of" in r.json()["error"], bad
    cfg = get(client, "get_config", camera_id="cam_drone").json()
    assert cfg["model"] == "yolov8x.pt" and cfg["conf"] == 0.25          # a refused request changes nothing


def test_cameras_need_plain_stream_names_and_short_names(client):
    for bad in ("a'b", "x<y", "a b", "a/b", "", "d" * 65):
        assert post(client, "add_camera", {"name": "D", "stream": bad}).status_code == 400, bad
    assert post(client, "add_camera", {"name": "D", "stream": "ok", "ai_stream": "x\"y"}).status_code == 400
    assert post(client, "add_camera", {"name": "  ", "stream": "ok"}).status_code == 400
    assert post(client, "add_camera", {"name": "n" * 81, "stream": "ok"}).status_code == 400
    assert get(client, "get_cameras").json() == []                       # nothing half-added
    cam = post(client, "add_camera", {"name": "  Ravi's <drone>  ", "stream": "drone-2_b"}).json()["camera"]
    assert cam["id"] == "cam_drone-2_b" and cam["ai_stream"] == "drone-2_b_ai"
    assert cam["name"] == "Ravi's <drone>"                              # free text: the website escapes it
    assert post(client, "rename_camera", {"id": "cam_drone-2_b", "name": "n" * 81}).status_code == 400
    assert post(client, "rename_camera", {"id": "cam_drone-2_b", "name": "North"}).json()["camera"]["name"] == "North"


def test_gimbal_poll_carries_the_servers_clock(client):
    """The remote judges command age against this, not its own (possibly wrong) clock."""
    import time as _t
    post(client, "set_gimbal_cmd", {"camera_id": "cam_drone", "pan": 20})
    c = get(client, "get_gimbal_cmd", camera_id="cam_drone").json()
    assert abs(c["now"] - _t.time()) < 5 and 0 <= c["now"] - c["ts"] < 5


# ---------------------------------------------------------------- thermal (ZT6/ZT30)
def test_measure_temperature_round_trip(client):
    assert post(client, "gimbal_measure_temp", {"camera_id": "cam_drone", "x": 1.5, "y": 0.2}).status_code == 400
    assert post(client, "gimbal_measure_temp", {"camera_id": "cam_drone", "x": "a"}).status_code == 400
    rid = post(client, "gimbal_measure_temp", {"camera_id": "cam_drone", "x": 0.25, "y": 0.5}).json()["request_id"]
    c = get(client, "get_gimbal_cmd", camera_id="cam_drone").json()
    assert c["measure_temp"] == {"x": 0.25, "y": 0.5, "request_id": rid}
    assert get(client, "get_gimbal_cmd", camera_id="cam_drone").json()["measure_temp"] is None   # once
    post(client, "report_temperature", {"camera_id": "cam_drone", "ok": True, "temp": 36.55, "x": 160, "y": 256,
                                        "nx": 0.25, "ny": 0.5, "request_id": rid, "junk": "x"})
    t = get(client, "get_temperature", camera_id="cam_drone").json()
    assert t["temp"] == 36.55 and t["request_id"] == rid and "junk" not in t
    assert get(client, "get_temperature", camera_id="cam_drone2").json() == {}


def test_view_switch_and_camera_readout(client):
    assert post(client, "gimbal_set_image_type", {"camera_id": "cam_drone", "image_type": "x"}).status_code == 400
    post(client, "gimbal_set_image_type", {"camera_id": "cam_drone", "image_type": "thermal"})
    assert get(client, "get_gimbal_cmd", camera_id="cam_drone").json()["image_type"] == "thermal"
    post(client, "report_gimbal_status", {"camera_id": "cam_drone", "zoom": 2.0, "model": "ZT6", "zoom_max": 6.0,
                                          "thermal": True, "scene_max": 52.3, "scene_min": 18.1})
    st = get(client, "get_gimbal_status", camera_id="cam_drone").json()
    assert (st["model"], st["zoom_max"], st["thermal"], st["scene_max"]) == ("ZT6", 6.0, True, 52.3)


def test_camera_choice_is_saved_and_sent_to_the_remote(client):
    post(client, "add_camera", {"name": "D", "stream": "drone"})
    assert post(client, "set_config", {"camera_id": "cam_drone", "camera_model": "nope"}).status_code == 400
    assert get(client, "get_gimbal_cmd", camera_id="cam_drone").json()["camera_model"] is None    # auto
    post(client, "set_config", {"camera_id": "cam_drone", "camera_model": "ZT6"})
    assert get(client, "get_config", camera_id="cam_drone").json()["camera_model"] == "ZT6"
    assert get(client, "get_gimbal_cmd", camera_id="cam_drone").json()["camera_model"] == "ZT6"


def test_view_is_passed_to_the_portal_and_temperatures_can_be_cleared(client):
    post(client, "report_gimbal_status", {"camera_id": "cam_drone", "model": "ZT6", "thermal": True,
                                          "scene_max": 52.3, "scene_min": 18.1, "view": "thermal"})
    post(client, "report_gimbal_status", {"camera_id": "cam_drone", "view": "wide", "scene_max": None, "scene_min": None})
    st = get(client, "get_gimbal_status", camera_id="cam_drone").json()
    assert st["view"] == "wide" and st["scene_max"] is None and st["scene_min"] is None


def test_end_stops_reach_the_portal_and_expire(client, monkeypatch):
    post(client, "report_gimbal_status", {"camera_id": "cam_drone", "yaw": 135.0,
                                          "at_limit": ["right", "nonsense", "down"]})
    assert get(client, "get_gimbal_status", camera_id="cam_drone").json()["at_limit"] == ["right", "down"]
    post(client, "report_gimbal_status", {"camera_id": "cam_drone", "zoom": 2.0})     # readout without it
    st = get(client, "get_gimbal_status", camera_id="cam_drone").json()
    assert st["at_limit"] == ["right", "down"] and "limit_ts" not in st
    post(client, "report_gimbal_status", {"camera_id": "cam_drone", "at_limit": []})   # turned away
    assert get(client, "get_gimbal_status", camera_id="cam_drone").json()["at_limit"] == []
    post(client, "report_gimbal_status", {"camera_id": "cam_drone", "at_limit": ["left"]})
    later = time.time() + 6                                  # the MK15 went quiet
    monkeypatch.setattr(time, "time", lambda: later)
    assert "at_limit" not in get(client, "get_gimbal_status", camera_id="cam_drone").json()


# ---------------------------------------------------------------- long-poll (the remote hears commands at once)
import threading  # noqa: E402
import time  # noqa: E402


def test_without_wait_the_poll_answers_at_once_as_before(client):
    start = time.time()
    for _ in range(3):
        c = get(client, "get_gimbal_cmd", camera_id="cam_drone").json()
    assert time.time() - start < 0.5 and c["pan"] == 0 and c["held"] < 0.1


def test_a_waiting_poll_answers_as_soon_as_a_command_arrives(client):
    get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=0.8)       # first poll: at once
    start = time.time()
    c = get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=0.4).json()
    assert 0.35 <= time.time() - start < 0.8 and c["pan"] == 0           # nothing new: waited
    threading.Timer(0.2, lambda: post(client, "set_gimbal_cmd", {"camera_id": "cam_drone", "pan": 40})).start()
    start = time.time()
    c = get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=1.0).json()
    took = time.time() - start
    assert c["pan"] == 40 and 0.15 <= took < 0.6 and abs(c["held"] - took) < 0.2


def test_anything_new_since_the_last_poll_answers_at_once(client):
    get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=0.5)
    post(client, "gimbal_center", {"camera_id": "cam_drone"})            # one-shots
    start = time.time()
    assert get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=1.0).json()["center"] is True
    post(client, "set_follow_cmd", {"camera_id": "cam_drone", "pan": 5})  # follow
    assert get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=1.0).json()["follow"]["pan"] == 5
    post(client, "stop_follow", {"camera_id": "cam_drone"})
    assert get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=1.0).json()["follow"]["active"] is False
    post(client, "set_follow_cmd", {"camera_id": "cam_drone", "active": False})   # still not following:
    assert get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=0.3).json()["held"] >= 0.25  # no wake-up
    start = time.time()
    post(client, "set_gimbal_cmd", {"camera_id": "other", "pan": 9})     # another drone: not ours
    assert time.time() - start < 0.5
    c = get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=0.3).json()
    assert c["center"] is False and c["held"] >= 0.25


def test_wait_is_capped_and_the_remote_light_stays_on(client):
    get(client, "get_gimbal_cmd", camera_id="cam_drone")
    start = time.time()
    get(client, "get_gimbal_cmd", camera_id="cam_drone", wait=30)
    assert time.time() - start < 1.5                                     # MAX_WAIT_S, not 30 s
    seen = client.app.state.live.remote_seen["cam_drone"]
    assert time.time() - seen < 0.3                                      # stamped when it answered


def test_control_delay_from_the_portals_stamp_to_the_remote_applying_it(client):
    r = post(client, "set_gimbal_cmd", {"camera_id": "cam_drone", "pan": 10, "client": "pabc", "seq": 7}).json()
    ts = r["cmd"]["ts"]
    assert "control" not in get(client, "get_gimbal_status", camera_id="cam_drone").json()
    get(client, "get_gimbal_cmd", camera_id="cam_drone", applied_ts=repr(ts), applied_at=repr(ts + 0.085))
    st = get(client, "get_gimbal_status", camera_id="cam_drone").json()
    assert st["control"] == {"client": "pabc", "seq": 7, "received": ts, "applied": ts + 0.085, "delay_ms": 85}
    # an older portal (no stamp), or nonsense: still answered, nothing claimed
    r = post(client, "set_gimbal_cmd", {"camera_id": "cam_drone", "pan": 1, "client": ["x"], "seq": True}).json()
    get(client, "get_gimbal_cmd", camera_id="cam_drone", applied_ts=repr(r["cmd"]["ts"]),
        applied_at=repr(r["cmd"]["ts"] + 0.05))
    st = get(client, "get_gimbal_status", camera_id="cam_drone").json()
    assert st["control"]["client"] is None and st["control"]["delay_ms"] == 50
    for junk in ({"applied_ts": "x", "applied_at": "1"}, {"wait": "nan"}, {"wait": "inf"}, {"wait": "-3"}):
        r = get(client, "get_gimbal_cmd", camera_id="cam_drone", **junk)
        assert r.status_code == 200 and r.json()["held"] < 0.2              # answered, at once
