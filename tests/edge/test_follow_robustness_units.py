"""Unit tests for the auto-follow robustness pieces (branch ai-follow-robustness): camera-motion
estimate, Kalman target filter, comms timing, pipeline resets, control API fields, tracker ids."""

import numpy as np
import pytest

from edge.ai_worker.boxes import Box
from edge.ai_worker.comms import Comms
from edge.ai_worker.follow import FollowEngine
from edge.ai_worker.follow.motion import GlobalMotion
from edge.ai_worker.follow.params import CameraOptics, ZT6_NORMAL, ZT6_THERMAL, optics_for
from edge.ai_worker.follow.target_filter import TargetFilter
from edge.ai_worker.state import SharedState
from tests.edge.test_pipeline_fault_isolation import make as make_pipeline

RNG = np.random.default_rng(3)
SCENE = (RNG.normal(120, 40, (600, 1000))).clip(0, 255).astype(np.uint8)


def view(x, y, w=640, h=360):
    import cv2
    return cv2.cvtColor(np.ascontiguousarray(SCENE[y:y + h, x:x + w]), cv2.COLOR_GRAY2BGR)


# ---------------------------------------------------------------- camera motion
def test_motion_measures_a_pan():
    m = GlobalMotion()
    m.update(view(100, 100))
    s = m.update(view(110, 100))          # camera turned right: the scene moves left 10 px
    assert s.ok and not s.cut
    assert s.dx == pytest.approx(-10 / 640, abs=0.004)
    assert s.dy == pytest.approx(0.0, abs=0.004)


def test_motion_ignores_a_moving_object():
    import cv2
    m = GlobalMotion()
    a, b = view(100, 100), view(100, 100)
    cv2.rectangle(a, (300, 150), (360, 250), (255, 255, 255), -1)
    cv2.rectangle(b, (330, 150), (390, 250), (255, 255, 255), -1)    # only the object moved
    m.update(a, [Box(300, 150, 360, 250, 0, 1, 0.9)])
    s = m.update(b, [Box(330, 150, 390, 250, 0, 1, 0.9)])
    assert s.ok and abs(s.dx) < 0.003


def test_motion_flat_picture_is_not_trusted():
    m = GlobalMotion()
    flat = np.full((360, 640, 3), 50, np.uint8)
    m.update(flat)
    assert not m.update(flat).ok


def test_motion_sees_a_cut():
    m = GlobalMotion()
    m.update(view(100, 100))
    thermal = np.full((360, 640, 3), 30, np.uint8)
    assert m.update(thermal).cut
    m.update(view(100, 100))
    assert m.update(view(100, 100, 400, 300)).cut          # new resolution


# ---------------------------------------------------------------- target filter
def test_filter_learns_velocity_and_follows_camera_shift():
    f = TargetFilter()
    f.init(0.0, 0.5, 0.5, 0.05, 0.1)
    for i in range(1, 15):
        f.predict(i * 0.08, shift=(-0.01, 0.0))                     # the camera pans right
        f.update(0.5 + 0.02 * i * 0.08 - 0.01 * i, 0.5, 0.05, 0.1)       # own 0.02/s + the pan
    vx, vy = f.trusted_velocity()
    assert vx == pytest.approx(0.02, abs=0.01)                      # the object's own speed only
    f.forget_velocity()
    assert f.trusted_velocity() is None


# ---------------------------------------------------------------- optics
def test_optics_follow_the_camera_and_view():
    assert optics_for("ZT6", "thermal") == ZT6_THERMAL
    assert optics_for("ZT6", "wide") == ZT6_NORMAL
    assert optics_for("ZT6", "split") == ZT6_NORMAL
    assert optics_for("ZR10", None) == CameraOptics()


def test_thermal_switch_is_a_cut_but_both_view_is_not():
    eng = FollowEngine(None, 640, 360)
    assert not eng.set_view(0.0, "ZT6", "wide")
    assert not eng.set_view(1.0, "ZT6", "split")      # normal camera stays the main picture
    assert eng.set_view(2.0, "ZT6", "thermal")
    assert eng.controller.optics == ZT6_THERMAL


# ---------------------------------------------------------------- comms timing
class Api:
    def __init__(self):
        self.calls = []

    def set_follow_cmd(self, pan, tilt, active, track_id, state=None):
        self.calls.append((pan, tilt, active, state))
        return True


def comms_at(clock):
    state, api = SharedState(clock=lambda: clock[0]), Api()
    return state, api, Comms(api, state, 640, 360)


def test_pulse_stops_on_its_own_clock_even_without_new_frames():
    clock = [100.0]
    state, api, c = comms_at(clock)
    state.set_selection(7, 0)
    state.publish_frame([], {}, {}, correction={"pan": 12.0, "tilt": 0.0, "found": True, "ts": 100.0,
                                                "until": 100.2})
    c._push_follow(100.05)
    assert api.calls[-1] == (12.0, 0.0, True, "tracking")
    assert c._follow_changed(100.21)                  # due to stop now, not at the next timer
    c._push_follow(100.21)
    assert api.calls[-1] == (0.0, 0.0, True, "tracking")


def test_stale_correction_is_never_resent():
    clock = [100.0]
    state, api, c = comms_at(clock)
    state.set_selection(7, 0)
    state.publish_frame([], {}, {}, correction={"pan": 12.0, "tilt": 0.0, "found": True, "ts": 100.0})
    c._push_follow(101.0)                             # no frame for 1 s (stream stalled)
    assert api.calls[-1] == (0, 0, True, "holding")
    c._push_follow(110.0)                             # a paused video is not a lost target
    assert state.selection()[0] == 7
    c._push_follow(116.5)                             # but 15 s without video: give up
    assert api.calls[-1] == (0, 0, False, "lost")
    assert state.selection()[0] is None


