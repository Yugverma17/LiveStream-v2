"""Auto-follow for one frame: which box is the target, and what the gimbal should do.

Combines TargetLocator (which box?) and PulseController (how to move?), plus the things
around them that change the picture under both: camera motion (motion.py), zoom changes,
view switches (ZT6 Main/Thermal/Both), stream gaps and reconnects. Holds no network code:
the comms thread reads the result and talks to the control API.
"""

import logging
from dataclasses import dataclass
from typing import Optional

from ..boxes import Box
from .controller import PulseController
from .locator import TargetLocator
from .params import CameraOptics, FollowParams, optics_for

log = logging.getLogger("follow")


@dataclass
class FollowResult:
    correction: Optional[dict] = None     # None = leave the last correction untouched
    highlight: Optional[Box] = None       # box to draw as "FOLLOWING"
    reacquired_tid: Optional[int] = None  # tell the website the anchor moved to this id
    new_selection: bool = False           # a genuinely new target was selected


class FollowEngine:
    def __init__(self, reid, frame_w, frame_h, params=None, optics=None):
        self.params = params or FollowParams()
        self.w, self.h = frame_w, frame_h
        self.locator = TargetLocator(self.params, reid, frame_w, frame_h)
        self.controller = PulseController(self.params, optics or CameraOptics())
        self._fixed_optics = optics is not None
        self.prev_selected = None
        self.motion = None                 # GlobalMotion, created on first use (needs cv2)
        self.zoom = None
        self.view = (None, None)           # (camera model, image type) last reported
        self.last_frame_ts = None
        self.history = {}                  # tid -> (ts, cx, cy, w, h): where each id was lately
        self.last_box = None

    # ------------------------------------------------------------------ outside events
    def reset(self):
        """Forget the target entirely (after a follow error): the next frame starts clean."""
        self.locator.reset(None)
        self.controller.reset()
        self.prev_selected = None
        if self.motion is not None:
            self.motion.reset()
        self.last_box = None

    def observe(self, frame, now, boxes=None):
        """Camera motion for this frame; call before detection, with the latest boxes (they are
        masked out). Returns a MotionSample; `cut` means the picture doesn't continue the last one."""
        if self.motion is None:
            from .motion import GlobalMotion
            self.motion = GlobalMotion()
        return self.motion.update(frame, boxes)

    def on_cut(self, now, view_changed=False, why=""):
        """The picture was replaced (view switch, reconnect, new resolution): tracker ids are
        new. Hold the camera; the locator re-acquires carefully."""
        self.controller.reset()
        if self.locator.active_tid is not None:
            self.locator.on_cut(now, view_changed)
            log.info("[FOLLOW] picture changed (%s): holding the camera and re-acquiring", why or "cut")
        self.history.clear()
        self.last_box = None
        if self.motion is not None:
            self.motion.reset()

    def set_view(self, now, model, image_type):
        """What the remote/portal say the camera shows. New optics; a view switch is a cut.
        Returns True when the view switched (the caller resets the tracker)."""
        view = (model, image_type)
        if view == self.view:
            return False
        old = self.view
        self.view = view
        if not self._fixed_optics:
            self.controller.optics = optics_for(model, image_type)
        # Thermal <-> normal camera is a different picture. Normal <-> "split" (Both) keeps the
        # normal camera as the main picture, with a thermal inset: same picture, no cut.
        if old[1] is not None and (image_type == "thermal") != (old[1] == "thermal"):
            self.on_cut(now, view_changed=True, why=f"view {old[1]} -> {image_type}")
            return True
        return False

    def crop_region(self):
        """Pixel box (x1, y1, x2, y2) around where the target should be, for a second, zoomed-in
        detection pass when it is small (far away) or being searched for. None otherwise."""
        loc, p = self.locator, self.params
        if loc.active_tid is None or not loc.filter.initialized:
            return None
        small = loc.filter.h is not None and loc.filter.h < p.small_box_frac
        if not (small or loc.lost_since is not None):
            return None
        side = int(p.crop_frac * self.w)
        if side >= min(self.w, self.h):
            return None
        cx, cy = loc.filter.position
        x1 = int(min(max(cx * self.w - side / 2, 0), self.w - side))
        y1 = int(min(max(cy * self.h - side / 2, 0), self.h - side))
        return x1, y1, x1 + side, y1 + side

    # ------------------------------------------------------------------ per frame
    def _remember(self, now, boxes):
        for b in boxes:
            if b.tid is not None and b.tid >= 0:
                cx, cy = b.center_norm(self.w, self.h)
                self.history[b.tid] = (now, cx, cy, (b.x2 - b.x1) / self.w, (b.y2 - b.y1) / self.h)
        old = [t for t, v in self.history.items() if now - v[0] > self.params.history_s]
        for t in old:
            del self.history[t]

    def _on_new_selection(self, now, tid, boxes, hint):
        self.locator.reset(tid)
        self.controller.reset()
        self.last_box = None
        if tid is None or any(b.tid == tid for b in boxes):
            return
        # the clicked id isn't in this frame (ids churn; the click is ~0.5 s old): start from
        # where this id was last seen here, else where it was clicked
        seen = self.history.get(tid)
        if seen:
            self.locator.seed(now, *seen[1:])
            return
        if hint:
            try:
                x, y, w, h = (float(hint[k]) for k in ("x", "y", "w", "h"))
            except (KeyError, TypeError, ValueError):
                return
            if 0.0 <= x <= 1.0 and 0.0 <= y <= 1.0 and 0.0 < w <= 1.0 and 0.0 < h <= 1.0:
                self.locator.seed(now, x + w / 2, y + h / 2, w, h)

    def step(self, now, frame_count, frame, boxes, selected_tid, selected_cls,
             follow_enabled, zoom, slider, yaw=0.0, motion=None, fresh=True, hint=None) -> FollowResult:
        p = self.params
        # Hard safety gate: with the website's switch off, act exactly as if nothing were
        # selected, whatever is stored server-side.
        tid = selected_tid if follow_enabled else None
        result = FollowResult()

        # Stream paused: nothing of what we knew about motion is current any more.
        gap = self.last_frame_ts is not None and now - self.last_frame_ts > p.stream_gap_s
        self.last_frame_ts = now
        if gap and self.locator.active_tid is not None:
            self.controller.reset()
            self.locator.on_gap(now)
            log.info("[FOLLOW] no video for a while: re-baselining")
        if fresh:
            self._remember(now, boxes)

        # A new website selection resets everything. Our own re-acquisitions echoing back
        # from the server a moment later (any of them, not just the latest) are NOT one.
        if tid != self.prev_selected and tid not in self.locator.lineage:
            self._on_new_selection(now, tid, boxes, hint)
            result.new_selection = True
        self.prev_selected = tid

        if tid is None:
            return result

        # Zoom changed: boxes slide away from / towards the centre and change size.
        zoom = max(1.0, float(zoom or 1.0))
        if self.zoom is not None and abs(zoom / self.zoom - 1.0) > 0.03:
            self.locator.on_zoom(now, zoom / self.zoom)
            self.controller.on_zoom(now)
        self.zoom = zoom

        shift = (motion.dx, motion.dy) if motion is not None and motion.ok else None
        ego_extra = (0.0, 0.0) if shift is not None else self.controller.unmeasured_shift(now)
        lost_for = (now - self.locator.last_seen) if self.locator.last_seen is not None else 0.0

        box, reacquired, reacq_tid = self.locator.locate(
            frame_count, frame, boxes, selected_cls, now=now, shift=shift, ego_extra=ego_extra,
            fresh=fresh)
        result.reacquired_tid = reacq_tid
        if box is None:
            result.correction = {"pan": 0.0, "tilt": 0.0, "found": False, "ts": now}
            return result

        cx, cy = box.center_norm(self.w, self.h)
        if lost_for > p.gap_rebaseline_s:
            reacquired = True               # back after a gap: not a continuation of the last pulse
        lead = self.locator.filter.trusted_velocity()
        pan, tilt = self.controller.step(now, cx, cy, zoom, slider, reacquired, yaw,
                                         shift=shift, lead=lead)
        until = self.controller.pulse_until if (pan or tilt) else now
        # "until": the pulse's end on the wall clock, so comms stops it on time even when
        # frames are late
        result.correction = {"pan": pan, "tilt": tilt, "found": True, "ts": now, "until": until}
        result.highlight = box
        self.last_box = box
        return result
