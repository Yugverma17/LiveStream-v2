from rc.gimbal_agent.bridge import POLL_INTERVAL, Bridge

from .fakes import FakeApi, FakeGimbal, FakeLink

NOW = 1000.0


def cmd(**kw):
    base = {"pan": 0, "tilt": 0, "zoom": 0, "ts": NOW}
    base.update(kw)
    return base


def make(*cmds, attitude=None, zoom=None, api=True):
    g = FakeGimbal(attitude=attitude, zoom=zoom)
    a = FakeApi(cmds) if api else None
    return Bridge(g, FakeLink(a)), g, a


def speeds(g):
    return [c[1:] for c in g.named("send_speed")]


def test_manual_beats_follow():
    b, g, _ = make(cmd(pan=20, tilt=-5, follow={"active": True, "ts": NOW, "pan": 40, "tilt": 40}))
    b.step(NOW)
    assert speeds(g) == [(20, -5)]


def test_fresh_follow_drives_when_no_manual_input():
    b, g, _ = make(cmd(follow={"active": True, "ts": NOW - 0.5, "pan": 12, "tilt": 3}))
    b.step(NOW)
    assert speeds(g) == [(12, 3)]


def test_stale_or_inactive_follow_is_ignored():
    b, g, _ = make(cmd(follow={"active": True, "ts": NOW - 1.5, "pan": 12, "tilt": 3}),
                   cmd(follow={"active": False, "ts": NOW, "pan": 12, "tilt": 3}),
                   cmd(follow={"active": True, "pan": 12, "tilt": 3}))          # no ts
    for _ in range(3):
        b.step(NOW)
    assert speeds(g) == [(0, 0)] * 3


def test_stale_manual_command_is_zeroed():
    b, g, _ = make(cmd(pan=30, ts=NOW - 2))
    b.step(NOW)
    assert speeds(g) == [(0, 0)]


def test_zoom_is_only_sent_when_it_changes():
    b, g, _ = make(cmd(zoom=1), cmd(zoom=1), cmd(zoom=1), cmd(zoom=0), cmd(zoom=0))
    for _ in range(5):
        b.step(NOW)
    assert g.named("send_zoom") == [("send_zoom", 1), ("send_zoom", 0)]


def test_unreachable_api_stops_a_moving_gimbal_once():
    b, g, a = make(cmd(pan=20))
    b.step(NOW)                 # moving
    b.step(NOW + 0.1)           # API gone (queue empty -> None)
    b.step(NOW + 0.2)
    assert len(g.named("stop")) == 1
    assert b.link.reports == [True, False, False]


def test_still_gimbal_is_not_spammed_with_stops():
    b, g, _ = make(cmd())
    b.step(NOW)
    b.step(NOW + 0.1)
    assert g.named("stop") == []


def test_no_server_known_means_no_motion_at_all():
    b, g, _ = make(api=False)
    b.step(NOW)
    assert g.calls == []


def test_one_shots_are_forwarded():
    b, g, _ = make(cmd(center=True, focus={"touch_x": 10, "touch_y": 20}, zoom_target=4.5,
                       attitude_target={"yaw": 30, "pitch": -10}))
    b.step(NOW)
    assert g.named("send_center") == [("send_center",)]
    assert g.named("send_focus") == [("send_focus", 10, 20)]
    assert g.named("send_absolute_zoom") == [("send_absolute_zoom", 4.5)]
    assert g.named("send_set_attitude") == [("send_set_attitude", 30, -10)]


def test_preset_saves_the_real_angle_not_the_commanded_one():
    b, g, a = make(cmd(save_preset_request={"preset_id": "p1", "name": "Gate"}),
                   attitude={"yaw": 12.5, "pitch": -3.0, "roll": 0})
    b.step(NOW)
    assert a.presets == [("p1", "Gate", 12.5, -3.0)]


def test_preset_not_saved_when_gimbal_does_not_answer():
    b, g, a = make(cmd(save_preset_request={"preset_id": "p1"}), attitude=None)
    b.step(NOW)
    assert a.presets == []


def test_readout_runs_at_most_once_a_second():
    b, g, a = make(*[cmd()] * 12, attitude={"yaw": 1.0, "pitch": 2.0, "roll": 0}, zoom=3.0)
    for i in range(12):
        b.step(NOW + i * POLL_INTERVAL)
    assert a.status == [{"yaw": 1.0, "pitch": 2.0, "zoom": 3.0}] * 2


def test_run_survives_a_failing_cycle_and_always_stops_at_the_end():
    b, g, a = make(cmd(pan=20), RuntimeError("bad json"), cmd())
    ticks = iter(range(3))
    clock = iter(NOW + i * 0.1 for i in range(100))
    b.run(should_stop=lambda: next(ticks, None) is None, clock=lambda: next(clock), sleep=lambda s: None)
    stops = g.named("stop")
    assert len(stops) == 2          # failsafe after the failed cycle, then the final stop
    assert g.calls[-1] == ("stop",)


# ---------------------------------------------------------------- the MK15's own clock doesn't matter
def test_commands_judged_on_the_servers_clock_not_the_remotes():
    # MK15 clock an hour ahead (Drone 1's new remote): fresh commands must still move the gimbal
    b, g, _ = make(cmd(pan=30, tilt=-10, zoom=1, ts=NOW, now=NOW + 0.2),
                   cmd(follow={"active": True, "ts": NOW + 0.1, "pan": 12, "tilt": 3}, now=NOW + 0.3))
    b.step(NOW + 3600)
    b.step(NOW + 3600.1)
    assert speeds(g) == [(30, -10), (12, 3)]
    assert g.named("send_zoom") == [("send_zoom", 1), ("send_zoom", 0)]       # zoom in, then stop


