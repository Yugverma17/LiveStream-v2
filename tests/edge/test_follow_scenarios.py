"""Auto-follow replayed end to end in a simulated world (tests/edge/follow_sim.py).

Each scenario runs the real pipeline + follow + comms against a gimbal with ~0.8 s of video
latency and the MK15's 0.1 s command polling, and checks the things that matter in the field:
it follows the RIGHT object, it doesn't oscillate, and it never turns on its own.

Angles: the simulated camera is a ZR10 at 1x (71.5 x 44.1 deg) unless a test says otherwise.
"""

import math

import pytest

from edge.ai_worker.follow.params import ZT6_NORMAL, ZT6_THERMAL
from tests.edge.fakes import FakeReID
from tests.edge.follow_sim import IdModel, Obj, World

PERSON, CAR, TRUCK, COW = 0, 2, 7, 19


def still(az, el):
    return lambda t: (az, el)


def moving(az0, el0, vaz, vel=0.0, t0=0.0):
    return lambda t: (az0 + vaz * max(0.0, t - t0), el0 + vel * max(0.0, t - t0))


def in_view(w, ident):
    ex, ey = w.target_error(ident)
    return abs(ex) < 0.5 and abs(ey) < 0.5


# ---------------------------------------------------------------- basics
def test_still_target_is_centred_once_and_then_left_alone():
    w = World([Obj("A", PERSON, still(25.0, 12.0))])
    w.run(0.5)
    w.select("A")
    w.run(12)
    ex, ey = w.target_error("A")
    assert abs(ex) < 0.2 and abs(ey) < 0.2
    assert w.reversals(0) == 0 and w.reversals(1) == 0          # no overshoot
    assert not w.moving_between(8, 13)                          # and no runaway afterwards
    assert w.highlighted() == {"A"}


# seeds pick the network jitter; with the old fixed pulse, seeds 2-4 at 30x swung back and
# forth 3-9 times (seed 1 happened to land well)
@pytest.mark.parametrize("zoom,offset,seed", [(10.0, 0.42, 1), (20.0, 0.42, 1), (30.0, 0.42, 2),
                                              (30.0, 0.3, 3), (30.0, 0.3, 4)])
def test_high_zoom_does_not_ping_pong(zoom, offset, seed):
    # at 30x the view is ~2.7 deg wide, and the slowest pulse the gimbal makes (6 deg/s for
    # 0.2 s, plus the command path's overrun) turns ~1.2-1.8 deg: half the picture
    hfov = 2 * math.degrees(math.atan(math.tan(math.radians(71.5 / 2)) / zoom))
    w = World([Obj("A", PERSON, still(offset * hfov, 0.0), size=(0.04 * hfov, 0.1 * hfov))],
              zoom=lambda t: zoom, seed=seed)
    w.run(0.5)
    w.select("A")
    w.run(15)
    assert w.reversals(0) == 0
    assert abs(w.target_error("A")[0]) < 0.42
    assert not w.moving_between(11, 16)


@pytest.mark.parametrize("gain", [0.6, 1.6])
def test_gimbal_faster_or_slower_than_assumed_still_settles(gain):
    w = World([Obj("A", PERSON, still(-28.0, -10.0))], gain=gain)
    w.run(0.5)
    w.select("A")
    w.run(14)
    ex, ey = w.target_error("A")
    assert abs(ex) < 0.25 and abs(ey) < 0.25
    assert w.reversals(0) <= 1 and w.reversals(1) <= 1
    assert not w.moving_between(11, 15)


# ---------------------------------------------------------------- motion
def test_walking_person_stays_in_view():
    w = World([Obj("A", PERSON, moving(5.0, 0.0, 3.0, t0=1.0))])      # 3 deg/s, 1x
    w.run(0.5)
    w.select("A")
    w.run(20)
    assert w.highlighted() == {"A"}
    assert in_view(w, "A")
    assert abs(w.target_error("A")[0]) < 0.35


def test_fast_vehicle_is_kept_in_view_with_lead():
    # a car crossing at ~10 deg/s: more than one plain pulse per loop delay can follow
    w = World([Obj("car", CAR, moving(0.0, 0.0, 10.0, t0=1.0), size=(4.0, 2.0))], slider=30)
    w.run(0.5)
    w.select("car")
    seen = []
    w.run(15, on_frame=lambda w: seen.append(in_view(w, "car")))
    assert w.highlighted() == {"car"}
    assert sum(seen) / len(seen) > 0.9
    assert in_view(w, "car")


