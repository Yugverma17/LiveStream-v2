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

# Detection runs this low so ByteTrack's second association (low-score boxes extend existing
# tracks: partly hidden, far, blurred) has something to work with. What people see and count
# is still filtered by the website's confidence slider.
TRACK_CONF_FLOOR = 0.1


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
        self.last_boxes = []                         # everything the tracker returned
        self.class_ids = ()
        self._generation = None
        self._src_shape = None

    def process(self, frame, now, generation=None, src_shape=None):
        """Annotate one (already resized) frame and hand it to the encoder.

        `generation` changes when the stream reconnected; `src_shape` is the frame's size
        before resizing (it changes on a ZT6 Main/Thermal switch). Either one means the
        picture was replaced: the tracker starts over so no id carries onto another object.
        """
        g, s = self.guard, self.state.settings()
        self.frame_count += 1
        sel_tid, _ = self.state.selection()
        following = sel_tid is not None and s.follow_enabled

        cut = None
        if generation is not None and self._generation is not None and generation != self._generation:
            cut = "stream reconnected"
        if src_shape is not None and self._src_shape is not None and tuple(src_shape) != self._src_shape:
            cut = cut or f"picture size {self._src_shape[:2]} -> {tuple(src_shape)[:2]}"
        self._generation = generation if generation is not None else self._generation
        self._src_shape = tuple(src_shape) if src_shape is not None else self._src_shape
        model, image_type = self.state.view()
        view_changed = bool(g("follow_view", self.follow.set_view, now, model, image_type, default=False))
        motion = g("follow_motion", self.follow.observe, frame, now, self.last_boxes) if following else None
        if motion is not None and motion.cut:
            cut = cut or "picture changed"
        if cut or view_changed:
            self._picture_replaced(now, cut or "view switch", notify_follow=not view_changed)
            motion = None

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
        fresh = False
        if self.class_ids and self.frame_count % 2 == 0:
            det_conf = min(s.conf, TRACK_CONF_FLOOR)
            result = g("detect", self.detector.detect, frame, det_conf, list(self.class_ids))
            if result is not None:
                extra = self._target_crop(frame, det_conf) if following else []
                args = (result, self.class_ids, extra) if extra else (result, self.class_ids)
                tracked = g("track", self.tracker.update, *args)
                if tracked is not None:
                    self.last_boxes, fresh = tracked, True
        ids = self.class_ids
        boxes = [b for b in self.last_boxes if b.conf >= s.conf]   # what people see and count

        # 2. counts and boxes
        g("unique_count", self.counter.update_unique, self.frame_count, frame, boxes, ids)
        g("draw_boxes", overlay.draw_boxes, frame, boxes, ids)
        g("in_frame_count", self.counter.update_in_frame, boxes, ids)

        # 3. auto-follow (sees every tracked box, also the low-score ones that keep a far or
        #    half-hidden target's track alive)
        correction, reacq, followed = self._follow(frame, now, self.last_boxes, s, motion, fresh)
        if followed is not None and followed not in boxes:
            boxes = boxes + [followed]               # keep a low-score followed box clickable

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

    def _picture_replaced(self, now, why, notify_follow=True):
        log.info("Picture replaced (%s): tracker restarted", why)
        self.guard("track_reset", self.tracker.reset)
        self.last_boxes = []
        if notify_follow:
            self.guard("follow_cut", self.follow.on_cut, now, False, why)

    def _target_crop(self, frame, conf):
        """A second detection on a crop around a small (far) or missing target: YOLO sees the
        crop at ~3x the resolution of the whole frame. Its boxes join the main ones."""
        region = self.guard("follow_crop", self.follow.crop_region)
        if not region:
            return []
        x1, y1, x2, y2 = region
        res = self.guard("detect_crop", self.detector.detect, frame[y1:y2, x1:x2], conf,
                         list(self.class_ids))
        return [(res, x1, y1)] if res is not None else []

    def _follow(self, frame, now, boxes, s, motion=None, fresh=True):
        sel_tid, sel_cls = self.state.selection()
        zoom, yaw, _ = self.state.gimbal()
        res = self.guard("follow", self.follow.step, now, self.frame_count, frame, boxes,
                         sel_tid, sel_cls, s.follow_enabled, zoom, s.follow_speed, yaw,
                         motion, fresh, self.state.selection_hint())
        if res is None:
            # follow itself failed: start it over next frame instead of failing forever
            self.guard("follow_reset", self.follow.reset)
            if sel_tid is not None:
                # and hold the camera still rather than let it drift
                return {"pan": 0.0, "tilt": 0.0, "found": False, "ts": now}, None, None
            return None, None, None
        if res.new_selection:
            self.state.clear_reacquired()
        if res.highlight is not None:
            self.guard("draw_follow", overlay.draw_following, frame, res.highlight)
        return res.correction, res.reacquired_tid, res.highlight

    def _encode(self, frame):
        self.guard("encode", self.writer.write, frame)
