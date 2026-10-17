"""ByteTrack (supervision): gives each detection a stable track id across frames.

Every active-class box is tracked, so any object can be selected for auto-follow.
"""

from .boxes import Box


class Tracker:
    def __init__(self):
        import supervision as sv
        self._sv = sv
        self._tracker = sv.ByteTrack()

    def update(self, result, class_ids):
        """Ultralytics result -> list of Box with track ids (empty list if nothing)."""
        det = self._sv.Detections.from_ultralytics(result)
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
                tid = int(tracked.tracker_id[i])
            boxes.append(Box(x1, y1, x2, y2, cid, tid, float(tracked.confidence[i])))
        return boxes
