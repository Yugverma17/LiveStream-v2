"""Measuring objects without a laser: sizes from the drone's height, the camera's angle and
the picture (measure.py), and the portal's switch, ruler and box sizes (measure_routes.py)."""

import math
import warnings

import pytest

warnings.filterwarnings("ignore", category=DeprecationWarning)
from fastapi.testclient import TestClient  # noqa: E402

from edge.ai_worker.follow import params as follow_params  # noqa: E402
from edge.control_api import measure  # noqa: E402
from edge.control_api.app import create_app  # noqa: E402
from edge.control_api.measure import View, box_size, ground_length, measure_points, upright_height  # noqa: E402

KEY = "test-key"
H = {"X-Api-Key": KEY}
CAM = "cam_drone"


def project(view, forward, right, down):
    """Where a point in the world (metres from the camera) shows in the picture: the other
    way round from measure.py, written separately so the two check each other."""
    t = math.radians(-view.pitch)
    along = forward * math.cos(t) + down * math.sin(t)
    below = -forward * math.sin(t) + down * math.cos(t)
    half = math.tan(math.radians(view.hfov_1x / 2)) / view.zoom
    return (0.5 + (right / along) / (2 * half), 0.5 + (below / along) / (2 * half * view.h / view.w))


# ---------------------------------------------------------------- the sums
def test_the_middle_of_the_picture_at_45_degrees_is_as_far_away_as_the_drone_is_high():
    v = View(height=60, pitch=-45, hfov_1x=71.5)
    assert v.ground(0.5, 0.5) == pytest.approx((60, 0))


def test_straight_down_the_picture_is_as_wide_as_the_field_of_view_says_and_zoom_narrows_it():
    wide = 2 * 60 * math.tan(math.radians(71.5 / 2))
    assert ground_length(View(60, -90, 71.5), (0, 0.5), (1, 0.5)) == pytest.approx(wide)
    assert ground_length(View(60, -90, 71.5, zoom=10), (0, 0.5), (1, 0.5)) == pytest.approx(wide / 10)


@pytest.mark.parametrize("height,pitch,zoom,forward,right", [(50, -30, 1, 80, 10), (100, -60, 4, 55, -6),
                                                             (30, -15, 10, 110, 2)])
def test_a_length_on_the_ground_and_a_height_come_back_as_they_were_put_in(height, pitch, zoom, forward, right):
    v = View(height, pitch, 71.5, zoom)
    a, b = project(v, forward, right, height), project(v, forward + 3.0, right + 4.0, height)
    assert ground_length(v, a, b) == pytest.approx(5.0)                    # a 3-4-5 triangle
    top = project(v, forward, right, height - 1.8)                         # 1.8 m above that spot
    assert upright_height(v, a, top) == pytest.approx(1.8)


def test_a_box_gives_how_wide_and_how_tall_and_how_far():
    v = View(60, -35, 71.5, zoom=3)
    left, right_, top = project(v, 100, -2.25, 60), project(v, 100, 2.25, 60), project(v, 100, 0, 58.5)
    size = box_size(v, {"x": left[0], "y": top[1], "w": right_[0] - left[0], "h": left[1] - top[1]})
    assert size["across"] == pytest.approx(4.5, abs=0.01) and size["tall"] == pytest.approx(1.5, abs=0.01)
    assert size["dist"] == pytest.approx(100, abs=0.1)
    assert 0 < size["across_err"] < 1 and 0 < size["tall_err"] < 1


def test_too_close_to_the_horizon_nothing_is_measured():
    v = View(60, 0, 71.5)
    assert v.ground(0.5, 0.5) is None and v.ground(0.5, 0.1) is None      # level, and above it
    assert ground_length(v, (0.4, 0.5), (0.6, 0.5)) is None
    assert measure_points(v, "ground", (0.4, 0.5), (0.6, 0.5)) is None
    assert v.ground(0.5, 0.95) is not None                                # the bottom looks down enough


