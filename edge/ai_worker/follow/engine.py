"""Auto-follow for one frame: which box is the target, and what the gimbal should do.

Combines TargetLocator (which box?) and PulseController (how to move?). Holds no network
code: the comms thread reads the result and talks to the control API.
"""

from dataclasses import dataclass
from typing import Optional

from ..boxes import Box
from .controller import PulseController
from .locator import TargetLocator
from .params import CameraOptics, FollowParams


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
        self.prev_selected = None

    def step(self, now, frame_count, frame, boxes, selected_tid, selected_cls,
             follow_enabled, zoom, slider, yaw=0.0) -> FollowResult:
        # Hard safety gate: with the website's switch off, act exactly as if nothing were
        # selected, whatever is stored server-side.
        tid = selected_tid if follow_enabled else None
        result = FollowResult()

        # A new website selection resets everything. Our own re-acquisition echoing back
        # from the server a moment later is NOT a new selection.
        if tid != self.prev_selected and tid != self.locator.active_tid:
            self.locator.reset(tid)
            self.controller.reset()
            result.new_selection = True
        self.prev_selected = tid

        if tid is None:
            return result

        box, reacquired, reacq_tid = self.locator.locate(frame_count, frame, boxes, selected_cls)
        result.reacquired_tid = reacq_tid
        if box is None:
            result.correction = {"pan": 0.0, "tilt": 0.0, "found": False, "ts": now}
            return result

        cx, cy = box.center_norm(self.w, self.h)
        self.locator.last_norm = (cx, cy)
        pan, tilt = self.controller.step(now, cx, cy, zoom, slider, reacquired, yaw)
        result.correction = {"pan": pan, "tilt": tilt, "found": True, "ts": now}
        result.highlight = box
        return result
