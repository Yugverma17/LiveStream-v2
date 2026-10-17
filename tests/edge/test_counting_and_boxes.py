import numpy as np

from edge.ai_worker import coco
from edge.ai_worker.boxes import Box, to_overlay_json
from edge.ai_worker.counting import Counter
from tests.edge.fakes import FakeReID, frame_with

PERSON, COW = 0, 19
BLANK = np.zeros((1080, 1920, 3), dtype=np.uint8)


def box(tid, cls=PERSON, x=100):
    return Box(x, 100, x + 80, 300, cls, tid, 0.9)


def run_frames(counter, frames, start=61, classes=(PERSON, COW)):
    for i, boxes in enumerate(frames):
        counter.update_in_frame(boxes, classes)
        counter.update_totals(start + i, boxes, classes)


def test_people_are_counted_once_per_track_id():
    c = Counter(warmup_frames=60)
    c.ensure_classes([PERSON])
    run_frames(c, [[box(1)], [box(1), box(2)], [box(2)], [box(1)]], classes=(PERSON,))
    assert c.totals[PERSON] == 2


def test_nothing_is_counted_during_warmup():
    c = Counter(warmup_frames=60)
    c.ensure_classes([PERSON])
    run_frames(c, [[box(1)]], start=10, classes=(PERSON,))
    assert c.totals[PERSON] == 0


def test_other_classes_count_on_reappearance_after_30_absent_frames():
    c = Counter(warmup_frames=60)
    c.ensure_classes([COW])
    cows = [box(1, COW), box(2, COW)]
    run_frames(c, [cows] * 5, classes=(COW,))                 # arrives: +2, stays: +0
    assert c.totals[COW] == 2
    run_frames(c, [[]] * 10 + [cows], start=70, classes=(COW,))   # back after 10: +0
    assert c.totals[COW] == 2
    run_frames(c, [[]] * 30 + [cows], start=90, classes=(COW,))   # back after 30: +2
    assert c.totals[COW] == 4


def test_known_limitation_an_arrival_while_others_are_visible_is_not_added():
    c = Counter(warmup_frames=60)
    c.ensure_classes([COW])
    run_frames(c, [[box(1, COW)], [box(1, COW), box(2, COW)]], classes=(COW,))
    assert c.totals[COW] == 1


def test_unique_count_survives_an_id_switch_by_appearance():
    reid = FakeReID()
    c = Counter(reid=reid, warmup_frames=0)
    c.ensure_classes([PERSON])
    a, a_again, b = box(1, x=100), box(5, x=400), box(2, x=800)
    frame = frame_with([(a, 200), (a_again, 200), (b, 20)])
    c.update_unique(1, frame, [a, b], (PERSON,))
    c.update_unique(2, frame, [a_again], (PERSON,))            # same look, new id
    assert c.unique[PERSON] == 2


def test_reset_clears_everything():
    c = Counter(warmup_frames=0)
    c.ensure_classes([PERSON])
    run_frames(c, [[box(1)]], start=1, classes=(PERSON,))
    c.reset([PERSON])
    assert c.totals[PERSON] == 0 and c.seen_track_ids == {}
    run_frames(c, [[box(1)]], start=1, classes=(PERSON,))
    assert c.totals[PERSON] == 1                                # id 1 can count again


def test_snapshot_has_the_shape_the_api_expects():
    c = Counter(warmup_frames=0)
    c.ensure_classes([PERSON])
    assert c.snapshot((PERSON,)) == {"0": {"label": "person", "in_frame": 0, "total": 0, "unique": 0}}


def test_overlay_json_is_normalised_and_skips_untracked_boxes():
    boxes = [Box(960, 540, 1152, 756, PERSON, 7, 0.9), Box(0, 0, 10, 10, PERSON, -1, 0.9)]
    out = to_overlay_json(boxes, 1920, 1080, coco.label)
    assert out == [{"id": 7, "cls": 0, "label": "person", "x": 0.5, "y": 0.5, "w": 0.1, "h": 0.2}]