def test_the_error_grows_with_distance_and_shrinks_with_zoom():
    def err(pitch, zoom=1):
        v = View(60, pitch, 71.5, zoom)
        half = 0.01 * zoom                                 # the same piece of ground, more pixels
        return measure_points(v, "ground", (0.5 - half, 0.5), (0.5 + half, 0.5))
    near, far = err(-60), err(-10)
    assert far["err"] / far["value"] > near["err"] / near["value"]
    plain, zoomed = err(-45), err(-45, zoom=10)
    assert zoomed["value"] == pytest.approx(plain["value"], abs=0.01) and zoomed["err"] < plain["err"]


def test_the_error_is_the_inputs_being_off_added_up():
    v = View(60, -90, 71.5)
    got = measure_points(v, "ground", (0.25, 0.5), (0.75, 0.5))
    # straight down a length goes with the height and the field of view; the angle hardly counts
    by_height = got["value"] * measure.HEIGHT_ERR_M / 60
    by_fov = got["value"] * (math.tan(math.radians(71.5 * 1.05 / 2)) / math.tan(math.radians(71.5 / 2)) - 1)
    assert got["err"] == pytest.approx(math.hypot(by_height, by_fov), rel=0.05)


def test_a_box_cut_off_by_the_edge_of_the_picture_gets_no_size():
    v = View(60, -45, 71.5)
    assert box_size(v, {"x": 0.3, "y": 0.3, "w": 0.2, "h": 0.2}) is not None
    assert box_size(v, {"x": 0.0, "y": 0.3, "w": 0.2, "h": 0.2}) is None
    assert box_size(v, {"x": 0.3, "y": 0.8, "w": 0.2, "h": 0.2}) is None
    assert box_size(v, {"x": "?", "y": 0.3, "w": 0.2, "h": 0.2}) is None
    assert box_size(v, {"x": 0.3, "y": 0.3, "w": 0.2}) is None


def test_fields_of_view_are_the_ones_the_ai_worker_follows_with():
    assert measure.HFOV_1X[("ZR10", None)] == follow_params.CameraOptics().hfov_1x
    assert measure.HFOV_1X[("ZT6", "wide")] == follow_params.ZT6_NORMAL.hfov_1x
    assert measure.HFOV_1X[("ZT6", "thermal")] == follow_params.ZT6_THERMAL.hfov_1x


# ---------------------------------------------------------------- through the API
@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(KEY, str(tmp_path / "c.db"), mediamtx_api="http://127.0.0.1:1"))


def post(c, path, body=None):
    return c.post(f"/{path}", headers=H, json=dict({"camera_id": CAM}, **(body or {})))


def get(c, path):
    return c.get(f"/{path}", headers=H, params={"camera_id": CAM})


def camera(c, **status):
    post(c, "report_gimbal_status", dict({"yaw": 0, "pitch": -45, "zoom": 1.0, "model": "ZR10"}, **status))


def test_measuring_is_off_until_switched_on_and_says_what_it_still_needs(client):
    assert get(client, "get_measure").json() == {"on": False, "height": None,
                                                 "yaw_flipped": False, "ready": False,
                                                 "reason": "Measuring is off", "using": {},
                                                 "drone_height": None, "drone_position": None}
    post(client, "set_measure", {"on": True})
    assert get(client, "get_measure").json()["reason"].startswith("Waiting for the camera's angle")
    camera(client)
    assert get(client, "get_measure").json()["reason"] == "No height from the drone yet. Or type the camera's height"
    post(client, "set_measure", {"height": 60})
    m = get(client, "get_measure").json()
    assert m["ready"] and m["reason"] is None
    assert m["using"] == {"height": 60.0, "pitch": -45, "zoom": 1.0, "model": "ZR10", "view": None,
                          "lens": {"factor": 1.0, "from": 0}, "height_from": "typed"}
    assert get(client, "get_config").json()["measure"] == {"on": True, "height": 60.0, "yaw_flipped": False}


def test_bad_settings_are_refused(client):
    assert post(client, "set_measure", {"height": 0.05}).status_code == 400
    assert post(client, "set_measure", {"height": 9000}).status_code == 400
    assert post(client, "set_measure", {"height": "high"}).status_code == 400
    assert get(client, "get_measure").json()["height"] is None
    # an older portal still sending a height source: ignored, the drone's data is always used
    assert post(client, "set_measure", {"height_source": "manual"}).status_code == 200
    assert "height_source" not in get(client, "get_measure").json()


