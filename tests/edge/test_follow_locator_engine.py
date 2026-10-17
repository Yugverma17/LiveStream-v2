from dataclasses import replace

import numpy as np

from edge.ai_worker.boxes import Box
from edge.ai_worker.follow import FollowEngine
from edge.ai_worker.follow.locator import TargetLocator
from edge.ai_worker.follow.params import FollowParams
from tests.edge.fakes import FakeReID, frame_with

W, H = 1920, 1080
P = FollowParams()
BLANK = np.zeros((H, W, 3), dtype=np.uint8)


def person(tid, cx, cy, size=100):
    x, y = int(cx * W), int(cy * H)
    return Box(x - size, y - size, x + size, y + size, 0, tid, 0.9)


def lost_for_grace(loc, frame, boxes, cls=0):
    result = None
    for i in range(P.reacquire_grace):
        result = loc.locate(i, frame, boxes, cls)
    return result


# ---------------------------------------------------------------- locator, no ReID
def test_exact_id_is_found():
    loc = TargetLocator(P, None, W, H)
    loc.reset(7)
    b = person(7, 0.5, 0.5)
    assert loc.locate(1, BLANK, [b], 0) == (b, False, None)


def test_waits_for_the_grace_period_before_relocking():
    loc = TargetLocator(P, None, W, H)
    loc.reset(7)
    loc.last_norm = (0.5, 0.5)
    near = person(9, 0.55, 0.5)
    for i in range(P.reacquire_grace - 1):
        assert loc.locate(i, BLANK, [near], 0) == (None, False, None)
    box, reacquired, tid = loc.locate(99, BLANK, [near], 0)
    assert box == near and reacquired and tid == 9
    assert loc.active_tid == 9


def test_proximity_ignores_other_classes_and_far_boxes():
    loc = TargetLocator(P, None, W, H)
    loc.reset(7)
    loc.last_norm = (0.5, 0.5)
    car_nearby = Box(900, 500, 1000, 600, 2, 3, 0.9)
    far_person = person(4, 0.9, 0.9)
    assert lost_for_grace(loc, BLANK, [car_nearby, far_person]) == (None, False, None)


# ---------------------------------------------------------------- locator, with ReID
def test_appearance_beats_proximity():
    reid = FakeReID()
    target_look, other_look = 200, 40
    loc = TargetLocator(P, reid, W, H)
    loc.reset(7)
    loc.last_norm = (0.5, 0.5)
    loc.feature = reid.extract(np.full((50, 50, 3), target_look, np.uint8))
    closer_stranger = person(5, 0.52, 0.5, size=40)
    farther_target = person(8, 0.62, 0.5, size=40)
    frame = frame_with([(closer_stranger, other_look), (farther_target, target_look)])
    box, reacquired, tid = lost_for_grace(loc, frame, [closer_stranger, farther_target])
    assert box == farther_target and reacquired and tid == 8


def test_with_appearance_data_it_stays_lost_rather_than_grabbing_a_stranger():
    reid = FakeReID()
    loc = TargetLocator(P, reid, W, H)
    loc.reset(7)
    loc.last_norm = (0.5, 0.5)
    loc.feature = reid.extract(np.full((50, 50, 3), 230, np.uint8))
    stranger = person(5, 0.52, 0.5, size=40)
    frame = frame_with([(stranger, 10)])
    assert lost_for_grace(loc, frame, [stranger]) == (None, False, None)


def test_signature_is_refreshed_every_12_frames_while_locked():
    reid = FakeReID()
    loc = TargetLocator(P, reid, W, H)
    loc.reset(7)
    b = person(7, 0.5, 0.5, size=40)
    frame = frame_with([(b, 120)])
    loc.locate(12, frame, [b], 0)
    assert loc.feature is not None and loc.feature_frame == 12
    first = loc.feature.copy()
    loc.locate(15, frame_with([(b, 250)]), [b], 0)          # too soon: unchanged
    assert np.allclose(loc.feature, first)
    loc.locate(24, frame_with([(b, 250)]), [b], 0)          # refreshed (EMA 0.7/0.3)
    assert not np.allclose(loc.feature, first)


# ---------------------------------------------------------------- engine
def test_follow_switch_off_means_nothing_is_followed():
    eng = FollowEngine(None, W, H)
    r = eng.step(1.0, 1, BLANK, [person(7, 0.9, 0.5)], 7, 0, follow_enabled=False, zoom=1, slider=12)
    assert r.correction is None and r.highlight is None


def test_visible_target_gets_a_correction_and_a_highlight():
    eng = FollowEngine(None, W, H)
    b = person(7, 0.9, 0.5)
    r = eng.step(1.0, 1, BLANK, [b], 7, 0, follow_enabled=True, zoom=1, slider=12)
    assert r.new_selection
    assert r.correction["found"] and r.correction["pan"] == 12.0
    assert r.highlight == b


def test_missing_target_reports_not_found():
    eng = FollowEngine(None, W, H)
    r = eng.step(1.0, 1, BLANK, [], 7, 0, follow_enabled=True, zoom=1, slider=12)
    assert r.correction == {"pan": 0.0, "tilt": 0.0, "found": False, "ts": 1.0}


def test_our_own_reacquire_echoing_back_is_not_a_new_selection():
    eng = FollowEngine(None, W, H)
    eng.step(1.0, 1, BLANK, [person(7, 0.5, 0.5)], 7, 0, True, 1, 12)
    near = person(9, 0.53, 0.5)
    for i in range(P.reacquire_grace):
        r = eng.step(2.0 + i, 2 + i, BLANK, [near], 7, 0, True, 1, 12)
    assert r.reacquired_tid == 9
    # the website now reports 9 (our own report echoed back): must NOT reset
    r = eng.step(20.0, 30, BLANK, [near], 9, 0, True, 1, 12)
    assert not r.new_selection


def test_a_genuinely_new_click_resets_the_controller():
    eng = FollowEngine(None, W, H)
    eng.step(1.0, 1, BLANK, [person(7, 0.9, 0.5)], 7, 0, True, 1, 12)
    assert eng.controller.awaiting_confirm
    r = eng.step(1.1, 2, BLANK, [person(3, 0.5, 0.5)], 3, 0, True, 1, 12)
    assert r.new_selection and not eng.controller.awaiting_confirm