def test_lead_is_not_used_without_a_measured_velocity():
    """Flat thermal picture: no camera-motion measurement, so no velocity is trusted and the
    controller stays on the plain, hardware-proven pulse."""
    w = World([Obj("A", PERSON, moving(5.0, 0.0, 2.0, t0=1.0), look=250)], thermal=True,
              optics=ZT6_THERMAL)
    w.state.set_view("ZT6", "thermal")
    w.run(0.5)
    w.select("A")
    w.run(10)
    assert w.pipe.follow.locator.filter.trusted_velocity() is None
    assert w.highlighted() == {"A"}


# ---------------------------------------------------------------- occlusion and re-acquisition
def test_occluded_walker_is_reacquired_not_the_bystander():
    """Walks behind something for 1.5 s and comes out with a new track id. A look-alike
    stands near where it disappeared; the target is re-found where it should be by now."""
    hidden = lambda t: not (6.0 <= t <= 7.5)
    w = World([Obj("A", PERSON, moving(0.0, 0.0, 2.5, t0=1.0), visible=hidden),
               Obj("B", PERSON, still(14.0, 0.0))])
    w.run(0.5)
    w.select("A")
    w.run(14)
    assert "B" not in w.highlighted()
    assert w.log[-1]["highlight"] == "A"


def test_brief_dropout_with_same_id_keeps_the_target():
    w = World([Obj("A", PERSON, still(8.0, 0.0), visible=lambda t: not (3.0 <= t <= 3.3))])
    w.run(0.5)
    w.select("A")
    w.run(6)
    assert w.log[-1]["highlight"] == "A" and w.log[-1]["tid"] is not None


def test_crossing_lookalikes_with_an_id_swap_keep_the_target():
    """Two identical people cross; the tracker swaps their ids at the crossing (what ByteTrack
    does to look-alikes). The target's motion through the crossing decides."""
    ids = IdModel(swaps=[(4.1, "A", "B")])
    w = World([Obj("A", PERSON, moving(-6.0, 0.0, 2.0, t0=1.0)),
               Obj("B", PERSON, moving(6.0, 0.0, -2.0, t0=1.0))], ids=ids)
    w.run(0.5)
    w.select("A")
    w.run(10)
    assert w.log[-1]["highlight"] == "A"
    assert all(e["highlight"] != "B" for e in w.log if e["t"] > 6.0)


def test_lookalikes_equally_close_after_a_dropout_it_waits_rather_than_guesses():
    """A truck drives past; when it has gone there are two identical people, one each side of
    where the target was, both with new ids. Without appearance there is no telling which is
    the target: never jump to the other one."""
    w = World([Obj("A", PERSON, lambda t: (2.0 if t < 3.0 else 3.1, 0.0), visible=lambda t: not (3.0 <= t <= 4.0)),
               Obj("B", PERSON, still(1.0, 0.0), visible=lambda t: t > 4.0)])
    w.run(0.5)
    w.select("A")
    w.run(8)
    assert "B" not in w.highlighted()


def test_appearance_tells_lookalike_positions_apart():
    """Same situation, but they look different and ReID is available: re-acquired correctly."""
    gone = lambda t: not (3.0 <= t <= 4.0)
    w = World([Obj("A", PERSON, still(2.0, 0.0), visible=gone, look=230),
               Obj("B", PERSON, still(5.0, 0.0), visible=gone, look=60)], reid=FakeReID())
    w.run(0.5)
    w.select("A")
    w.run(8)
    assert w.log[-1]["highlight"] == "A"
    assert "B" not in w.highlighted()


def test_target_leaving_and_reentering_the_picture():
    """Runs out of the picture faster than follow can turn, comes back 2 s later."""
    def path(t):
        if t < 3:
            return (5.0, 0.0)
        if t < 4:
            return (5.0 + 45.0 * (t - 3), 0.0)          # dashes out (45 deg/s)
        if t < 6:
            return (50.0, 0.0)
        return (max(10.0, 50.0 - 40.0 * (t - 6)), 0.0)   # and back
    w = World([Obj("A", PERSON, path), Obj("B", PERSON, still(-20.0, 5.0))])
    w.run(0.5)
    w.select("A")
    w.run(12)
    assert "B" not in w.highlighted()


def test_target_gone_for_good_is_released_and_the_camera_stops():
    w = World([Obj("A", PERSON, still(8.0, 0.0), visible=lambda t: t < 3.0)])
    w.run(0.5)
    w.select("A")
    w.run(10)
    assert w.state.selection()[0] is None                       # given up (lost timeout)
    assert w.server_cmd["active"] is False
    assert not w.moving_between(3.5, 10.5)


