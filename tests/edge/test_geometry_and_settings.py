import math

import pytest

from edge.ai_worker import settings
from edge.ai_worker.follow.geometry import err_to_angle, fov_at_zoom, slider_to_gain
from edge.ai_worker.follow.params import FollowParams


def test_fov_at_1x_is_the_spec_value():
    assert fov_at_zoom(71.5, 1) == pytest.approx(71.5)


def test_zoom_below_1_is_treated_as_1():
    assert fov_at_zoom(71.5, 0.3) == pytest.approx(71.5)


@pytest.mark.parametrize("zoom,expected", [(2, 39.6), (5, 16.4), (10, 8.24)])
def test_fov_narrows_with_zoom(zoom, expected):
    assert fov_at_zoom(71.5, zoom) == pytest.approx(expected, abs=0.05)


def test_frame_edge_is_half_the_fov():
    for fov in (71.5, 39.6, 8.2):
        assert err_to_angle(0.5, fov) == pytest.approx(fov / 2)


def test_legacy_deadzone_is_about_14_5_degrees_at_1x():
    # the figure quoted in the original code comments
    assert err_to_angle(0.18, 71.5) == pytest.approx(14.5, abs=0.05)


def test_same_offset_is_a_much_smaller_angle_when_zoomed():
    a1 = err_to_angle(0.229, fov_at_zoom(71.5, 1))
    a5 = err_to_angle(0.229, fov_at_zoom(71.5, 5))
    assert a1 == pytest.approx(18.3, abs=0.1)
    assert a5 == pytest.approx(3.8, abs=0.1)


def test_slider_maps_onto_the_stable_gain_band():
    p = FollowParams()
    assert slider_to_gain(4, p) == pytest.approx(0.34)
    assert slider_to_gain(40, p) == pytest.approx(0.55)
    assert slider_to_gain(22, p) == pytest.approx(0.445)
    assert slider_to_gain(100, p) == pytest.approx(0.55)   # clamped
    assert slider_to_gain(0, p) == pytest.approx(0.34)


def test_settings_need_an_api_key():
    with pytest.raises(SystemExit):
        settings.load([], env={})


def test_settings_default_to_localhost_and_derive_names():
    s = settings.load(["--stream", "drone2"], env={"AGROCAST_API_KEY": "k"})
    assert s.camera_id == "cam_drone2"
    assert s.camera_name == "ZR10 (drone2)"
    assert s.rtsp_input == "rtsp://127.0.0.1:8554/drone2"
    assert s.rtmp_output == "rtmp://127.0.0.1:1935/drone2_ai"
    assert s.api_base == "http://127.0.0.1:5000"


def test_first_drone_keeps_the_original_names():
    s = settings.load([], env={"AGROCAST_API_KEY": "k"})
    assert (s.stream, s.camera_id, s.camera_name) == ("drone", "cam_drone", "ZR10 Main")
