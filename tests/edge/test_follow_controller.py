"""The pulse-and-confirm controller, frame by frame, against the original's numbers."""

from dataclasses import replace

import pytest

from edge.ai_worker.follow.controller import PulseController
from edge.ai_worker.follow.params import CameraOptics, FollowParams

P = FollowParams()


def make(params=P):
    return PulseController(params, CameraOptics())


def test_inside_deadzone_does_nothing():
    c = make()
    assert c.step(100.0, 0.6, 0.45, zoom=1, slider=12) == (0.0, 0.0)
    assert not c.awaiting_confirm


def test_target_right_of_centre_fires_one_fixed_pulse():
    c = make()
    pan, tilt = c.step(100.0, 0.729, 0.5, zoom=1, slider=12)
    assert (pan, tilt) == (12.0, 0.0)
    assert c.awaiting_confirm
    assert c.pulse_until == pytest.approx(100.2)
    # mid-pulse: same speed continues
    assert c.step(100.1, 0.729, 0.5, zoom=1, slider=12) == (12.0, 0.0)


def test_target_left_pans_left_and_below_tilts_down():
    c = make()
    pan, tilt = c.step(100.0, 0.2, 0.8, zoom=1, slider=12)
    assert pan == -12.0
    assert tilt == -12.0          # below centre -> negative tilt (camera tilts down)


def test_speed_is_divided_by_zoom_with_a_floor_of_6():
    assert make().step(0, 0.9, 0.5, zoom=4, slider=12)[0] == 6.0      # 12/4 = 3 -> floor 6
    assert make().step(0, 0.9, 0.5, zoom=1, slider=40)[0] == 40.0
    assert make().step(0, 0.9, 0.5, zoom=2, slider=40)[0] == 20.0


def test_holds_still_until_the_video_proves_the_pulse_landed():
    c = make()
    c.step(100.0, 0.729, 0.5, zoom=1, slider=12)
    # after the pulse, before settle (100.35): hold, even if the box moved
    assert c.step(100.25, 0.70, 0.5, zoom=1, slider=12) == (0.0, 0.0)
    assert c.awaiting_confirm
    # after settle, box moved by 0.029 > 0.02 -> confirmed
    assert c.step(100.5, 0.70, 0.5, zoom=1, slider=12) == (0.0, 0.0)
    assert not c.awaiting_confirm
    # measured delay 0.3 s (pulse ended at 100.2) -> EMA 0.75*0.8 + 0.25*0.3
    assert c.loop_delay == pytest.approx(0.675)
    # next frame: still off-centre -> a new pulse
    assert c.step(100.55, 0.70, 0.5, zoom=1, slider=12) == (12.0, 0.0)


def test_no_movement_waits_for_the_4s_timeout():
    c = make()
    c.step(100.0, 0.729, 0.5, zoom=1, slider=12)
    for t in (100.5, 101.0, 104.1):
        assert c.step(t, 0.729, 0.5, zoom=1, slider=12) == (0.0, 0.0)
        assert c.awaiting_confirm
    c.step(104.25, 0.729, 0.5, zoom=1, slider=12)     # deadline = 100 + 0.2 + 4.0
    assert not c.awaiting_confirm


def test_implausible_delays_are_not_learned():
    c = make()
    c.step(100.0, 0.729, 0.5, zoom=1, slider=12)
    c.step(103.5, 0.70, 0.5, zoom=1, slider=12)       # 3.3 s > max 2.5
    assert c.loop_delay == pytest.approx(0.8)


def test_reacquired_anchor_is_not_mistaken_for_the_camera_move():
    c = make()
    c.step(100.0, 0.729, 0.5, zoom=1, slider=12)
    # the anchor jumped to a different box far away: re-baseline, keep waiting
    c.step(100.5, 0.40, 0.5, zoom=1, slider=12, reacquired_now=True)
    assert c.awaiting_confirm
    assert c.confirm_ref == (0.40, 0.5)


def test_reset_forgets_the_target_but_keeps_the_learned_delay():
    c = make()
    c.step(100.0, 0.729, 0.5, zoom=1, slider=12)
    c.step(100.5, 0.70, 0.5, zoom=1, slider=12)
    learned = c.loop_delay
    c.reset()
    assert not c.awaiting_confirm and c.pulse_until == 0.0 and c.ang_x is None
    assert c.loop_delay == learned


def test_predictive_path_sizes_the_pulse_to_the_angle():
    c = make(replace(P, use_predictive=True))
    pan, tilt = c.step(100.0, 0.729, 0.5, zoom=1, slider=22)
    # angle ~18.25 deg x gain 0.445 = ~8.1 deg over clamp(8.1/45) = 0.18 s -> ~45 deg/s
    assert pan == pytest.approx(45.1, abs=0.5)
    assert tilt == 0.0
    assert c.pulse_until - 100.0 == pytest.approx(0.18, abs=0.01)


def test_predictive_is_off_by_default():
    assert FollowParams().use_predictive is False