def test_selection_of_an_id_that_already_changed_is_found_from_the_click():
    """The website click names an id the tracker already replaced: the clicked box's
    position (sent with the click) finds it."""
    w = World([Obj("A", PERSON, still(15.0, 0.0)), Obj("B", PERSON, still(-15.0, 0.0))])
    w.run(0.5)
    tid = w.select("A", with_hint=True)
    w.ids.ids["A"] = 999                                         # the tracker re-numbered it
    w.pipe.follow.history.clear()                                # and the worker never saw the old id
    w.run(4)
    assert w.log[-1]["highlight"] == "A"
    assert tid != 999


def test_class_flicker_car_truck_does_not_lose_the_vehicle():
    flip = lambda t: TRUCK if int(t * 2) % 2 else CAR
    w = World([Obj("v", CAR, moving(4.0, 0.0, 1.5, t0=1.0), size=(4.0, 2.0),
                   visible=lambda t: not (4.0 <= t <= 5.0), cls_at=flip)])
    w.run(0.5)
    w.select("v")
    w.run(9)
    assert w.log[-1]["highlight"] == "v"


def test_other_classes_are_never_taken_for_the_target():
    gone = lambda t: not (3.0 <= t <= 4.0)
    w = World([Obj("A", PERSON, still(3.0, 0.0), visible=gone),
               Obj("cow", COW, still(3.5, 0.5), size=(2.0, 1.5))])
    w.run(0.5)
    w.select("A")
    w.run(8)
    assert "cow" not in w.highlighted()


# ---------------------------------------------------------------- small / far
def test_small_far_target_is_followed_and_gets_a_zoomed_in_detection_pass():
    w = World([Obj("A", PERSON, moving(18.0, 0.0, 1.0, t0=1.0), size=(0.4, 0.9))], min_px=4,
              reid=FakeReID())
    w.run(0.5)
    w.select("A")
    regions = []
    w.run(12, on_frame=lambda w: regions.append(w.pipe.follow.crop_region()))
    assert w.highlighted() == {"A"}
    assert in_view(w, "A")
    assert any(r is not None for r in regions)


def test_small_far_target_reacquired_by_motion_when_too_small_for_appearance():
    """ReID needs >= 12 px crops: a far target comes back from an occlusion with a new id and
    is re-found by position (it is the only candidate where it should be)."""
    hidden = lambda t: not (4.0 <= t <= 5.0)
    w = World([Obj("A", PERSON, moving(5.0, 0.0, 1.0, t0=1.0), size=(0.3, 0.7), visible=hidden),
               Obj("B", PERSON, still(-20.0, 3.0), size=(0.3, 0.7))], min_px=4, reid=FakeReID())
    w.run(0.5)
    w.select("A")
    w.run(10)
    assert w.log[-1]["highlight"] == "A"
    assert "B" not in w.highlighted()


# ---------------------------------------------------------------- thermal / view switches
def test_thermal_night_follow_without_camera_motion_measurement():
    """ZT6 thermal: flat background (no texture for the motion estimate), white-hot person."""
    w = World([Obj("A", PERSON, still(9.0, 5.0), look=250)], thermal=True, optics=ZT6_THERMAL,
              src_shape=(512, 640, 3))
    w.state.set_view("ZT6", "thermal")
    w.run(0.5)
    w.select("A")
    w.run(12)
    ex, ey = w.target_error("A")
    assert abs(ex) < 0.22 and abs(ey) < 0.22
    assert w.reversals(0) <= 1 and w.reversals(1) <= 1
    assert not w.moving_between(9, 13)


def test_view_switch_main_to_thermal_holds_then_reacquires_the_single_candidate():
    w = World([Obj("A", PERSON, still(3.0, 1.0), look=210)], optics=ZT6_NORMAL)
    w.state.set_view("ZT6", "wide")
    w.run(0.5)
    w.select("A")
    w.run(3)
    w.view_changes.append((w.t - w.latency + 0.3, ZT6_THERMAL, True, (512, 640, 3)))
    w.state.set_view("ZT6", "thermal")              # the portal's switch, seen by the worker
    w.run(6)
    assert w.log[-1]["highlight"] == "A"
    assert w.pipe.follow.controller.optics == ZT6_THERMAL