def test_the_ruler_measures_on_the_ground_and_a_height(client):
    post(client, "set_measure", {"on": True, "height": 60})
    camera(client)
    r = post(client, "measure_points", {"kind": "ground", "a": {"x": 0.4, "y": 0.5}, "b": {"x": 0.6, "y": 0.5}}).json()
    want = 60 / math.sin(math.radians(45)) * 0.2 * 2 * math.tan(math.radians(71.5 / 2))
    assert r["ok"] and r["value"] == pytest.approx(want, abs=0.01) and 0 < r["err"] < want
    v = View(60, -45, 71.5)
    foot, top = project(v, 60, 0, 60), project(v, 60, 0, 58)
    r = post(client, "measure_points", {"kind": "height", "a": {"x": foot[0], "y": foot[1]},
                                        "b": {"x": top[0], "y": top[1]}}).json()
    assert r["ok"] and r["value"] == pytest.approx(2.0, abs=0.01)


def test_the_ruler_says_why_when_it_cannot_measure(client):
    two = {"a": {"x": 0.4, "y": 0.5}, "b": {"x": 0.6, "y": 0.5}}
    assert post(client, "measure_points", dict(two, kind="ground")).json() == {"ok": False, "reason": "Measuring is off"}
    post(client, "set_measure", {"on": True, "height": 60})
    camera(client, pitch=0)
    assert "below the camera's eye level" in post(client, "measure_points", dict(two, kind="ground")).json()["reason"]
    assert post(client, "measure_points", dict(two, kind="area")).status_code == 400
    assert post(client, "measure_points", {"kind": "ground", "a": {"x": 2, "y": 0}, "b": {"x": 0, "y": 0}}).status_code == 400


def test_detection_boxes_get_sizes_only_while_measuring_is_on(client):
    camera(client)
    post(client, "push_detections", {"boxes": [{"id": 1, "cls": 0, "label": "person", "x": 0.45, "y": 0.3,
                                                "w": 0.1, "h": 0.3},
                                               {"id": 2, "cls": 2, "label": "car", "x": 0.0, "y": 0.3,
                                                "w": 0.1, "h": 0.3}], "w": 1920, "h": 1080})
    assert all("size" not in b for b in get(client, "get_detections").json()["boxes"])
    post(client, "set_measure", {"on": True, "height": 60})
    boxes = get(client, "get_detections").json()["boxes"]
    assert set(boxes[0]["size"]) == {"across", "across_err", "tall", "tall_err", "dist"}
    assert boxes[0]["label"] == "person" and "size" not in boxes[1]        # cut off by the edge
    post(client, "set_measure", {"on": False})
    assert all("size" not in b for b in get(client, "get_detections").json()["boxes"])


def test_the_remote_reads_the_drone_whenever_measuring_is_on_and_never_otherwise(client):
    assert get(client, "get_gimbal_cmd").json()["telemetry"] is False
    post(client, "set_measure", {"on": True, "height": 60})
    assert get(client, "get_gimbal_cmd").json()["telemetry"] is True       # a typed height too: drone data wins
    post(client, "set_measure", {"on": False})
    assert get(client, "get_gimbal_cmd").json()["telemetry"] is False


def test_the_drones_height_is_used_by_itself_when_it_comes_and_the_typed_one_otherwise(client):
    post(client, "set_measure", {"on": True, "height": 20})
    camera(client)
    using = lambda: get(client, "get_measure").json()["using"]
    assert using()["height"] == 20 and using()["height_from"] == "typed"   # no drone data yet
    camera(client, drone={"height": 61.25, "lat": 21.1, "lon": 72.8, "heading": 273.5, "junk": "x"})
    m = get(client, "get_measure").json()
    assert m["ready"] and m["using"]["height"] == 61.25 and m["using"]["height_from"] == "drone"
    assert m["drone_height"] == 61.25
    assert get(client, "get_gimbal_status").json()["drone"] == {"height": 61.25, "lat": 21.1, "lon": 72.8,
                                                                 "heading": 273.5}
    camera(client, drone=None)                                             # the remote lost it
    assert using()["height"] == 20 and using()["height_from"] == "typed"
    camera(client, drone={"height": 1.0})                                 # on the ground: the typed height
    assert using()["height"] == 20


