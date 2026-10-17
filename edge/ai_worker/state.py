"""State shared between the video loop and the comms thread.

The video loop only ever reads settings and writes results; the comms thread only ever
writes settings and reads results. Every access goes through one lock and copies, so
neither side can see a half-updated value.
"""

import threading
from dataclasses import dataclass, field, replace
from typing import List, Optional

from .follow.params import DEFAULT_SLIDER
from .detector import DEFAULT_MODEL


@dataclass(frozen=True)
class Settings:
    class_ids: tuple = ()
    conf: float = 0.25
    model: str = DEFAULT_MODEL
    overlay: bool = True
    follow_speed: float = DEFAULT_SLIDER   # the website's Follow Speed slider
    follow_enabled: bool = True


@dataclass
class _Shared:
    settings: Settings = field(default_factory=Settings)
    reset_requested: bool = False
    follow_tid: Optional[int] = None        # canonical selection from the website
    follow_cls: Optional[int] = None
    zoom: float = 1.0
    yaw: float = 0.0
    pitch: float = 0.0
    correction: dict = field(default_factory=lambda: {"pan": 0.0, "tilt": 0.0, "found": False, "ts": 0.0})
    boxes_json: List[dict] = field(default_factory=list)
    reacquired_tid: Optional[int] = None
    counts: dict = field(default_factory=dict)
    session_counts: dict = field(default_factory=dict)


class SharedState:
    def __init__(self):
        self._lock = threading.Lock()
        self._s = _Shared()

    # ---- comms thread writes, video loop reads ----
    def set_settings(self, **changes):
        with self._lock:
            self._s.settings = replace(self._s.settings, **changes)

    def settings(self) -> Settings:
        with self._lock:
            return self._s.settings

    def request_reset(self):
        with self._lock:
            self._s.reset_requested = True

    def take_reset(self) -> bool:
        with self._lock:
            flag, self._s.reset_requested = self._s.reset_requested, False
            return flag

    def set_selection(self, tid, cls):
        with self._lock:
            self._s.follow_tid, self._s.follow_cls = tid, cls

    def clear_selection_if(self, tid):
        with self._lock:
            if self._s.follow_tid == tid:
                self._s.follow_tid = None

    def selection(self):
        with self._lock:
            return self._s.follow_tid, self._s.follow_cls

    def set_gimbal(self, zoom=None, yaw=None, pitch=None):
        with self._lock:
            if zoom is not None:
                self._s.zoom = max(1.0, float(zoom))
            if yaw is not None:
                self._s.yaw = float(yaw)
            if pitch is not None:
                self._s.pitch = float(pitch)

    def gimbal(self):
        with self._lock:
            return self._s.zoom, self._s.yaw, self._s.pitch

    # ---- video loop writes, comms thread reads ----
    def publish_frame(self, boxes_json, counts, session_counts, correction=None, reacquired_tid=None):
        with self._lock:
            self._s.boxes_json = boxes_json
            self._s.counts = counts
            self._s.session_counts = session_counts
            if correction is not None:
                self._s.correction = dict(correction)
            if reacquired_tid is not None:
                self._s.reacquired_tid = reacquired_tid

    def clear_reacquired(self):
        with self._lock:
            self._s.reacquired_tid = None

    def outputs(self):
        with self._lock:
            return (list(self._s.boxes_json), dict(self._s.counts), dict(self._s.correction),
                    self._s.reacquired_tid, self._s.follow_tid, self._s.follow_cls)

    def session_counts(self):
        with self._lock:
            return dict(self._s.session_counts)