def test_selection_carries_the_click_box_and_view_comes_from_the_status():
    class TargetApi(Api):
        def get_follow_target(self):
            return {"track_id": 4, "class_id": 0, "box": {"x": 0.1, "y": 0.2, "w": 0.05, "h": 0.1}}

        def get_gimbal_status(self):
            return {"zoom": 2.0, "model": "ZT6", "image_type": "thermal"}
    state = SharedState()
    c = Comms(TargetApi(), state, 640, 360)
    c._poll_target()
    c._poll_gimbal()
    assert state.selection_hint() == {"x": 0.1, "y": 0.2, "w": 0.05, "h": 0.1}
    assert state.view() == ("ZT6", "thermal")


# ---------------------------------------------------------------- pipeline
def test_a_follow_error_resets_follow_so_it_can_recover():
    pipe, state = make_pipeline()
    state.set_selection(7, 0)
    calls = []
    real_step = pipe.follow.step

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("bad state")
        return real_step(*a, **k)
    pipe.follow.step = flaky
    resets = []
    real_reset = pipe.follow.reset
    pipe.follow.reset = lambda: (resets.append(1), real_reset())
    for i in range(4):
        pipe.process(np.zeros((1080, 1920, 3), np.uint8), 100.0 + i * 0.04)
    assert resets == [1]
    assert state.outputs()[2]["found"]                 # following again after the reset


def test_reconnect_and_resolution_change_restart_the_tracker():
    pipe, state = make_pipeline()
    resets = []
    pipe.tracker.reset = lambda: resets.append(1)
    frame = np.zeros((1080, 1920, 3), np.uint8)
    pipe.process(frame, 1.0, generation=0, src_shape=(1080, 1920, 3))
    pipe.process(frame, 1.04, generation=0, src_shape=(1080, 1920, 3))
    assert resets == []
    pipe.process(frame, 1.08, generation=1, src_shape=(1080, 1920, 3))     # reconnected
    pipe.process(frame, 1.12, generation=1, src_shape=(512, 640, 3))       # thermal picture
    assert resets == [1, 1]


def test_low_score_boxes_reach_follow_but_not_the_counts():
    pipe, state = make_pipeline(boxes=[Box(1600, 400, 1800, 700, 0, 7, 0.9),
                                       Box(100, 400, 300, 700, 0, 8, 0.15)])
    state.set_settings(conf=0.25)
    pipe.process(np.zeros((1080, 1920, 3), np.uint8), 1.0)
    pipe.process(np.zeros((1080, 1920, 3), np.uint8), 1.04)
    assert {b.tid for b in pipe.last_boxes} == {7, 8}
    assert [b["id"] for b in state.outputs()[0]] == [7]


# ---------------------------------------------------------------- control API fields
def test_control_api_keeps_the_click_box_state_and_view(tmp_path):
    from fastapi.testclient import TestClient

    from edge.control_api.app import create_app
    from tests.edge.test_control_api import KEY, get, post
    c = TestClient(create_app(KEY, str(tmp_path / "c.db"), mediamtx_api="http://127.0.0.1:1"))
    box = {"x": 0.1, "y": 0.2, "w": 0.05, "h": 0.1}
    post(c, "set_follow_target", {"camera_id": "cam_drone", "track_id": 7, "class_id": 0, "box": box})
    assert get(c, "get_follow_target", camera_id="cam_drone").json()["box"] == box
    post(c, "set_follow_target", {"camera_id": "cam_drone", "track_id": 8, "box": {"x": "<b>", "y": 2}})
    assert "box" not in get(c, "get_follow_target", camera_id="cam_drone").json()     # junk dropped
    post(c, "set_follow_cmd", {"camera_id": "cam_drone", "pan": 0, "tilt": 0, "active": True,
                               "track_id": 8, "state": "searching"})
    assert get(c, "get_follow_status", camera_id="cam_drone").json()["state"] == "searching"
    post(c, "set_follow_cmd", {"camera_id": "cam_drone", "active": True, "track_id": 8, "state": "<x>"})
    assert get(c, "get_follow_status", camera_id="cam_drone").json()["state"] is None
    post(c, "gimbal_set_image_type", {"camera_id": "cam_drone", "image_type": "thermal"})
    assert get(c, "get_gimbal_status", camera_id="cam_drone").json()["image_type"] == "thermal"


# ---------------------------------------------------------------- tracker ids (real ByteTrack)
def test_tracker_ids_stay_unique_after_a_reset():
    sv = pytest.importorskip("supervision")
    from unittest import mock

    from edge.ai_worker.tracking import Tracker

    def dets(boxes):
        return sv.Detections(xyxy=np.array(boxes, dtype=float), confidence=np.full(len(boxes), 0.9),
                             class_id=np.zeros(len(boxes), dtype=int))
    with mock.patch.object(sv.Detections, "from_ultralytics", staticmethod(lambda r: r)):
        t = Tracker()
        for i in range(5):
            first = {b.tid for b in t.update(dets([[100 + i, 100, 150 + i, 200]]), (0,))}
        t.reset()
        for i in range(5):
            after = {b.tid for b in t.update(dets([[700, 100, 750, 200]]), (0,))}
    assert after and not (after & first)