def test_a_drone_on_the_ground_without_a_typed_height_says_so(client):
    post(client, "set_measure", {"on": True})
    camera(client, drone={"height": 1.0})
    assert get(client, "get_measure").json()["reason"] == ("The drone is on the ground (under 2 m): measuring "
                                                          "starts once it flies, or type the camera's height")


def test_old_readings_are_not_measured_with(client):
    post(client, "set_measure", {"on": True})
    camera(client, drone={"height": 61.25})
    live = client.app.state.live
    with live.lock:
        live.gimbal_status[CAM]["drone_ts"] -= 60
    assert get(client, "get_measure").json()["reason"] == "No height from the drone yet. Or type the camera's height"
    assert "drone" not in get(client, "get_gimbal_status").json()
    with live.lock:
        live.gimbal_status[CAM]["ts"] -= 60
    assert get(client, "get_measure").json()["reason"].startswith("Waiting for the camera's angle")


def test_which_camera_and_which_view(client):
    post(client, "set_measure", {"on": True, "height": 60})
    camera(client, model=None)
    assert "Camera model not known" in get(client, "get_measure").json()["reason"]
    camera(client, model="ZT6", zoom=3.0)
    assert get(client, "get_measure").json()["reason"].startswith("ZT6: press Main or Thermal")
    camera(client, model="ZT6", zoom=3.0, view="split")
    assert get(client, "get_measure").json()["reason"] == "Switch to Main or Thermal view to measure"
    camera(client, model="ZT6", zoom=3.0, view="wide")
    assert get(client, "get_measure").json()["using"]["zoom"] == 3.0
    camera(client, model="ZT6", zoom=3.0, view="thermal")                  # thermal doesn't zoom
    assert get(client, "get_measure").json()["using"] == {"height": 60.0, "pitch": -45, "zoom": 1.0,
                                                          "model": "ZT6", "view": "thermal",
                                                          "lens": {"factor": 1.0, "from": 0},
                                                          "height_from": "typed"}
    post(client, "set_config", {"camera_model": "ZR10"})                   # picked in the portal: wins
    assert get(client, "get_measure").json()["using"]["model"] == "ZR10"


def test_the_remotes_reason_for_no_height_is_shown(client):
    post(client, "set_measure", {"on": True})
    why = "nothing arrives on the MK15's data link. On the MK15: SIYI TX app > Datalink > Connection must be UDP"
    camera(client, drone={"problem": why})
    assert get(client, "get_measure").json()["reason"] == "No height from the drone yet: " + why + ". Or type the camera's height"
    assert get(client, "get_gimbal_status").json()["drone"] == {"problem": why}
    camera(client, drone={"problem": "x" * 900})
    assert len(get(client, "get_measure").json()["reason"]) == len("No height from the drone yet: . Or type the camera's height") + 400
    camera(client, drone={"problem": 12})                                  # not words: ignored
    assert get(client, "get_measure").json()["reason"] == "No height from the drone yet. Or type the camera's height"
    camera(client, drone={"height": 61.25, "problem": why})                # a height wins
    assert get(client, "get_measure").json()["ready"]


def test_a_typed_height_may_be_low_for_indoor_tries_and_a_drone_on_the_ground_leaves_it_in_use(client):
    post(client, "set_measure", {"on": True, "height": 0.8})               # a camera on a stand
    camera(client, pitch=-30)
    assert get(client, "get_measure").json()["ready"]
    r = post(client, "measure_points", {"kind": "ground", "a": {"x": 0.45, "y": 0.6}, "b": {"x": 0.55, "y": 0.6}})
    assert r.json()["ok"] and 0 < r.json()["value"] < 1
    camera(client, pitch=-30, drone={"height": 1.5})                       # sitting on the ground
    assert get(client, "get_measure").json()["using"]["height"] == 0.8