def test_stale_on_the_servers_clock_is_still_stopped_even_if_the_remote_clock_lags():
    b, g, _ = make(cmd(pan=30, ts=NOW, now=NOW + 2),
                   cmd(follow={"active": True, "ts": NOW, "pan": 12, "tilt": 3}, now=NOW + 2))
    b.step(NOW - 3600)                                   # MK15 clock an hour behind
    b.step(NOW - 3600)
    assert speeds(g) == [(0, 0), (0, 0)]


def test_older_servers_without_now_use_the_remotes_clock_as_before():
    b, g, _ = make(cmd(pan=30, ts=NOW - 2))
    b.step(NOW)
    assert speeds(g) == [(0, 0)]


# ---------------------------------------------------------------- thermal requests and readout
def test_measure_request_is_answered_with_its_request_id():
    g = FakeGimbal(temp=36.5)
    a = FakeApi([cmd(measure_temp={"x": 0.25, "y": 0.75, "request_id": 7}, image_type="thermal")])
    Bridge(g, FakeLink(a)).step(NOW)
    assert ("measure_point", 0.25, 0.75) in g.calls and ("set_image_type", "thermal") in g.calls
    assert a.temps == [{"temp": 36.5, "x": 1, "y": 2, "ok": True, "nx": 0.25, "ny": 0.75, "request_id": 7}]


def test_no_reading_is_reported_too():
    g = FakeGimbal(temp=None)
    a = FakeApi([cmd(measure_temp={"x": 0.5, "y": 0.5, "request_id": 9})])
    Bridge(g, FakeLink(a)).step(NOW)
    assert a.temps[0]["ok"] is False and a.temps[0]["request_id"] == 9


def test_readout_reports_model_and_thermal_scene_every_second_readout():
    g = FakeGimbal(attitude={"yaw": 1.0, "pitch": 2.0, "roll": 0}, zoom=2.0, model=("ZT6", 6.0, True),
                   scene={"max": 52.3, "min": 18.1})
    a = FakeApi([cmd(), cmd(), cmd()])
    b = Bridge(g, FakeLink(a))
    b.step(NOW)
    b.step(NOW + 1.0)
    assert a.status[0] == {"yaw": 1.0, "pitch": 2.0, "zoom": 2.0, "model": "ZT6", "zoom_max": 6.0, "thermal": True,
                           "detected_model": None, "view": None}
    assert a.status[1]["scene_max"] == 52.3 and a.status[1]["scene_min"] == 18.1
    zr10 = FakeGimbal(attitude={"yaw": 0, "pitch": 0, "roll": 0}, zoom=1.0, model=("ZR10", 30.0, False))
    a2 = FakeApi([cmd(), cmd()])
    b2 = Bridge(zr10, FakeLink(a2))
    b2.step(NOW)
    b2.step(NOW + 1.0)
    assert not zr10.named("query_scene_temps") and a2.status[0]["model"] == "ZR10"   # no thermal queries


def test_the_portals_camera_choice_reaches_the_gimbal():
    class Chooser(FakeGimbal):
        def choose_model(self, name):
            self.calls.append(("choose_model", name))
    g = Chooser()
    Bridge(g, FakeLink(FakeApi([cmd(camera_model="ZT6")]))).step(NOW)
    assert ("choose_model", "ZT6") in g.calls


def test_main_view_shows_no_temperatures():
    """ZT6 in Main (the normal camera): no hottest/coldest, no tap reading; Thermal and Both do."""
    from rc.gimbal_agent.link import CLEAR
    g = FakeGimbal(attitude={"yaw": 0, "pitch": 0, "roll": 0}, zoom=1.0, model=("ZT6", 6.0, True),
                   scene={"max": 52.3, "min": 18.1}, temp=36.5)
    g.view = "wide"
    a = FakeApi([cmd(), cmd(), cmd(measure_temp={"x": 0.5, "y": 0.5, "request_id": 3})])
    b = Bridge(g, FakeLink(a))
    b.step(NOW)
    b.step(NOW + 1.0)
    assert not g.named("query_scene_temps")
    assert a.status[-1]["view"] == "wide" and a.status[-1]["scene_max"] is CLEAR    # the old values go away
    b.step(NOW + 2.0)
    assert not g.named("measure_point") and a.temps[0]["ok"] is False and a.temps[0]["request_id"] == 3
    for view in ("thermal", "split"):
        g2 = FakeGimbal(attitude={"yaw": 0, "pitch": 0, "roll": 0}, zoom=1.0, model=("ZT6", 6.0, True),
                        scene={"max": 40.0, "min": 20.0}, temp=30.0)
        g2.view = view
        a2 = FakeApi([cmd(), cmd(measure_temp={"x": 0.5, "y": 0.5, "request_id": 4})])
        b2 = Bridge(g2, FakeLink(a2))
        b2.step(NOW)
        b2.step(NOW + 1.0)
        assert a2.status[-1]["scene_max"] == 40.0 and a2.temps[0]["ok"] is True


def test_clear_is_sent_as_null_and_missing_values_are_left_out():
    from rc.gimbal_agent.discovery import Server
    from rc.gimbal_agent.link import CLEAR, EdgeApi
    api = EdgeApi(Server("http://x", "k", "static"), "cam_drone")
    sent = []
    api.session.post = lambda url, json=None, timeout=None: sent.append(json)
    api.report_status(yaw=1.0, zoom=None, view="wide", scene_max=CLEAR, scene_min=CLEAR, model=None)
    assert sent == [{"camera_id": "cam_drone", "yaw": 1.0, "view": "wide", "scene_max": None, "scene_min": None}]
