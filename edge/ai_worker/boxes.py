"""The one data type every module agrees on: a tracked detection box in pixels."""

from typing import NamedTuple, Optional


class Box(NamedTuple):
    x1: int
    y1: int
    x2: int
    y2: int
    cls: int
    tid: int          # ByteTrack id, -1 if the tracker gave none
    conf: float

    def center_norm(self, frame_w: int, frame_h: int):
        """Box centre as a fraction of the frame (0..1)."""
        return ((self.x1 + self.x2) / 2.0) / frame_w, ((self.y1 + self.y2) / 2.0) / frame_h

    def crop(self, frame):
        return frame[max(0, self.y1):self.y2, max(0, self.x1):self.x2]


def find_by_tid(boxes, tid) -> Optional[Box]:
    for b in boxes:
        if b.tid == tid:
            return b
    return None


def to_overlay_json(boxes, frame_w, frame_h, label_fn):
    """Normalised (0..1) box list for the website's clickable overlay.

    Only boxes with a track id are included: those are the only ones that can be followed.
    """
    out = []
    for b in boxes:
        if b.tid is None or b.tid < 0:
            continue
        out.append({
            "id": b.tid,
            "cls": b.cls,
            "label": label_fn(b.cls),
            "x": round(b.x1 / frame_w, 4),
            "y": round(b.y1 / frame_h, 4),
            "w": round((b.x2 - b.x1) / frame_w, 4),
            "h": round((b.y2 - b.y1) / frame_h, 4),
        })
    return out