def test_view_switch_with_two_lookalikes_near_the_centre_does_not_guess():
    w = World([Obj("A", PERSON, still(1.0, 0.0)), Obj("B", PERSON, still(-1.5, 0.0))],
              optics=ZT6_NORMAL)
    w.state.set_view("ZT6", "wide")
    w.run(0.5)
    w.select("A")
    w.run(2)
    w.view_changes.append((w.t - w.latency + 0.2, ZT6_THERMAL, True, (512, 640, 3)))
    w.state.set_view("ZT6", "thermal")
    w.run(8)
    assert "B" not in w.highlighted(since=2.5)


def test_picture_cut_without_a_size_change_restarts_the_tracker():
    """Main <-> Both keeps the resolution: the picture itself shows the cut."""
    w = World([Obj("A", PERSON, still(4.0, 0.0))])
    w.run(0.5)
    w.select("A")
    w.run(2)
    before = dict(w.ids.ids)
    w.view_changes.append((w.t - w.latency + 0.1, w.optics, True, w.src_shape))
    w.run(4)
    assert w.ids.ids["A"] != before["A"]            # tracker restarted: new ids
    assert w.log[-1]["highlight"] == "A"


# ---------------------------------------------------------------- zoom
def test_zooming_in_while_following_keeps_the_target_and_does_not_oscillate():
    zoom = lambda t: 1.0 if t < 3 else min(4.0, 1.0 + 3.0 * (t - 3))
    w = World([Obj("A", PERSON, still(6.0, 2.0)), Obj("B", PERSON, still(-6.0, 2.0))], zoom=zoom)
    w.state.set_gimbal(zoom=1.0)
    w.run(0.5)
    w.select("A")

    def zoom_readout(w):                             # the remote reports zoom about once a second
        if int(w.t * 25) % 25 == 0:
            w.state.set_gimbal(zoom=zoom(w.t - 0.5))
    w.run(10, on_frame=zoom_readout)
    assert w.highlighted() == {"A"}
    assert w.reversals(0) <= 1
    assert in_view(w, "A")


# ---------------------------------------------------------------- stream problems
def test_stream_stall_mid_pulse_stops_the_gimbal():
    """The video stops right after a pulse began. Before: comms re-sent the pulse with a fresh
    time stamp for as long as the video was gone, and the gimbal kept turning."""
    w = World([Obj("A", PERSON, still(30.0, 0.0))])
    w.run(0.5)
    w.select("A")
    pause = []
    states = []

    def stall_on_first_pulse(w):
        if not pause and w.state.outputs()[2].get("pan"):        # the frame a pulse starts on
            pause.append((w.t + 0.02, w.t + 4.0))
            w.frames_paused.append(pause[0])

    def watch(w):
        if pause and pause[0][0] + 1.0 <= w.t < pause[0][1]:
            states.append(w.server_cmd.get("state"))
    w.run(3, on_frame=stall_on_first_pulse)
    assert pause
    t0, t1 = pause[0]
    w.run(t1 - w.t + 0.01)
    w.run(0.01, on_frame=watch)
    # the running pulse ends on its own clock; nothing moves for the rest of the stall
    assert not w.moving_between(t0 + 0.45, t1)
    assert w.server_cmd["active"] and w.state.selection()[0] is not None   # paused != lost
    assert w.server_cmd["state"] in ("holding", "tracking", "searching")
    w.run(6)
    assert w.log[-1]["highlight"] == "A"


def test_comms_reports_holding_while_the_video_is_stalled():
    w = World([Obj("A", PERSON, still(5.0, 0.0))])
    w.run(0.5)
    w.select("A")
    w.run(2)
    w.frames_paused.append((w.t, w.t + 3.0))
    w.run(2)
    assert w.server_cmd["state"] == "holding"
    assert w.server_cmd["pan"] == 0 and w.server_cmd["tilt"] == 0 and w.server_cmd["active"]


def test_stream_reconnect_restarts_tracking_and_keeps_the_target():
    w = World([Obj("A", PERSON, moving(0.0, 0.0, 1.5, t0=1.0))])
    w.run(0.5)
    w.select("A")
    w.run(3)
    w.frames_paused.append((w.t, w.t + 2.0))
    w.run(2)
    w.generation += 1                                # the grabber reopened the stream
    w.run(5)
    assert w.log[-1]["highlight"] == "A"
    assert in_view(w, "A")


def test_long_stream_outage_gives_up_and_stops():
    w = World([Obj("A", PERSON, still(5.0, 0.0))])
    w.run(0.5)
    w.select("A")
    w.run(2)
    w.frames_paused.append((w.t, w.t + 30))
    w.run(17)
    assert w.state.selection()[0] is None
    assert w.server_cmd["active"] is False