def test_a_camera_on_the_floor_measures_with_a_small_error(client):
    """The drone on the ground, its camera 25 cm up (measured with a tape): the +- comes from
    a few cm of height, not the 2 m the drone's own reading may be off by in flight."""
    post(client, "set_measure", {"on": True, "height": 0.25})
    camera(client, pitch=-30)
    v = View(0.25, -30, 71.5)
    a, b = project(v, 1.0, -0.2, 0.25), project(v, 1.0, 0.2, 0.25)      # 40 cm across, 1 m ahead
    r = post(client, "measure_points", {"kind": "ground", "a": {"x": a[0], "y": a[1]}, "b": {"x": b[0], "y": b[1]}}).json()
    assert r["ok"] and r["value"] == pytest.approx(0.4, abs=0.01) and r["err"] < 0.1
    assert get(client, "get_measure").json()["using"]["height"] == 0.25
    camera(client, pitch=-30, drone={"height": 30.0})                      # flying: its own height wins
    flying = post(client, "measure_points", {"kind": "ground", "a": {"x": 0.45, "y": 0.6}, "b": {"x": 0.55, "y": 0.6}}).json()
    assert flying["err"] / flying["value"] > 0.05                           # the drone's reading: +-2 m


def test_typed_height_error_is_a_few_percent_and_at_least_5_cm():
    assert measure.typed_height_err(0.25) == pytest.approx(0.02)
    assert measure.typed_height_err(40) == pytest.approx(2.0)


def test_a_floor_point_too_far_for_a_low_camera_says_how_far_it_can_reach(client):
    """The drone on the floor, camera 25 cm up: a stand 6 m away is seen only ~2 deg below eye
    level, too flat to measure; the answer says so (not "tap the ground first")."""
    post(client, "set_measure", {"on": True, "height": 0.25})
    camera(client, pitch=0)
    v = View(0.25, 0, 71.5)
    foot, top = project(v, 6.0, 0, 0.25), project(v, 6.0, 0, -0.9)
    r = post(client, "measure_points", {"kind": "height", "a": {"x": foot[0], "y": foot[1]},
                                        "b": {"x": top[0], "y": top[1]}}).json()
    assert not r["ok"] and "too far for a camera 0.25 m up" in r["reason"] and "within about 3.6 m" in r["reason"]
    foot, top = project(v, 2.0, 0, 0.25), project(v, 2.0, 0, -0.4)         # 2 m away, 65 cm tall: fine
    r = post(client, "measure_points", {"kind": "height", "a": {"x": foot[0], "y": foot[1]},
                                        "b": {"x": top[0], "y": top[1]}}).json()
    assert r["ok"] and r["value"] == pytest.approx(0.65, abs=0.01)
    r = post(client, "measure_points", {"kind": "height", "a": {"x": top[0], "y": top[1]},
                                        "b": {"x": foot[0], "y": foot[1]}}).json()   # the other way round
    assert not r["ok"] and "tap the ground first" in r["reason"]


def test_a_floor_point_just_inside_the_limit_also_says_too_far(client):
    """4 m away from 25 cm up is 3.6 deg down: measurable as such, but with the camera's
    angle 1 deg off it isn't, so no size; the answer must be "too far", not "tap the ground"."""
    post(client, "set_measure", {"on": True, "height": 0.25})
    camera(client, pitch=0)
    v = View(0.25, 0, 71.5)
    a, b = project(v, 4.0, -0.3, 0.25), project(v, 4.0, 0.3, 0.25)
    for kind, second in (("ground", b), ("height", project(v, 4.0, 0, -0.3))):
        r = post(client, "measure_points", {"kind": kind, "a": {"x": a[0], "y": a[1]},
                                            "b": {"x": second[0], "y": second[1]}}).json()
        assert not r["ok"] and "too far for a camera 0.25 m up" in r["reason"], (kind, r)
    near = project(v, 2.0, -0.3, 0.25), project(v, 2.0, 0.3, 0.25)       # 2 m: fine
    r = post(client, "measure_points", {"kind": "ground", "a": {"x": near[0][0], "y": near[0][1]},
                                        "b": {"x": near[1][0], "y": near[1][1]}}).json()
    assert r["ok"] and r["value"] == pytest.approx(0.6, abs=0.01)


def test_reach_is_about_14_times_the_camera_height():
    assert measure.floor_reach(View(0.25, 0, 71.5)) == pytest.approx(3.58, abs=0.01)
    assert measure.floor_reach(View(30, -45, 71.5)) == pytest.approx(429, abs=1)


# ---------------------------------------------------------------- lens calibration
def tap(p):
    return {"x": p[0], "y": p[1]}


