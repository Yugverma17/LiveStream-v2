"""Everything the worker does to one frame, with every feature isolated.

Separated from main.py so it can be tested with fake detector/tracker/ReID/writer: the
tests prove that a crashing feature skips only itself while frames keep flowing.
"""

import logging
import time

from . import boxes as boxes_mod
from . import coco, overlay
from .counting import Counter
from .follow import FollowEngine

log = logging.getLogger("worker")


class Guard:
    """Run a feature; on error log it (at most once per 10 s per feature) and carry on."""

    def __init__(self):
        self._last_logged = {}
        self.failures = {}                       # feature -> count, for health reporting

    def __call__(self, name, fn, *args, default=None):
        try:
            return fn(*args)
        except Exception:
            self.failures[name] = self.failures.get(name, 0) + 1
            now = time.time()
            if now - self._last_logged.get(name, 0) > 10:
                self._last_logged[name] = now
                log.exception("feature '%s' failed this frame (skipped, video continues)", name)
            return default


class FramePipeline:
    def __init__(self, width, height, state, detector, tracker, reid, writer):
        self.w, self.h = width, height
        self.state = state
        self.detector = detector
        self.tracker = tracker
        self.writer = writer
        self.counter = Counter(reid=reid)
        self.follow = FollowEngine(reid, width, height)
        self.guard = Guard()
        self.frame_count = 0
        self.last_boxes = []
        self.class_ids = ()

    def process(self, frame, now):
        """Annotate one (already resized) frame and hand it to the encoder."""
        g, s = self.guard, self.state.settings()
        self.frame_count += 1

        if self.state.take_reset():
            self.counter.reset(self.class_ids)
            self.last_boxes = []
        if s.class_ids != self.class_ids:
            self.class_ids = s.class_ids
            self.last_boxes = []                    # drop boxes of classes no longer wanted
        self.counter.ensure_classes(self.class_ids)
        g("model_switch", self.detector.switch, s.model)

        if self.detector.loading:
            g("draw_loading", overlay.draw_loading, frame, s.model)
            self._encode(frame)
            return

        # 1. detect + track (every 2nd frame; boxes reused on the frame in between)
        if self.class_ids and self.frame_count % 2 == 0:
            result = g("detect", self.detector.detect, frame, s.conf, list(self.class_ids))
            if result is not None:
                self.last_boxes = g("track", self.tracker.update, result, self.class_ids,
                                    default=self.last_boxes)
        boxes, ids = self.last_boxes, self.class_ids

        # 2. counts and boxes
        g("unique_count", self.counter.update_unique, self.frame_count, frame, boxes, ids)
        g("draw_boxes", overlay.draw_boxes, frame, boxes, ids)
        g("in_frame_count", self.counter.update_in_frame, boxes, ids)

        # 3. auto-follow
        correction, reacq = self._follow(frame, now, boxes, s)

        # 4. totals, panel, publish, encode
        g("totals", self.counter.update_totals, self.frame_count, boxes, ids)
        if s.overlay:
            g("counts_panel", overlay.draw_counts_panel, frame, ids, self.counter)
        self.state.publish_frame(
            boxes_json=g("boxes_json", boxes_mod.to_overlay_json, boxes, self.w, self.h, coco.label,
                         default=[]),
            counts=g("counts", self.counter.snapshot, ids, default={}),
            session_counts=g("session_counts", self.counter.session_counts, ids, default={}),
            correction=correction,
            reacquired_tid=reacq,
        )
        self._encode(frame)

    def _follow(self, frame, now, boxes, s):
        sel_tid, sel_cls = self.state.selection()
        zoom, yaw, _ = self.state.gimbal()
        res = self.guard("follow", self.follow.step, now, self.frame_count, frame, boxes,
                         sel_tid, sel_cls, s.follow_enabled, zoom, s.follow_speed, yaw)
        if res is None:
            if sel_tid is not None:
                # follow itself failed: hold the camera still rather than let it drift
                return {"pan": 0.0, "tilt": 0.0, "found": False, "ts": now}, None
            return None, None
        if res.new_selection:
            self.state.clear_reacquired()
        if res.highlight is not None:
            self.guard("draw_follow", overlay.draw_following, frame, res.highlight)
        return res.correction, res.reacquired_tid

    def _encode(self, frame):
        self.guard("encode", self.writer.write, frame)
