"""ByteTrack (supervision): gives each detection a stable track id across frames.

Every active-class box is tracked, so any object can be selected for auto-follow.

Ids stay unique for the worker's whole life, also across `reset()` (a new ByteTrack starts
counting at 1 again): otherwise a new object could get the id the website is following.
"""

from .boxes import Box

CROP_NMS_IOU = 0.5      # a box found by both the full-frame and the crop pass is one box


class Tracker:
    def __init__(self):
        import supervision as sv
        self._sv = sv
        self._tracker = sv.ByteTrack()
        self._id_offset = 0
        self._max_id = 0

    def reset(self):
        """The picture was replaced (view switch, reconnect): start tracking from scratch."""
        self._tracker = self._sv.ByteTrack()
        self._id_offset = self._max_id

    def _merge(self, det, extra):
        """Add detections from crops ((ultralytics result, x offset, y offset) each)."""
        sv = self._sv
        parts = [det]
        for result, ox, oy in extra:
            d = sv.Detections.from_ultralytics(result)
            if len(d):
                d.xyxy = d.xyxy + [ox, oy, ox, oy]
                parts.append(d)
        if len(parts) == 1:
            return det
        merged = sv.Detections.merge([p for p in parts if len(p)])
        if len(merged) > 1:
            merged = merged.with_nms(threshold=CROP_NMS_IOU)
        return merged

    def update(self, result, class_ids, extra=()):
        """Ultralytics result -> list of Box with track ids (empty list if nothing)."""
        det = self._sv.Detections.from_ultralytics(result)
        if extra:
            det = self._merge(det, extra)
        if len(det) == 0:
            # still tick the tracker so its lost-track timers advance
            self._tracker.update_with_detections(self._sv.Detections.empty())
            return []
        tracked = self._tracker.update_with_detections(det)
        boxes = []
        for i in range(len(tracked)):
            cid = int(tracked.class_id[i])
            if cid not in class_ids:
                continue
            x1, y1, x2, y2 = map(int, tracked.xyxy[i])
            tid = -1
            if tracked.tracker_id is not None and tracked.tracker_id[i] is not None:
                tid = int(tracked.tracker_id[i]) + self._id_offset
                self._max_id = max(self._max_id, tid)
            boxes.append(Box(x1, y1, x2, y2, cid, tid, float(tracked.confidence[i])))
        return boxes