def real_world(client, k_true=1.04, height=1.0, pitch=-20, zoom=1.0, model="ZR10", view=None):
    """The camera's real field of view is k_true times SIYI's figure: what it really shows."""
    post(client, "set_measure", {"on": True, "height": height})
    camera(client, pitch=pitch, zoom=zoom, model=model, **({"view": view} if view else {}))
    base = measure.HFOV_1X[(model, view)]
    return View(height, pitch, base * k_true, zoom)


def test_one_known_length_calibrates_the_lens_and_later_measurements_come_out_right(client):
    real = real_world(client)
    a, b = project(real, 3.0, -0.5, 1.0), project(real, 3.0, 0.5, 1.0)    # 1 m across, 3 m ahead
    before = post(client, "measure_points", {"kind": "ground", "a": tap(a), "b": tap(b)}).json()
    assert before["value"] != pytest.approx(1.0, abs=0.02)                 # off with SIYI's figure
    r = post(client, "measure_calibrate", {"kind": "ground", "a": tap(a), "b": tap(b), "true_length": 1.0}).json()
    assert r["ok"] and r["this"] == pytest.approx(1.04, abs=0.002) and r["from"] == 1
    c, d = project(real, 2.0, 0.2, 1.0), project(real, 2.6, 0.2, 1.0)    # something else: 0.6 m deep
    after = post(client, "measure_points", {"kind": "ground", "a": tap(c), "b": tap(d)}).json()
    assert after["value"] == pytest.approx(0.6, abs=0.01)
    assert get(client, "get_measure").json()["using"]["lens"] == {"factor": pytest.approx(1.04, abs=0.002), "from": 1}


def test_a_height_measurement_calibrates_too_and_the_middle_of_several_is_used(client):
    real = real_world(client, k_true=0.95, pitch=-12)                     # tops in the picture
    for dist, tall, true_k in ((2.0, 0.8, None), (3.0, 0.9, None), (2.5, 0.5, None)):
        foot, top = project(real, dist, 0.1, 1.0), project(real, dist, 0.1, 1.0 - tall)
        r = post(client, "measure_calibrate", {"kind": "height", "a": tap(foot), "b": tap(top),
                                               "true_length": tall}).json()
        assert r["ok"] and r["this"] == pytest.approx(0.95, abs=0.003)
    assert r["from"] == 3
    foot, top = project(real, 2.2, -0.3, 1.0), project(real, 2.2, -0.3, 0.3)
    assert post(client, "measure_points", {"kind": "height", "a": tap(foot), "b": tap(top)}).json()["value"] ==         pytest.approx(0.7, abs=0.01)


def test_a_measurement_that_cannot_match_is_refused_and_nothing_is_kept(client):
    real = real_world(client)
    a, b = project(real, 3.0, -0.5, 1.0), project(real, 3.0, 0.5, 1.0)
    r = post(client, "measure_calibrate", {"kind": "ground", "a": tap(a), "b": tap(b), "true_length": 3.0}).json()
    assert not r["ok"] and "can't be matched" in r["reason"]              # 3x off: not the lens
    assert get(client, "get_measure").json()["using"]["lens"]["from"] == 0
    assert post(client, "measure_calibrate", {"kind": "ground", "a": tap(a), "b": tap(b)}).status_code == 400


def test_calibration_is_per_camera_and_view_and_reset_forgets_it(client):
    real = real_world(client, model="ZT6", view="wide", zoom=1.8)
    a, b = project(real, 3.0, -0.5, 1.0), project(real, 3.0, 0.5, 1.0)
    assert post(client, "measure_calibrate", {"kind": "ground", "a": tap(a), "b": tap(b), "true_length": 1.0}).json()["ok"]
    camera(client, pitch=-20, zoom=1.0, model="ZT6", view="wide")         # digital zoom: same factor
    assert get(client, "get_measure").json()["using"]["lens"]["from"] == 1
    camera(client, pitch=-20, zoom=1.0, model="ZT6", view="thermal")      # another picture: its own
    assert get(client, "get_measure").json()["using"]["lens"]["from"] == 0
    post(client, "measure_calibrate", {"reset": True})
    camera(client, pitch=-20, zoom=1.0, model="ZT6", view="wide")
    assert get(client, "get_measure").json()["using"]["lens"] == {"factor": 1.0, "from": 0}


