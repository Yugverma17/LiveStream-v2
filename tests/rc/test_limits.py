"""End stops: pushed one way, the angle stays put -> that side is reported (red edge)."""

from rc.gimbal_agent.bridge import Bridge
from rc.gimbal_agent.limits import LimitWatch

from .fakes import FakeApi, FakeGimbal, FakeLink

T = 1000.0


def att(yaw=0.0, pitch=0.0):
    return {"yaw": yaw, "pitch": pitch, "roll": 0}


def run(w, readings, pan=0, tilt=0, start=T, every=0.2):
    """Push from `start`, then take the readings `every` s apart; the last answer."""
    w.drive(pan, tilt, start)
    sides = []
    for i, r in enumerate(readings):
        sides = w.sample(r, start + (i + 1) * every)
    return sides


def test_pushed_right_and_not_turning_is_the_right_end_stop():
    w = LimitWatch()
    assert run(w, [att(130), att(134), att(135), att(135), att(135)], pan=60) == ["right"]


def test_still_turning_is_not_an_end_stop():
    w = LimitWatch()
    assert run(w, [att(i * 4.0) for i in range(8)], pan=60) == []


def test_side_follows_the_push_not_the_angle_sign():
    # some cameras count yaw the other way: pushed left, angle at +135 -> still "left"
    assert run(LimitWatch(), [att(135)] * 5, pan=-60) == ["left"]
    assert run(LimitWatch(), [att(pitch=-90)] * 5, tilt=-60) == ["down"]
    assert run(LimitWatch(), [att(pitch=25)] * 5, tilt=60) == ["up"]


def test_too_soon_after_the_push_starts_says_nothing():
    assert run(LimitWatch(), [att(135)] * 2, pan=60) == []          # 0.4 s: not long enough yet
    assert run(LimitWatch(), [att(135)] * 3, pan=60) == ["right"]   # 0.6 s: settled, then still


def test_slow_pushes_are_not_judged():
    assert run(LimitWatch(), [att(135)] * 6, pan=10) == []  # a gentle drag may barely move it


def test_edge_stays_after_release_and_goes_when_the_angle_moves_away():
    w = LimitWatch()
    assert run(w, [att(135)] * 5, pan=60) == ["right"]
    w.drive(0, 0, T + 3)
    assert w.sample(att(135.2), T + 3.5) == ["right"]       # let go, still at the end
    w.drive(-60, 0, T + 4)
    assert w.sample(att(130), T + 4.6) == []                 # turned back left


def test_no_reading_keeps_what_was_known():
    w = LimitWatch()
    run(w, [att(135)] * 5, pan=60)
    assert w.sample(None, T + 3) == ["right"]


def test_yaw_wrapping_at_180_counts_as_turning():
    assert run(LimitWatch(), [att(178), att(-179), att(-176), att(-173)], pan=60) == []


def test_both_axes_at_once():
    assert run(LimitWatch(), [att(135, -90)] * 5, pan=60, tilt=-60) == ["down", "right"]


# ---------------------------------------------------------------- in the bridge
def cmd(**kw):
    return dict({"pan": 0, "tilt": 0, "zoom": 0, "ts": T}, **kw)


def test_bridge_reports_the_end_stop_in_its_readout():
    g = FakeGimbal(attitude=att(135), zoom=1.0)
    a = FakeApi([cmd(pan=60, ts=T + i) for i in range(4)])
    b = Bridge(g, FakeLink(a))
    for i in range(4):
        b.step(T + i)                       # held right for 3 s, the angle never changes
    assert [s["at_limit"] for s in a.status] == [[], [], ["right"], ["right"], ["right"]]


def test_a_new_end_stop_goes_out_before_the_slower_camera_queries():
    g = FakeGimbal(attitude=att(135), zoom=1.0)
    a = FakeApi()
    b = Bridge(g, FakeLink(a))
    b.reported_limits = []
    b.limits.drive(60, 0, T)
    b.limits.sample(att(135), T + 0.5)
    sent_before_zoom = []
    g.query_zoom = lambda: sent_before_zoom.extend(a.status) or 1.0
    b._readout(a, T + 1)
    assert sent_before_zoom == [{"at_limit": ["right"]}]


def test_between_readouts_only_a_change_is_sent_while_pushed():
    g = FakeGimbal(attitude=att(135))
    a = FakeApi()
    clock = iter([T + 1.0, T + 1.4, T + 1.8, T + 2.2])
    b = Bridge(g, FakeLink(a), clock=lambda: next(clock))
    b.api, b.latest = a, (cmd(), T, None)
    b.last_readout, b.reported_limits = T + 0.9, []         # a full readout just happened
    b.limits.drive(60, 0, T)
    b.limits.sample(att(135), T + 0.5)
    for _ in range(3):
        b._camera_tick()                                    # angle only
    assert a.status == [{"at_limit": ["right"]}]            # once, when it changed
    assert len(g.named("query_zoom")) == 0
    b.limits.drive(0, 0, T + 2.0)
    b._camera_tick()                                        # the full readout, with the end stop
    assert a.status[-1]["at_limit"] == ["right"] and a.status[-1]["yaw"] == 135


def test_not_pushed_no_extra_angle_queries():
    g = FakeGimbal(attitude=att(10))
    a = FakeApi()
    clock = iter([T + 0.2, T + 0.6])
    b = Bridge(g, FakeLink(a), clock=lambda: next(clock))
    b.api, b.latest, b.last_readout = a, (cmd(), T, None), T
    b._camera_tick()
    b._camera_tick()
    assert g.calls == [] and a.status == []
