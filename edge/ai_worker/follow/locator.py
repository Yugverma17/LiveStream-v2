"""Keeps track of WHICH box is the followed target, even when the tracker's id changes.

ByteTrack sometimes drops an id for a frame, or gives the same object a new one (e.g. a
person sitting down). This module:
  * waits `reacquire_grace` frames before giving up on the exact id (a one-frame flicker
    once made follow ping-pong between two nearby objects),
  * then re-locks by APPEARANCE (ReID signature, cosine >= `reid_threshold` within
    `reid_dist`), and
  * only falls back to "nearest box of the same class" when there is no appearance data
    at all. Nearest-box once grabbed the wrong person, so if appearance is available and
    finds nothing, we stay lost and let the lost timeout give up cleanly.
"""

import logging
import math

log = logging.getLogger("follow")


class TargetLocator:
    def __init__(self, params, reid, frame_w, frame_h):
        self.p = params
        self.reid = reid                 # may be None, or have .available == False
        self.w, self.h = frame_w, frame_h
        self.feature_frame = 0           # not reset between targets, as in the original
        self.reset(None)

    def reset(self, tid):
        self.active_tid = tid
        self.last_norm = None            # (cx, cy) where the target was last seen
        self.exact_miss = 0
        self.feature = None              # ReID signature of the locked target

    @property
    def _reid_ok(self):
        return self.reid is not None and getattr(self.reid, "available", False)

    def _dist(self, box):
        bcx, bcy = box.center_norm(self.w, self.h)
        return math.hypot(bcx - self.last_norm[0], bcy - self.last_norm[1])

    def locate(self, frame_count, frame, boxes, cls_to_follow):
        """Returns (box or None, reacquired_now, reacquired_tid or None)."""
        for b in boxes:
            if b.tid == self.active_tid:
                self.exact_miss = 0
                self._refresh_signature(frame_count, frame, b)
                return b, False, None

        self.exact_miss += 1
        if self.exact_miss < self.p.reacquire_grace or self.last_norm is None:
            return None, False, None

        best = self._by_appearance(frame, boxes, cls_to_follow)
        how = "APPEARANCE"
        if best is None and not (self._reid_ok and self.feature is not None):
            best = self._by_proximity(boxes, cls_to_follow)
            how = "proximity"
        if best is None:
            return None, False, None

        self.active_tid = best.tid
        self.exact_miss = 0
        log.info("[FOLLOW] re-acquired by %s track_id=%s", how, best.tid)
        return best, True, best.tid

    def _refresh_signature(self, frame_count, frame, box):
        """While we hold a confident exact lock, keep the signature fresh (EMA) so it adapts
        to slow pose and lighting changes."""
        if not self._reid_ok or frame_count - self.feature_frame < self.p.reid_update_interval:
            return
        f = self.reid.extract(box.crop(frame))
        if f is not None:
            self.feature = f if self.feature is None else 0.7 * self.feature + 0.3 * f
            self.feature_frame = frame_count

    def _by_appearance(self, frame, boxes, cls_to_follow):
        if not (self._reid_ok and self.feature is not None):
            return None
        best, best_sim = None, self.p.reid_threshold
        for b in boxes:
            if cls_to_follow is not None and b.cls != cls_to_follow:
                continue
            if self._dist(b) > self.p.reid_dist:
                continue
            sim = self.reid.sim(self.feature, self.reid.extract(b.crop(frame)))
            if sim > best_sim:
                best, best_sim = b, sim
        return best

    def _by_proximity(self, boxes, cls_to_follow):
        best, best_dist = None, self.p.reacquire_dist
        for b in boxes:
            if cls_to_follow is not None and b.cls != cls_to_follow:
                continue
            d = self._dist(b)
            if d < best_dist:
                best, best_dist = b, d
        return best