def test_zr10_optical_zoom_uses_calibrations_made_at_about_the_same_zoom(client):
    real = real_world(client, k_true=1.03, zoom=1.0)
    a, b = project(real, 3.0, -0.5, 1.0), project(real, 3.0, 0.5, 1.0)
    post(client, "measure_calibrate", {"kind": "ground", "a": tap(a), "b": tap(b), "true_length": 1.0})
    real10 = real_world(client, k_true=0.97, zoom=10.0)
    a, b = project(real10, 2.75, -0.05, 1.0), project(real10, 2.75, 0.05, 1.0)   # in the narrow 10x picture
    r = post(client, "measure_calibrate", {"kind": "ground", "a": tap(a), "b": tap(b), "true_length": 0.1}).json()
    assert r["factor"] == pytest.approx(0.97, abs=0.003) and r["from"] == 1   # only the 10x one
    camera(client, pitch=-20, zoom=1.0)
    assert get(client, "get_measure").json()["using"]["lens"]["factor"] == pytest.approx(1.03, abs=0.003)


def test_calibrated_lens_gives_a_smaller_plus_minus(client):
    real = real_world(client, k_true=1.0)
    a, b = project(real, 3.0, -0.5, 1.0), project(real, 3.0, 0.5, 1.0)
    plain = post(client, "measure_points", {"kind": "ground", "a": tap(a), "b": tap(b)}).json()["err"]
    for _ in range(2):
        post(client, "measure_calibrate", {"kind": "ground", "a": tap(a), "b": tap(b), "true_length": 1.0})
    assert post(client, "measure_points", {"kind": "ground", "a": tap(a), "b": tap(b)}).json()["err"] < plain


# ---------------------------------------------------------------- where a point is from the drone
def test_a_ground_point_is_as_far_along_the_ground_below_and_in_a_straight_line_as_put_in():
    v = View(50, -30, 71.5, zoom=2)
    p = project(v, 80, 6, 50)
    got = measure.locate(v, p)
    assert got["horizontal"] == pytest.approx(math.hypot(80, 6), abs=0.01)
    assert got["vertical"] == 50 and got["vertical_err"] == measure.HEIGHT_ERR_M
    assert got["straight"] == pytest.approx(math.hypot(80, 6, 50), abs=0.01)
    assert 0 < got["horizontal_err"] < 10 and "lat" not in got             # no drone position given


@pytest.mark.parametrize("heading,yaw,flipped,want", [(0, 0, False, 0), (90, 0, False, 90), (90, 90, False, 0),
                                                      (90, -30, False, 120), (90, 90, True, 180),
                                                      (350, -20, False, 10)])
def test_the_camera_faces_the_drones_heading_turned_by_the_gimbal_left_is_plus(heading, yaw, flipped, want):
    assert measure.camera_bearing(heading, yaw, flipped) == pytest.approx(want)


def test_a_point_right_of_the_picture_middle_lies_clockwise_of_where_the_camera_faces():
    v = View(60, -45, 71.5)
    drone = {"lat": 21.17, "lon": 72.83, "heading": 0}
    middle, right = measure.locate(v, (0.5, 0.5), drone, yaw=0), measure.locate(v, (0.7, 0.5), drone, yaw=0)
    assert middle["bearing"] == 0 and 0 < right["bearing"] < 45


def test_lat_long_is_the_drones_moved_along_the_ground_towards_the_point():
    v = View(60, -45, 71.5)                                    # the picture's middle is 60 m ahead
    east = measure.locate(v, (0.5, 0.5), {"lat": 21.17, "lon": 72.83, "heading": 90}, yaw=0)
    north = measure.locate(v, (0.5, 0.5), {"lat": 21.17, "lon": 72.83, "heading": 90}, yaw=90)
    m_per_deg_lat = math.radians(1) * measure.EARTH_R_M
    assert east["lat"] == pytest.approx(21.17, abs=1e-7)
    assert (east["lon"] - 72.83) * m_per_deg_lat * math.cos(math.radians(21.17)) == pytest.approx(60, abs=0.05)
    assert (north["lat"] - 21.17) * m_per_deg_lat == pytest.approx(60, abs=0.05) and north["lon"] == 72.83
    # off by: the GPS, the distance and the direction (compass + gimbal) at 60 m, added up
    assert measure.GPS_ERR_M < east["pos_err"] < 10


