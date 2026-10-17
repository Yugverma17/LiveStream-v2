"""The requirement behind the whole redesign: one failing feature must not stop the rest.

Runs the real FramePipeline with fake detector/tracker/ReID/encoder and breaks one
feature at a time.
"""

import numpy as np

from edge.ai_worker.boxes import Box
from edge.ai_worker.pipeline import FramePipeline
from edge.ai_worker.state import SharedState

W, H = 1920, 1080
PERSON = 0


class FakeDetector:
    def __init__(self, fail=False):
        self.loading, self.current, self.fail = False, "yolov8s.pt", fail

    def switch(self, name):
        pass

    def detect(self, frame, conf, classes):
        if self.fail:
            raise RuntimeError("CUDA error")
        return "result"


class FakeTracker:
    def __init__(self, boxes):
        self.boxes = boxes

    def update(self, result, class_ids):
        return list(self.boxes)


class BrokenReID:
    available = True

    def extract(self, crop):
        raise RuntimeError("ReID model crashed")

    @staticmethod
    def sim(a, b):
        return 0.0


class FakeWriter:
    def __init__(self, fail=False):
        self.frames, self.fail = 0, fail

    def write(self, frame):
        if self.fail:
            raise BrokenPipeError("ffmpeg died")
        self.frames += 1


def make(detector=None, reid=None, writer=None, boxes=None):
    state = SharedState()
    state.set_settings(class_ids=(PERSON,))
    target = Box(1600, 400, 1800, 700, PERSON, 7, 0.9)           # right of centre
    pipe = FramePipeline(W, H, state, detector or FakeDetector(),
                         FakeTracker(boxes if boxes is not None else [target]),
                         reid, writer or FakeWriter())
    pipe.counter.warmup = 0
    return pipe, state


def run(pipe, n=10):
    for _ in range(n):                 # 25 FPS clock that keeps running across calls
        pipe.process(np.zeros((H, W, 3), np.uint8), 100.0 + pipe.frame_count * 0.04)


def test_normal_frames_detect_count_follow_and_encode():
    pipe, state = make()
    state.set_selection(7, PERSON)
    run(pipe, 3)                       # boxes appear on frame 2; the 0.2 s pulse is running
    assert state.outputs()[2]["pan"] > 0
    run(pipe, 7)                       # pulse over: holding still until the move is confirmed
    boxes, counts, corr, *_ = state.outputs()
    assert pipe.writer.frames == 10
    assert boxes[0]["id"] == 7
    assert counts["0"]["total"] == 1
    assert corr["found"] and corr["pan"] == 0.0


def test_detector_crash_keeps_video_flowing():
    pipe, state = make(detector=FakeDetector(fail=True))
    run(pipe)
    assert pipe.writer.frames == 10                      # every frame still encoded
    assert pipe.guard.failures["detect"] == 5            # tried on every 2nd frame


def test_reid_crash_keeps_detection_counting_and_follow():
    pipe, state = make(reid=BrokenReID())
    state.set_selection(7, PERSON)
    run(pipe)
    boxes, counts, corr, *_ = state.outputs()
    assert pipe.writer.frames == 10
    assert counts["0"]["total"] == 1                     # simple totals still work
    assert corr["found"]                                 # follow still works
    assert pipe.guard.failures["unique_count"] > 0


def test_follow_crash_holds_the_camera_still_and_keeps_everything_else():
    pipe, state = make()
    state.set_selection(7, PERSON)

    def boom(*a, **k):
        raise RuntimeError("follow bug")
    pipe.follow.step = boom
    run(pipe)
    _, counts, corr, *_ = state.outputs()
    assert pipe.writer.frames == 10
    assert counts["0"]["total"] == 1
    assert corr == {"pan": 0.0, "tilt": 0.0, "found": False, "ts": corr["ts"]}


def test_encoder_crash_keeps_detection_and_publishing():
    pipe, state = make(writer=FakeWriter(fail=True))
    run(pipe)
    boxes, counts, *_ = state.outputs()
    assert boxes and counts["0"]["total"] == 1           # website still gets boxes and counts
    assert pipe.guard.failures["encode"] == 10


def test_changing_classes_drops_old_boxes_immediately():
    pipe, state = make()
    run(pipe, 2)
    state.set_settings(class_ids=(19,))
    pipe.tracker.boxes = []
    run(pipe, 1)
    assert pipe.last_boxes == []


def test_reset_from_the_website_clears_counts():
    pipe, state = make()
    run(pipe)
    state.request_reset()
    pipe.tracker.boxes = []
    run(pipe, 1)
    assert state.outputs()[1]["0"]["total"] == 0
