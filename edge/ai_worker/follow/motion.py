"""How the whole picture moved since the last frame (camera motion), and scene cuts.

Sparse optical flow on a small grey copy of each frame: corners away from the detected
objects are followed from the last frame to this one, and their median displacement is the
camera's motion (BoT-SORT's "sparse optical flow" camera-motion compensation, cut down to a
pure translation: a gimbal pan/tilt over a few degrees). With it:
  * the target's own speed can be measured while the camera moves (box motion minus scene motion),
  * a pulse can be confirmed by seeing the scene shift as the pulse should shift it, which the
    target's own motion can't fake.

Detected objects are left out (as BoT-SORT does): one bright moving object, like a person on a
night thermal picture, would otherwise be measured as "the scene moving".

It reports `ok=False` when it can't tell: too few corners (flat sky, flat thermal picture),
corners that disagree (zooming: they move apart, not together), or a jump too big to be a pan.
Callers then fall back to the old box-only logic. A `cut` is a picture that doesn't continue
the last one at all (thermal <-> normal switch, stream reconnect, new resolution).
"""

from dataclasses import dataclass

import numpy as np

SMALL = (320, 180)         # analysis size
MIN_TEXTURE = 3.0          # grey std below this: nothing to follow (fog, flat thermal)
MIN_POINTS = 12            # corners that must be followed for a measurement
INLIER_PX = 1.0            # a corner agrees with the median within this (analysis pixels)
MIN_INLIERS = 0.6          # share of followed corners that must agree
MAX_SHIFT = 0.3            # a "shift" larger than this share of the frame is not a pan
CUT_HIST_CORR = 0.5        # grey-level histograms this different ...
CUT_FOLLOWED = 0.3         # ... and this few corners followable: a different picture


@dataclass
class MotionSample:
    dx: float = 0.0        # scene shift, fraction of frame width (+ = moved right)
    dy: float = 0.0        # fraction of frame height (+ = moved down)
    ok: bool = False
    cut: bool = False


class GlobalMotion:
    def __init__(self):
        import cv2
        self._cv2 = cv2
        self.reset()

    def reset(self):
        self._prev = None
        self._prev_hist = None
        self._prev_shape = None

    def _small(self, frame):
        cv2 = self._cv2
        small = cv2.resize(frame, SMALL, interpolation=cv2.INTER_AREA)
        if small.ndim == 3:
            small = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        return small

    def _mask(self, frame, boxes):
        """Where corners may be taken: everywhere but the detected objects (grown by 30%)."""
        mask = np.full((SMALL[1], SMALL[0]), 255, np.uint8)
        if boxes:
            fh, fw = frame.shape[:2]
            sx, sy = SMALL[0] / fw, SMALL[1] / fh
            for b in boxes:
                mx, my = 0.3 * (b.x2 - b.x1), 0.3 * (b.y2 - b.y1)
                mask[max(0, int((b.y1 - my) * sy)):max(0, int((b.y2 + my) * sy) + 1),
                     max(0, int((b.x1 - mx) * sx)):max(0, int((b.x2 + mx) * sx) + 1)] = 0
        return mask

    def update(self, frame, boxes=None) -> MotionSample:
        """`boxes`: the latest detections (pixels of `frame`), left out of the estimate."""
        cv2 = self._cv2
        if frame is None:
            return MotionSample()
        grey = self._small(frame)
        hist = cv2.calcHist([grey], [0], None, [32], [0, 256])
        cv2.normalize(hist, hist)
        prev, prev_hist, prev_shape = self._prev, self._prev_hist, self._prev_shape
        self._prev, self._prev_hist, self._prev_shape = grey, hist, frame.shape
        if prev is None:
            return MotionSample()
        if prev_shape != frame.shape:
            return MotionSample(cut=True)

        textured = prev.std() >= MIN_TEXTURE and grey.std() >= MIN_TEXTURE
        followed, agree, dx, dy = 0.0, 0.0, 0.0, 0.0
        pts = None
        if textured:
            pts = cv2.goodFeaturesToTrack(prev, maxCorners=150, qualityLevel=0.01, minDistance=6,
                                          mask=self._mask(frame, boxes))
        if pts is not None and len(pts) >= MIN_POINTS:
            nxt, st, _ = cv2.calcOpticalFlowPyrLK(prev, grey, pts, None, winSize=(15, 15), maxLevel=3)
            good = st.reshape(-1) == 1
            followed = good.mean()
            if good.sum() >= MIN_POINTS:
                d = (nxt[good] - pts[good]).reshape(-1, 2)
                med = np.median(d, axis=0)
                agree = float((np.abs(d - med) <= INLIER_PX).all(axis=1).mean())
                dx, dy = float(med[0]) / SMALL[0], float(med[1]) / SMALL[1]

        hist_corr = cv2.compareHist(prev_hist, hist, cv2.HISTCMP_CORREL)
        if hist_corr < CUT_HIST_CORR and (not textured or followed < CUT_FOLLOWED or agree < CUT_FOLLOWED):
            return MotionSample(cut=True)
        ok = (textured and followed > 0 and agree >= MIN_INLIERS and
              abs(dx) <= MAX_SHIFT and abs(dy) <= MAX_SHIFT)
        return MotionSample(dx=dx if ok else 0.0, dy=dy if ok else 0.0, ok=ok)