def test_offset_position_round_the_compass():
    for bearing, dlat, dlon in ((0, 1, 0), (90, 0, 1), (180, -1, 0), (270, 0, -1)):
        lat, lon = (round(v, 9) for v in measure.offset_position(0.0, 0.0, bearing, 1000))
        assert (lat > 0) - (lat < 0) == dlat and (lon > 0) - (lon < 0) == dlon
    assert measure.compass(0) == "N" and measure.compass(47) == "NE" and measure.compass(350) == "N"
    assert measure.compass(200) == "S" and measure.compass(260) == "W"


def test_locate_with_a_typed_height_gives_distances_and_says_how_to_get_lat_long(client):
    post(client, "set_measure", {"on": True, "height": 60})
    camera(client)
    r = post(client, "measure_locate", {"point": {"x": 0.5, "y": 0.5}}).json()
    assert r["ok"] and r["horizontal"] == pytest.approx(60, abs=0.01) and r["vertical"] == 60
    assert r["straight"] == pytest.approx(60 * math.sqrt(2), abs=0.01)
    assert "lat" not in r and "drone's own data" in r["no_position"] and r["drone"] is None


def test_locate_with_the_drones_gps_gives_its_lat_long_and_says_why_not_when_it_cant(client):
    post(client, "set_measure", {"on": True})
    camera(client, yaw=90, drone={"height": 60, "lat": 21.17, "lon": 72.83, "heading": 90})
    m = get(client, "get_measure").json()
    assert m["drone_position"] == {"lat": 21.17, "lon": 72.83, "heading": 90}
    r = post(client, "measure_locate", {"point": {"x": 0.5, "y": 0.5}}).json()
    assert r["ok"] and r["bearing"] == 0 and r["compass"] == "N"            # nose east, camera turned left
    assert r["lat"] > 21.17 and r["lon"] == pytest.approx(72.83)
    assert r["drone"] == {"lat": 21.17, "lon": 72.83, "heading": 90}
    post(client, "set_measure", {"yaw_flipped": True})                     # this camera counts yaw the other way
    assert post(client, "measure_locate", {"point": {"x": 0.5, "y": 0.5}}).json()["bearing"] == 180
    camera(client, yaw=0, drone={"height": 60, "lat": 21.17, "lon": 72.83})
    r = post(client, "measure_locate", {"point": {"x": 0.5, "y": 0.5}}).json()
    assert r["ok"] and "lat" not in r and "no compass heading" in r["no_position"]
    camera(client, drone={"height": 60, "lat": 0, "lon": 0, "heading": 5})  # no GPS fix yet
    assert get(client, "get_measure").json()["drone_position"] is None
    assert "No GPS position" in post(client, "measure_locate", {"point": {"x": 0.5, "y": 0.5}}).json()["no_position"]


def test_locate_says_why_when_the_point_is_not_on_the_ground_in_reach(client):
    assert post(client, "measure_locate", {"point": {"x": 0.5, "y": 0.5}}).json() == {"ok": False,
                                                                                    "reason": "Measuring is off"}
    post(client, "set_measure", {"on": True, "height": 60})
    camera(client, pitch=0)
    assert "eye level" in post(client, "measure_locate", {"point": {"x": 0.5, "y": 0.3}}).json()["reason"]
    assert post(client, "measure_locate", {"point": {"x": 1.5, "y": 0.3}}).status_code == 400
    assert post(client, "measure_locate", {}).status_code == 400


def test_the_height_ruler_also_says_how_far_below_the_drone_the_top_is(client):
    post(client, "set_measure", {"on": True, "height": 60})
    camera(client)
    v = View(60, -45, 71.5)
    foot, top = project(v, 60, 0, 60), project(v, 60, 0, 58)
    r = post(client, "measure_points", {"kind": "height", "a": {"x": foot[0], "y": foot[1]},
                                        "b": {"x": top[0], "y": top[1]}}).json()
    assert r["top_below"] == pytest.approx(58, abs=0.01) and r["horizontal"] == pytest.approx(60, abs=0.01)
